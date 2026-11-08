"""Exercise real CAMEL/SDK client ownership with an entirely in-memory HTTP transport."""

import asyncio
import json
import os
from unittest.mock import patch

import pytest


pytest.importorskip("camel")
httpx = pytest.importorskip("httpx")
from camel.models import DeepSeekModel
from camel.utils import BaseTokenCounter
from openai import AsyncOpenAI, OpenAI

from agent2.research_model import CamelResearchModel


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
