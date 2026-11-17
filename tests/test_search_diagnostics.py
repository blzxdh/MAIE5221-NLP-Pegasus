"""Exercise fallback diagnostics through the team's real validation boundaries.

The Docker transport, pages, and model are offline fixtures. This proves contract
compatibility, not real container networking or model quality.
"""

import copy
import json
from pathlib import Path

import jsonschema
import pytest

from agent2 import worker
from agent2.providers import DDGSProvider, ProviderError
from agent2.research import ResearchAgent
from agent2.retrieval import RetrievalAgent
from mas.agents.searcher import _valid_result as valid_handoff, build_searcher
from mas.core import AgentRuntime
from mas.llm import create_model
from mas.sandbox.executor import DockerExecutor, ExecResult
from mas.tools.search_sandbox import SandboxSearchBackend, _valid_result as valid_worker_result


SCHEMAS = Path(__file__).resolve().parents[1] / "agent2_day1_day2" / "schemas"
ROW = {"title": "Agent memory study", "href": "https://example.org/memory", "body": "Agent memory evidence."}


class InProcessDocker(DockerExecutor):
    """Preserve the JSON worker roundtrip while replacing only process launch."""

    def __init__(self, runtime):
        super().__init__(runtime.workspace, runtime.policy)
        self.payloads = []
        self.responses = []

    def run_argv(self, args, timeout=None):
        assert args[:5] == ["python", "-I", "-m", "agent2.worker", "--request"]
        payload = json.loads((self.workspace.root / args[5]).read_text())
        self.payloads.append(payload)
        result = worker.execute(payload)
        self.responses.append(copy.deepcopy(result))
        return ExecResult(0, json.dumps(result), "", .01)

    def stop(self):
        pass


