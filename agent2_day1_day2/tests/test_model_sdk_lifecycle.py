"""Exercise real CAMEL/SDK client ownership with an entirely in-memory HTTP transport."""

import asyncio
import json
import os
from unittest.mock import patch

import pytest


pytest.importorskip("camel")
httpx = pytest.importorskip("httpx")
from camel.models import DeepSeekModel, OpenAICompatibleModel
from camel.utils import BaseTokenCounter
from openai import AsyncOpenAI, OpenAI

from agent2.research_model import CamelResearchModel, ModelError


class OfflineTokenCounter(BaseTokenCounter):
    """No tokenizer lookup or vocabulary download is needed for this test."""

    def count_tokens_from_messages(self, messages):
        return sum(len(str(message.get("content", ""))) for message in messages)

    def encode(self, text):
        return [ord(char) for char in text]

    def decode(self, token_ids):
        return "".join(chr(value) for value in token_ids)


class LoopBoundTransport(httpx.AsyncBaseTransport):
    """Model the loop affinity of a pooled async TCP connection without sockets."""

    def __init__(self):
        self.request_loop = None
        self.close_loop = None
        self.requests = []

    async def handle_async_request(self, request):
        loop = asyncio.get_running_loop()
        if self.request_loop is None:
            self.request_loop = loop
        if loop is not self.request_loop:
            raise RuntimeError("A pooled connection was reused on a different event loop")
        self.requests.append(json.loads(request.content))
        return httpx.Response(200, request=request, json={
            "id": "offline-completion", "object": "chat.completion", "created": 0,
            "model": "deepseek-chat",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": '{"query":"retrieval evidence"}'}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    async def aclose(self):
        self.close_loop = asyncio.get_running_loop()
        if self.request_loop is not None and self.close_loop is not self.request_loop:
            raise RuntimeError("A pooled connection was closed on a different event loop")


def test_real_camel_and_sdk_clients_are_fresh_and_closed_on_the_request_loop():
    created = []

    def unexpected_sync_request(request):
        raise AssertionError("The asynchronous research path must not send a synchronous request")

    def factory(**kwargs):
        transport = LoopBoundTransport()
        async_http = httpx.AsyncClient(transport=transport, trust_env=False)
        sync_http = httpx.Client(transport=httpx.MockTransport(unexpected_sync_request), trust_env=False)
        async_sdk = AsyncOpenAI(api_key="offline-test-only", base_url="https://offline.invalid/v1",
                               http_client=async_http, max_retries=0)
        sync_sdk = OpenAI(api_key="offline-test-only", base_url="https://offline.invalid/v1",
                         http_client=sync_http, max_retries=0)
        backend = DeepSeekModel(
            model_type="deepseek-chat", model_config_dict={"temperature": 0.2},
            api_key="offline-test-only", token_counter=OfflineTokenCounter(),
            timeout=kwargs["timeout"], max_retries=0, client=sync_sdk, async_client=async_sdk)
        created.append((backend, transport, async_http, sync_http))
        return backend

    with patch.dict(os.environ, {"MAS_LLM_PROVIDER": "deepseek",
                                 "DEEPSEEK_API_KEY": "offline-test-only"}, clear=True):
        with patch("mas.llm.create_model", side_effect=factory) as build:
            model = CamelResearchModel(timeout=5)
            first = model.complete("Return a query as JSON.", "First question")
            second = model.complete("Return a query as JSON.", "Second question")

    assert json.loads(first) == json.loads(second) == {"query": "retrieval evidence"}
    assert build.call_count == 2
    assert len(created) == 2
    assert model.backend is None
    loops = []
    for backend, transport, async_http, sync_http in created:
        assert len(transport.requests) == 1
        assert transport.request_loop is transport.close_loop
        assert transport.request_loop.is_closed()
        assert async_http.is_closed and sync_http.is_closed
        assert backend._async_client.is_closed() and backend._client.is_closed()
        loops.append(transport.request_loop)
    assert loops[0] is not loops[1]
    # A new ChatAgent for the summary must not inherit the query conversation.
    assert "First question" not in json.dumps(created[1][1].requests)


@pytest.mark.parametrize("provider", ["deepseek", "hkgai"])
@pytest.mark.parametrize("failure_type,error_code", [
    (httpx.ConnectError, "MODEL_CONNECTION_ERROR"),
    (httpx.ReadTimeout, "MODEL_TIMEOUT"),
])
def test_injected_live_model_retry_uses_new_clients_without_closing_workforce_owner(
        monkeypatch, tmp_path, provider, failure_type, error_code):
    """The explicit model branch used by group workers must also be loop-safe."""
    import camel.models.openai_compatible_model as compatible
    monkeypatch.setenv("HKGAI_BASE_URL", "https://hkgai-offline.invalid/v1")
    monkeypatch.setenv("HKGAI_MODEL", "offline-hkgai")
    cls = DeepSeekModel if provider == "deepseek" else OpenAICompatibleModel
    model_name = "deepseek-chat" if provider == "deepseek" else "offline-hkgai"
    url = "https://api.deepseek.com" if provider == "deepseek" else os.environ["HKGAI_BASE_URL"]
    owner_async = AsyncOpenAI(api_key="offline-owner-key", http_client=httpx.AsyncClient(
        transport=LoopBoundTransport(), trust_env=False))
    owner_sync = OpenAI(api_key="offline-owner-key", http_client=httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(500)), trust_env=False))
    owner = cls(model_type=model_name, model_config_dict={"temperature": 0.35},
                api_key="offline-owner-key", url=url, token_counter=OfflineTokenCounter(),
                client=owner_sync, async_client=owner_async)
    pairs = []

    class FailsOnce(LoopBoundTransport):
        async def handle_async_request(self, request):
            response = await super().handle_async_request(request)
            if len(pairs) == 1:
                raise failure_type("offline transport failure", request=request)
            if "Answer the research question using only" in request.content.decode():
                body = response.json()
                body["choices"][0]["message"]["content"] = json.dumps({"evidence_summary": [
                    {"statement": "This offline fixture supports retrieval.", "citations": ["S1"]}]})
                return httpx.Response(200, request=request, json=body)
            return response

    def async_client(**kwargs):
        transport = FailsOnce()
        http = httpx.AsyncClient(transport=transport, trust_env=False)
        sdk = AsyncOpenAI(**kwargs, http_client=http)
        pairs.append((transport, http, sdk))
        assert kwargs["base_url"] == url and kwargs["api_key"] == "offline-owner-key"
        assert kwargs["timeout"] == 5 and kwargs["max_retries"] == 0
        return sdk

    sync_clients = []

    def sync_client(**kwargs):
        def unexpected(request):
            raise AssertionError("Unexpected synchronous API request")
        client = OpenAI(**kwargs, http_client=httpx.Client(
            transport=httpx.MockTransport(unexpected), trust_env=False))
        sync_clients.append(client)
        return client

    monkeypatch.setattr(compatible, "AsyncOpenAI", async_client)
    monkeypatch.setattr(compatible, "OpenAI", sync_client)
    model = CamelResearchModel(backend=owner, timeout=5)
    try:
        with pytest.raises(ModelError) as caught:
            model.complete("Return JSON.", "failed task")
        assert caught.value.code == error_code
        # Retry and summary, then another task: no client from an ended loop is reused.
        for prompt in ("retry query", "summary", "next query", "next summary"):
            assert json.loads(model.complete("Return JSON.", prompt))["query"] == "retrieval evidence"
        # Exercise the real team's synchronous/private and asynchronous/worker
        # entry points too. Only page retrieval and HTTP transport are fixtures.
        from unittest.mock import Mock
        from mas.agents.searcher import SearcherAgent
        from mas.core import AgentRuntime
        with AgentRuntime("searcher", backend="local", data_root=tmp_path) as runtime:
            agent = SearcherAgent(runtime, model=owner, auto_reflect=False)
            agent._research_agent.model.timeout = 5
            agent._research_agent.retriever = Mock()
            agent._research_agent.retriever.run.return_value = {
                "status": "success", "errors": [], "metadata": {"is_mock": False},
                "results": [{"title": "Offline fixture", "url": "https://example.org/evidence",
                             "final_url": "https://example.org/evidence", "text": "Retrieval evidence.",
                             "truncated": False, "relevance_score": 1.0}],
            }
            private = agent.step("Find retrieval evidence")
            worker = asyncio.run(agent.astep("Find retrieval evidence again"))
            for response in (private, worker):
                result = response.info["research_result"]
                assert result["status"] == "success" and result["metadata"]["model_calls"] == 2, result
                assert result["evidence_summary"][0]["citations"] == ["S1"]
            assert len(runtime.memory.list_episodes()) == 2
        assert len(pairs) == 9 and len(sync_clients) == 9
        assert len({id(item[0].request_loop) for item in pairs}) == 9
        for transport, http, sdk in pairs:
            assert transport.request_loop is transport.close_loop
            assert transport.request_loop.is_closed()
            assert http.is_closed and sdk.is_closed()
            assert len(transport.requests) == 1
            assert transport.requests[0]["temperature"] == 0.35
        assert all(client.is_closed() for client in sync_clients)
        assert not owner._async_client.is_closed() and not owner._client.is_closed()
        assert model.backend is owner
        assert owner.model_config_dict == {"temperature": 0.35}
    finally:
        asyncio.run(owner._async_client.close())
        owner._client.close()


def test_custom_live_backend_subclass_is_not_silently_reconstructed():
    class CustomDeepSeek(DeepSeekModel):
        pass

    from unittest.mock import Mock
    backend = CustomDeepSeek(model_type="deepseek-chat", api_key="offline-only",
                             client=Mock(), async_client=Mock())
    backend._client.is_closed.return_value = backend._async_client.is_closed.return_value = False
    try:
        with pytest.raises(ModelError) as caught:
            CamelResearchModel(backend=backend).complete("system", "query")
        assert caught.value.code == "MODEL_CONFIG_ERROR"
        assert not backend._client.is_closed() and not backend._async_client.is_closed()
    finally:
        backend._async_client.close.assert_not_called()
        backend._client.close.assert_not_called()
