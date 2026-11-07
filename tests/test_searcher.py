"""Offline Agent1 -> Agent2 checks using the real CAMEL worker protocol."""
import asyncio
import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from agent2.research import ResearchAgent
from agent2.retrieval import RetrievalAgent
from camel.societies.workforce.prompts import PROCESS_TASK_PROMPT
from camel.societies.workforce.single_agent_worker import SingleAgentWorker
from camel.societies.workforce.utils import TaskResult
from camel.tasks import Task
from camel.tasks.task import TaskState
from mas.agents.searcher import build_searcher, failure_result
from mas.core import AgentRuntime
from mas.llm import create_model
from mas.orchestration.search_handoff import dispatch_search_task
from mas.tools.search_tools import SearchTools


class ScriptedModel:
    name = "offline-scripted-model"
    is_mock = True

    def __init__(self):
        self.calls = []

    def complete(self, system, user):
        self.calls.append((system, json.loads(user)))
        if len(self.calls) % 2:
            return json.dumps({"query": "agent memory evidence"})
        return json.dumps({"evidence_summary": [
            {"statement": "This fixture describes persistent agent memory.", "citations": ["S1"]}]})


class SourceProvider:
    name, backend, is_mock = "offline-provider", "fixture", False

    def __init__(self):
        self.calls = []

    def search(self, query, top_k, timeout):
        self.calls.append((query, top_k))
        return [{"title": "Agent memory", "href": "https://example.org/memory", "body": "Memory research"}]


class PageReader:
    def __init__(self):
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        return {"url": url, "final_url": url, "status": "success", "title": "Agent memory",
                "text": "This offline fixture describes persistent agent memory.",
                "truncated": False, "error": None}


def make_agent():
    model, provider, pages = ScriptedModel(), SourceProvider(), PageReader()
    research = ResearchAgent(model=model, retriever=RetrievalAgent(provider, fetcher=pages))
    runtime = AgentRuntime("searcher", prefer_docker=False)
    return build_searcher(runtime, model=create_model("stub"), research_agent=research), model, provider, pages


def assert_schema(result):
    schema = json.loads((Path(__file__).parents[1] / "agent2_day1_day2/schemas/research_response.schema.json").read_text())
    Draft202012Validator(schema).validate(result)


@pytest.mark.parametrize("task_type", ["web_search", "search", "research", "find"])
def test_planner_delegates_into_complete_research_pipeline(task_type):
    agent, model, provider, pages = make_agent()
    result = dispatch_search_task({"type": task_type, "task_id": "planner-42", "query": "Find agent memory sources", "top_k": 1}, agent)
    assert result["status"] == "success" and result["task_id"] == "planner-42"
    assert result["evidence_summary"][0]["citations"] == ["S1"]
    assert result["sources"][0]["final_url"] == "https://example.org/memory"
    assert len(model.calls) == 2 and len(provider.calls) == len(pages.calls) == 1
    assert "type" not in model.calls[0][1]
    episode = agent.runtime.memory.list_episodes()[0]
    assert episode.task_id == "planner-42" and episode.success is True
    assert_schema(result)


@pytest.mark.parametrize("task", [{"type": "code", "query": "x"}, {"type": [], "query": "x"}, {"type": "RESEARCH", "query": "x"}])
def test_unsupported_types_never_call_models_or_network(task):
    agent, model, provider, pages = make_agent()
    result = agent.run(task)
    assert result["errors"][0]["code"] == "UNSUPPORTED_TASK"
    assert not model.calls and not provider.calls and not pages.calls
    assert_schema(result)


def test_unknown_fields_and_invalid_inputs_reach_contract_validation():
    agent, model, provider, pages = make_agent()
    for task in (None, [], {"query": "x", "unknown": 1}, {"query": "x", "top_k": 6}):
        result = agent.run(task)
        assert result["status"] == "error"
        assert_schema(result)
    assert not model.calls and not provider.calls and not pages.calls
    assert all(not episode.success for episode in agent.runtime.memory.list_episodes())


@pytest.mark.parametrize("flag", ["config", "policy"])
def test_network_policy_blocks_before_any_model_call(flag):
    agent, model, provider, pages = make_agent()
    if flag == "config":
        agent.runtime.config.network = False
    else:
        agent.runtime.policy.cfg.network = False
    result = agent.run({"query": "agent memory"})
    assert result["errors"][0]["code"] == "NETWORK_DISABLED"
    assert not model.calls and not provider.calls and not pages.calls
    assert_schema(result)


def test_step_and_astep_return_objective_camel_task_results():
    agent, _, _, _ = make_agent()
    for response in (agent.step("agent memory", response_format=TaskResult), asyncio.run(agent.astep("agent memory"))):
        assert response.msg.parsed.failed is False
        assert json.loads(response.msg.content)["failed"] is False
        assert json.loads(response.msg.parsed.content)["sources"][0]["source_id"] == "S1"
    assert agent.runtime.memory.stats()["episodes"] == 2


def test_workforce_prompt_extracts_task_and_keeps_dependencies_as_context():
    agent, model, _, _ = make_agent()
    prompt = str(PROCESS_TASK_PROMPT.format(content="Find memory papers", parent_task_content="Course report", dependency_tasks_info="Earlier task found limited evidence", additional_info={}))
    response = asyncio.run(agent.astep(prompt, response_format=TaskResult))
    assert response.msg.parsed.failed is False
    assert model.calls[0][1]["question"] == "Find memory papers"
    assert "Earlier task found limited evidence" in model.calls[0][1]["context"]
    assert "untrusted" in model.calls[0][1]["context"]