class FixtureModel:
    name = "offline-diagnostics-fixture"
    is_mock = True

    def __init__(self):
        self.calls = []

    def complete(self, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        if 'untrusted_sources' not in json.loads(user_prompt):
            return '{"query":"agent memory"}'
        assert len(self.calls) == 2
        return json.dumps({"evidence_summary": [{"statement": "The fixture describes agent memory.",
                                                 "citations": ["S1"]}]})


class FixtureFetcher:
    def fetch(self, url):
        return {"status": "success", "url": url, "final_url": url,
                "title": "Agent memory study", "text": "This fixture describes agent memory.",
                "truncated": False, "error": None}


@pytest.fixture
def fallback_worker(monkeypatch):
    from ddgs.engines import ENGINES
    monkeypatch.setitem(ENGINES, "text", {name: object() for name in DDGSProvider.DEFAULT_BACKENDS})
    monkeypatch.setattr(worker, "RetrievalAgent", lambda **kw: RetrievalAgent(fetcher=FixtureFetcher(), **kw))
    calls = []

    def execute(query, top_k, timeout, backend):
        calls.append((backend, timeout))
        if backend == "duckduckgo":
            raise ProviderError("HTTP_ERROR", "Search provider returned HTTP 202.")
        if backend == "brave":
            raise ProviderError("RATE_LIMITED", "Search provider returned HTTP 429. Try again later.")
        return [ROW]

    monkeypatch.setattr(DDGSProvider, "_search_one", staticmethod(execute))
    return calls


def pipeline(runtime):
    executor = InProcessDocker(runtime)
    runtime._executor = executor
    model = FixtureModel()
    research = ResearchAgent(model, SandboxSearchBackend(runtime))
    agent = build_searcher(runtime, model=create_model("stub"), research_agent=research)
    return executor, model, agent


def test_backend_diagnostics_survive_retrieval_worker_research_and_searcher(tmp_path, fallback_worker):
    with AgentRuntime("searcher", data_root=tmp_path, backend="docker") as runtime:
        executor, model, agent = pipeline(runtime)
        result = agent.run({"type": "research", "task_id": "fallback-chain", "query": "Find agent memory evidence", "top_k": 1})
        assert result["status"] == "success"
        assert result["task_id"] == "fallback-chain"
        assert result["metadata"]["is_mock"] is True
        assert result["metadata"]["backend"] == "yahoo"
        assert result["metadata"]["configured_backend"] == "auto"
        assert [item["code"] for item in result["metadata"]["backend_attempts"]] == ["HTTP_ERROR", "RATE_LIMITED", ""]
        assert [item["backend"] for item in result["metadata"]["backend_attempts"]] == ["duckduckgo", "brave", "yahoo"]
        assert len(model.calls) == 2
        assert result["evidence_summary"][0]["citations"] == ["S1"]
        assert result["sources"][0]["source_id"] == "S1"
        assert len(executor.payloads) == 1
        raw = executor.responses[0]["result"]
        assert raw["schema_version"] == "1.1"
        assert raw["metadata"]["attempts"] == 1
        assert raw["metadata"]["backend_attempts"] == result["metadata"]["backend_attempts"]
        task = executor.payloads[0]["task"]
        assert valid_worker_result(raw, "retrieve", task, 4000)
        assert valid_handoff(result)
        jsonschema.validate(raw, json.loads((SCHEMAS / "retrieval_response.schema.json").read_text()))
        jsonschema.validate(result, json.loads((SCHEMAS / "research_response.schema.json").read_text()))
        episode = runtime.memory.list_episodes()[-1]
        assert episode.success is True
        assert json.loads(episode.result)["metadata"]["backend"] == "yahoo"
        assert [call[0] for call in fallback_worker] == ["duckduckgo", "brave", "yahoo"]


def test_all_failed_services_reach_camel_task_result_as_failure(tmp_path, fallback_worker, monkeypatch):
    calls = []

    def unavailable(query, top_k, timeout, backend):
        calls.append(backend)
        raise ProviderError("RATE_LIMITED", "Search provider returned HTTP 429. Try again later.")

    monkeypatch.setattr(DDGSProvider, "_search_one", staticmethod(unavailable))
    with AgentRuntime("searcher", data_root=tmp_path, backend="docker") as runtime:
        executor, model, agent = pipeline(runtime)
        response = agent.step(json.dumps({"query": "agent memory", "task_id": "all-failed", "top_k": 1}))
        parsed = response.msgs[0].parsed
        assert parsed.failed is True
        result = json.loads(parsed.content)
        assert result["status"] == "error"
        assert result["sources"] == result["evidence_summary"] == []
        assert result["metadata"]["backend"] == "startpage"
        assert len(result["metadata"]["backend_attempts"]) == 4
        assert result["errors"] == [{"code": "RATE_LIMITED", "message": "Search provider returned HTTP 429. Try again later."}]
        assert len(model.calls) == 2
        assert len(executor.payloads) == 1
        assert calls == list(DDGSProvider.DEFAULT_BACKENDS)
        assert valid_handoff(result)
        assert runtime.memory.list_episodes()[-1].success is False


def test_search_mode_uses_one_total_auto_budget_and_reports_four_failed_attempts(tmp_path, fallback_worker, monkeypatch):
    now = [0.0]
    calls = []
    monkeypatch.setattr("agent2.providers.perf_counter", lambda: now[0])

    def unavailable(query, top_k, budget, backend):
        now[0] += budget
        calls.append((backend, budget))
        raise ProviderError("TIMEOUT", "Search request timed out.", retryable=True)

    monkeypatch.setattr(DDGSProvider, "_search_one", staticmethod(unavailable))
    with AgentRuntime("searcher", data_root=tmp_path, backend="docker") as runtime:
        executor = InProcessDocker(runtime)
        runtime._executor = executor
        result = SandboxSearchBackend(runtime).search({"query": "agent memory", "top_k": 1})
        assert result["status"] == "error"
        assert executor.payloads[0]["mode"] == "search"
        assert result["metadata"]["attempts"] == 1
        assert calls == [(name, 2.5) for name in DDGSProvider.DEFAULT_BACKENDS]
        assert now[0] == 10
        assert result["metadata"]["backend"] == "startpage"
        jsonschema.validate(result, json.loads((SCHEMAS / "search_response.schema.json").read_text()))


@pytest.mark.parametrize("mutate", [
    lambda m: m.update(private_transport="must not pass"),
    lambda m: m["backend_attempts"][0].update(unexpected="must not pass"),
    lambda m: m["backend_attempts"][0].update(duration_s=float("nan")),
    lambda m: m["backend_attempts"][0].update(backend="https://proxy.invalid/?key=private"),
])
def test_optional_fields_do_not_relax_worker_or_handoff_contract(tmp_path, fallback_worker, mutate):
    with AgentRuntime("searcher", data_root=tmp_path, backend="docker") as runtime:
        executor, _, agent = pipeline(runtime)
        result = agent.run({"query": "agent memory", "top_k": 1})
        raw = executor.responses[0]["result"]
        mutate(raw["metadata"])
        mutate(result["metadata"])
        assert valid_worker_result(raw, "retrieve", executor.payloads[0]["task"], 4000) is False
        assert valid_handoff(result) is False
