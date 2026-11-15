"""Regressions for per-completion event-loop and client ownership."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent2.research_model import CamelResearchModel, ModelError


class LoopClient:
    def __init__(self):
        self.loop = None
        self.closed = False
        self.close_loop = None
        self.close_error = False

    def use(self):
        current = asyncio.get_running_loop()
        if self.loop is not None and self.loop is not current:
            raise RuntimeError("Event loop is closed")
        self.loop = current

    async def close(self):
        self.close_loop = asyncio.get_running_loop()
        assert not self.close_loop.is_closed()
        if self.loop is not None:
            assert self.loop is self.close_loop
        self.closed = True
        if self.close_error:
            raise RuntimeError("private-key-in-transport-error")


@pytest.fixture
def setup_model(monkeypatch):
    import camel.agents
    import mas.llm
    created, calls, cancelled = [], [], []

    def create(**kwargs):
        backend = SimpleNamespace(_async_client=LoopClient(), _client=Mock())
        created.append(backend)
        return backend

    class Agent:
        def __init__(self, **kwargs):
            self.backend = kwargs["model"]
            calls.append(kwargs)
            if kwargs["system_message"] == "constructor-error":
                raise RuntimeError("private-key-in-constructor")

        async def astep(self, prompt):
            self.backend._async_client.use()
            if prompt in {"cleanup-error", "timeout-and-cleanup-error"}:
                self.backend._async_client.close_error = True
            if prompt in {"timeout", "timeout-and-cleanup-error"}:
                try:
                    await asyncio.sleep(1)
                finally:
                    cancelled.append(True)
            if prompt == "request-error":
                raise RuntimeError("private-key-in-request")
            content = "" if prompt == "empty" else json.dumps({"query": prompt})
            return SimpleNamespace(msgs=[SimpleNamespace(content=content)])

    monkeypatch.setattr(mas.llm, "create_model", create)
    monkeypatch.setattr(camel.agents, "ChatAgent", Agent)
    monkeypatch.setenv("MAS_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-placeholder")
    return created, calls, cancelled


def test_two_calls_and_repeated_tasks_do_not_reuse_closed_loop_clients(setup_model):
    created, calls, _ = setup_model
    model = CamelResearchModel(timeout=1)
    for query in ("first-query", "first-summary", "second-query", "second-summary"):
        assert json.loads(model.complete("system", query)) == {"query": query}
    assert len(created) == 4
    assert len({id(item._async_client.loop) for item in created}) == 4
    assert model.backend is None
    for backend, call in zip(created, calls):
        assert backend._async_client.closed
        assert backend._async_client.close_loop is backend._async_client.loop
        assert backend._async_client.loop.is_closed()
        backend._client.close.assert_called_once_with()
        assert call["tools"] == [] and call["external_tools"] == []


def test_hkgai_factory_retries_use_hkgai_configuration_and_fresh_clients(setup_model, monkeypatch):
    import mas.llm
    created, _, _ = setup_model
    factory = Mock(wraps=mas.llm.create_model)
    monkeypatch.setattr(mas.llm, "create_model", factory)
    monkeypatch.setenv("MAS_LLM_PROVIDER", "hkgai")
    monkeypatch.setenv("HKGAI_API_KEY", "hkgai-offline-only")
    monkeypatch.setenv("HKGAI_MODEL", "offline-hkgai")
    monkeypatch.setenv("HKGAI_BASE_URL", "https://offline.invalid/v1")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    model = CamelResearchModel(timeout=1)
    with pytest.raises(ModelError):
        model.complete("system", "request-error")
    assert json.loads(model.complete("system", "retry")) == {"query": "retry"}
    assert factory.call_count == 2
    for call in factory.call_args_list:
        assert call.kwargs == {"provider": "hkgai", "temperature": 0.2, "timeout": 1, "max_retries": 0}
    assert all(item._async_client.closed for item in created)


@pytest.mark.parametrize("system,prompt,code", [
    ("constructor-error", "query", "MODEL_ERROR"),
    ("system", "request-error", "MODEL_ERROR"),
    ("system", "timeout", "MODEL_TIMEOUT"),
    ("system", "empty", "MODEL_RESPONSE_ERROR"),
    ("system", "cleanup-error", "MODEL_CLEANUP_ERROR"),
    ("system", "timeout-and-cleanup-error", "MODEL_TIMEOUT"),
])
def test_owned_clients_close_on_every_exit_without_masking_timeout(setup_model, system, prompt, code):
    created, _, cancelled = setup_model
    with pytest.raises(ModelError) as caught:
        CamelResearchModel(timeout=0.01).complete(system, prompt)
    assert caught.value.code == code
    assert "private-key" not in str(caught.value)
    assert len(created) == 1 and created[0]._async_client.closed
    created[0]._client.close.assert_called_once_with()
    if prompt.startswith("timeout"):
        assert cancelled == [True]


def test_injected_backend_is_not_closed_by_the_borrower(setup_model):
    backend = SimpleNamespace(model_type="stub", _async_client=LoopClient(), _client=Mock())
    model = CamelResearchModel(backend=backend)
    assert model.complete("system", "query")
    assert model.backend is backend
    assert not backend._async_client.closed
    backend._client.close.assert_not_called()


def test_default_team_research_does_not_borrow_masagent_client(monkeypatch, tmp_path):
    import mas.agents.searcher as searcher
    from mas.core import AgentRuntime
    from mas.llm import create_model
    stub = create_model("stub")
    monkeypatch.setattr(searcher, "create_model", lambda: stub)
    with AgentRuntime("searcher", backend="local", data_root=tmp_path) as runtime:
        agent = searcher.build_searcher(runtime)
        assert agent._model_choice is stub
        assert agent._research_agent.model.backend is None
        explicit = searcher.build_searcher(runtime, model=stub)
        assert explicit._research_agent.model.backend is stub