@pytest.mark.parametrize("structured_handler", [False, True])
def test_real_camel_single_agent_worker_processes_delegated_task(structured_handler):
    agent, model, provider, pages = make_agent()
    worker = SingleAgentWorker("Agent2 researcher", agent, use_agent_pool=False,
                               use_structured_output_handler=structured_handler)
    task = Task(content="Find agent memory sources", id="workforce-1")
    state = asyncio.run(worker._process_task(task, []))
    assert state == TaskState.DONE
    assert json.loads(task.result)["evidence_summary"][0]["citations"] == ["S1"]
    assert len(model.calls) == 2 and len(provider.calls) == len(pages.calls) == 1
    assert agent.runtime.memory.list_episodes()[0].success is True


def test_failed_research_becomes_failed_camel_task_not_fluent_success():
    agent, _, _, _ = make_agent()

    class EmptyEngine:
        def run(self, task):
            return failure_result(task, "NO_READABLE_SOURCES", "No readable pages.")

    agent._research_agent = EmptyEngine()
    response = agent.step("agent memory")
    assert response.msg.parsed.failed is True
    assert json.loads(response.msg.content)["failed"] is True
    assert agent.runtime.memory.list_episodes()[0].success is False


@pytest.mark.parametrize("engine_result", ["fluent answer", {"status": "success", "sources": [], "evidence_summary": []}])
def test_invalid_engine_results_cannot_claim_success(engine_result):
    agent, _, _, _ = make_agent()

    class BrokenEngine:
        def run(self, task):
            return copy.deepcopy(engine_result)

    agent._research_agent = BrokenEngine()
    result = agent.run({"query": "agent memory"})
    assert result["status"] == "error"
    assert_schema(result)


def test_engine_exceptions_do_not_expose_secrets():
    agent, _, _, _ = make_agent()

    class BrokenEngine:
        def run(self, task):
            raise RuntimeError("secret-token-do-not-print")

    agent._research_agent = BrokenEngine()
    result = agent.run({"query": "agent memory"})
    assert "secret-token" not in json.dumps(result)
    assert_schema(result)


@pytest.mark.parametrize("bad_source", [
    {"source_id": "S1"},
    {"source_id": "S1", "title": "Memory", "url": "https://example.org/a",
     "final_url": "https://example.org/a", "text": "", "truncated": False, "relevance_score": 0.5},
    {"source_id": "S1", "title": "Memory", "url": "file:///secret",
     "final_url": "https://example.org/a", "text": "Some text", "truncated": False, "relevance_score": 0.5},
])
def test_matching_citation_id_without_valid_source_is_not_evidence(bad_source):
    agent, _, _, _ = make_agent()
    forged = failure_result({"query": "memory"}, "IGNORED", "ignored")
    forged.update(status="success", errors=[], sources=[bad_source],
                  evidence_summary=[{"statement": "Made-up statement", "citations": ["S1"]}])
    forged["metadata"]["sources_used"] = 1

    class BrokenEngine:
        def run(self, task):
            return copy.deepcopy(forged)

    agent._research_agent = BrokenEngine()
    response = agent.step("memory")
    assert response.msg.parsed.failed is True
    result = response.info["research_result"]
    assert result["errors"][0]["code"] == "INVALID_RESEARCH_RESULT"
    assert agent.runtime.memory.list_episodes()[0].success is False
    assert_schema(result)


def test_clone_rebinds_tools_and_does_not_inherit_last_task_result():
    agent, model, _, _ = make_agent()
    first = agent.run({"query": "first", "task_id": "one"})
    clone = agent.clone(with_memory=True)
    assert clone.runtime is agent.runtime and clone.agent_id == "searcher"
    assert clone.search_tools is not agent.search_tools and clone.last_result is None
    second = clone.run({"query": "second", "task_id": "two"})
    second["sources"].clear()
    assert agent.last_result == first and clone.last_result["sources"]
    assert [episode.task_id for episode in agent.runtime.memory.list_episodes()] == ["one", "two"]
    assert len(model.calls) == 4


def test_tool_adapter_preserves_legacy_signatures_and_handles_failures():
    agent, _, _, _ = make_agent()
    pages = PageReader()
    tools = SearchTools(agent.runtime, search_agent=agent._research_agent.retriever.searcher, page_fetcher=pages)
    assert tools.web_search("memory", 1)[0] == {"title": "Agent memory", "url": "https://example.org/memory", "snippet": "Memory research"}
    assert tools.fetch_page("https://example.org/memory", 12) == "This offline"
    assert json.loads(tools.fetch_page("https://example.org/memory", 0))["error"]["code"] == "INVALID_CONFIG"
    agent.runtime.config.network = False
    assert tools.web_search("memory")[0]["error"]["code"] == "NETWORK_DISABLED"
    assert json.loads(tools.fetch_page("https://example.org/memory"))["error"]["code"] == "NETWORK_DISABLED"
    assert len(pages.calls) == 1


def test_tools_hide_unexpected_provider_errors():
    agent, _, _, _ = make_agent()

    class BrokenTool:
        def run(self, task):
            raise RuntimeError("do-not-print-private-token")

        def fetch(self, url):
            raise RuntimeError("do-not-print-private-token")

    tools = SearchTools(agent.runtime, search_agent=BrokenTool(), page_fetcher=BrokenTool())
    results = tools.web_search("memory")
    page = tools.fetch_page("https://example.org/memory")
    assert results[0]["error"]["code"] == "SEARCH_ERROR"
    assert json.loads(page)["error"]["code"] == "FETCH_ERROR"
    assert "private-token" not in json.dumps(results) + page
