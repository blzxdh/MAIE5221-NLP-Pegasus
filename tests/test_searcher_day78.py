"""Day 7–8 wiring: isolated history, worker routing, and storage failures."""
import json

import pytest

from mas.agents import searcher
from mas.core import AgentRuntime
from mas.llm import create_model
from mas.sandbox.workspace import SandboxViolation


class FixtureModel:
    name = "offline-integration-fixture"
    is_mock = True

    def __init__(self):
        self.calls = 0

    def complete(self, system, user):
        self.calls += 1
        if self.calls % 2:
            return json.dumps({"query": "agent memory"})
        return json.dumps({"evidence_summary": [
            {"statement": "The fixture describes persistent memory.", "citations": ["S1"]}]})


class FixtureWorker:
    """A worker protocol fixture, not evidence of Docker or live HTTP execution."""
    def __init__(self, runtime, history=None):
        self.runtime = runtime
        self.history = history
        self.calls = []

    def run(self, task, *, observations=None):
        self.calls.append(("retrieve", task))
        if observations is not None:
            observations.append({"url": "https://example.org/memory", "success": True,
                                 "error_code": None})
        return {"status": "success", "metadata": {"is_mock": False}, "errors": [],
                "results": [{"title": "Agent memory", "url": "https://example.org/memory",
                             "final_url": "https://example.org/memory",
                             "text": "The fixture describes persistent memory.",
                             "truncated": False, "relevance_score": 1.0}]}

    def search(self, task):
        self.calls.append(("search", task))
        return {"status": "success", "errors": [], "results": [
            {"title": "Agent memory", "url": "https://example.org/memory", "snippet": "Memory"}]}

    def fetch(self, url, *, max_chars=4000):
        self.calls.append(("fetch", url, max_chars))
        return {"status": "success", "text": "Worker page text", "error": None}


@pytest.fixture
def default_agent(monkeypatch, tmp_path):
    monkeypatch.setattr(searcher, "SandboxSearchBackend", FixtureWorker)
    monkeypatch.setattr(searcher, "CamelResearchModel", lambda **kwargs: FixtureModel())

    def build(root="first"):
        runtime = AgentRuntime("searcher", data_root=tmp_path / root)
        return searcher.build_searcher(runtime, model=create_model("stub"))

    return build


def test_default_research_persists_only_its_own_history(default_agent):
    first = default_agent("first")
    second = default_agent("second")
    result = first.run({"type": "research", "query": "Explain agent memory", "task_id": "one"})
    assert result["status"] == "success"
    assert first.runtime.backend == "docker"
    assert first.history.path == first.runtime.workspace.root / "memory/agent2_history.json"
    assert first.history.path.is_file() and not second.history.path.exists()
    stored = first.history.snapshot()
    assert stored["records"][0]["query"] == "Explain agent memory"
    assert stored["records"][0]["is_mock"] is True
    assert first.history.metrics()["recorded_tasks"] == 1
    assert first.history.metrics()["completed_tasks"] == 1
    assert "The fixture describes persistent memory." not in first.history.path.read_text()
    assert second.history.metrics()["recorded_tasks"] == 0
    assert first.search_backend.calls == [
        ("retrieve", {"task_id": "one", "query": "agent memory", "context": "", "top_k": 5})]
    assert first.search_backend.history is first.history
    with pytest.raises(SandboxViolation):
        first.runtime.workspace.resolve("../coder/private.txt")


def test_default_tools_use_worker_without_host_http(default_agent):
    agent = default_agent()
    assert agent.search_tools.web_search("memory", 1)[0]["url"] == "https://example.org/memory"
    assert agent.search_tools.fetch_page("https://example.org/memory", 6) == "Worker"
    assert agent.search_backend.calls == [
        ("search", {"query": "memory", "top_k": 1}),
        ("fetch", "https://example.org/memory", 6)]
    agent.runtime.policy.cfg.network = False
    assert agent.search_tools.web_search("memory")[0]["error"]["code"] == "NETWORK_DISABLED"
    assert json.loads(agent.search_tools.fetch_page("https://example.org"))["error"]["code"] == "NETWORK_DISABLED"
    assert len(agent.search_backend.calls) == 2


@pytest.mark.parametrize("stage", ["start_episode", "finish_episode"])
def test_episode_storage_failure_preserves_verified_evidence(default_agent, monkeypatch, stage):
    agent = default_agent()

    def unavailable(*args, **kwargs):
        raise OSError("private-path-and-secret-token")

    monkeypatch.setattr(agent.runtime.memory, stage, unavailable)
    response = agent.step("Explain agent memory")
    result = response.info["research_result"]
    assert result["status"] == "partial_success"
    assert result["errors"] == [{"code": "EPISODE_WRITE_ERROR",
                                 "message": "The task episode could not be saved."}]
    assert result["sources"][0]["source_id"] == "S1"
    assert result["evidence_summary"][0]["citations"] == ["S1"]
    assert response.msg.parsed.failed is False
    assert "secret-token" not in json.dumps(result)
    assert agent.history.metrics()["completed_tasks"] == 1


def test_storage_failure_does_not_turn_failed_task_into_success(default_agent, monkeypatch):
    agent = default_agent()
    agent.runtime.config.network = False

    def unavailable(*args, **kwargs):
        raise OSError("private-path-and-secret-token")

    monkeypatch.setattr(agent.runtime.memory, "finish_episode", unavailable)
    response = agent.step("Explain agent memory")
    result = response.info["research_result"]
    assert result["status"] == "error" and result["sources"] == []
    assert response.msg.parsed.failed is True
    assert [error["code"] for error in result["errors"]] == ["NETWORK_DISABLED", "EPISODE_WRITE_ERROR"]
    assert "secret-token" not in json.dumps(result)
    assert not agent.search_backend.calls


def test_searcher_image_override_leaves_other_agents_on_shared_image(monkeypatch, tmp_path):
    import mas.core.runtime as runtime_module
    captured = []

    def create(workspace, policy, **kwargs):
        captured.append((workspace.agent_id, kwargs))
        return object()

    monkeypatch.setattr(runtime_module, "make_executor", create)
    for agent_id in ("searcher", "coder", "filer"):
        runtime = AgentRuntime(agent_id, data_root=tmp_path)
        runtime.executor
    assert captured == [
        ("searcher", {"backend": "docker", "image": "maie5221-agent2-sandbox:latest"}),
        ("coder", {"backend": "docker", "image": "maie5221-mas-sandbox:latest"}),
        ("filer", {"backend": "docker", "image": "maie5221-mas-sandbox:latest"})]
