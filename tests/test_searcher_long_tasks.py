"""Long Planner instructions stay intact without widening search engine inputs."""
import asyncio
import copy
import json
from pathlib import Path

import pytest
from camel.societies.workforce.prompts import PROCESS_TASK_PROMPT
from camel.societies.workforce.single_agent_worker import SingleAgentWorker
from camel.tasks import Task
from camel.tasks.task import TaskState
from jsonschema import Draft202012Validator

from agent2.models import SearchRequest
from agent2.research import MAX_MODEL_CALLS, ResearchAgent
from mas.agents.searcher import _valid_result, build_searcher, failure_result
from mas.core import AgentRuntime
from mas.llm import create_model


class FixtureModel:
    name = "offline-long-task-fixture"
    is_mock = True

    def __init__(self, generated_query="RAG evidence limitations"):
        self.inputs = []
        self.generated_query = generated_query

    def complete(self, system, user):
        body = json.loads(user)
        self.inputs.append(body)
        if "untrusted_sources" not in body:
            return json.dumps({"query": self.generated_query})
        return json.dumps({"evidence_summary": [
            {"statement": "The fixture describes a retrieval limitation.", "citations": ["S1"]}]})


class FixtureRetriever:
    def __init__(self):
        self.inputs = []

    def run(self, task):
        # The actual search endpoint retains its original bounded contract.
        SearchRequest.from_mapping(task)
        self.inputs.append(copy.deepcopy(task))
        return {"status": "success", "metadata": {"is_mock": False}, "errors": [],
                "results": [{"title": "Fixture", "url": "https://example.org/evidence",
                    "final_url": "https://example.org/evidence", "text": "A retrieval limitation.",
                    "truncated": False, "relevance_score": 1.0}]}


def make_searcher(tmp_path, generated_query="RAG evidence limitations"):
    model, retriever = FixtureModel(generated_query), FixtureRetriever()
    runtime = AgentRuntime("searcher", data_root=tmp_path / "data", backend="local")
    engine = ResearchAgent(model=model, retriever=retriever)
    agent = build_searcher(runtime, model=create_model("stub"), research_agent=engine)
    return agent, model, retriever


def long_question(length, fill):
    ending = " Include contrary evidence and use only dated sources."
    return "Research RAG: " + fill * (length - len("Research RAG: ") - len(ending)) + ending


def assert_schema(result):
    schema = json.loads((Path(__file__).parents[1] /
        "agent2_day1_day2/schemas/research_response.schema.json").read_text())
    Draft202012Validator(schema).validate(result)


@pytest.mark.parametrize("length,fill", [(503, "x"), (904, "中")])
@pytest.mark.parametrize("entry", ["execute", "run", "json_step", "camel_step", "camel_json"])
def test_long_task_reaches_both_models_with_tail_and_context(tmp_path, length, fill, entry):
    agent, model, retriever = make_searcher(tmp_path)
    question = long_question(length, fill)
    context = "Existing constraint: cite publication dates."
    task = {"task_id": "long-task", "query": question, "context": context, "top_k": 1}
    original = copy.deepcopy(task)
    if entry == "execute":
        result = agent.execute_task(task)
    elif entry == "run":
        result = agent.run(dict(task, type="research"))
    elif entry == "json_step":
        result = agent.step(json.dumps(dict(task, type="research"))).info["research_result"]
    else:
        content = question if entry == "camel_step" else json.dumps(dict(task, type="research"))
        prompt = str(PROCESS_TASK_PROMPT.format(content=content,
            parent_task_content="Parent constraint: avoid unsupported conclusions.",
            dependency_tasks_info="Earlier evidence disagrees.", additional_info={}))
        result = asyncio.run(agent.astep(prompt)).info["research_result"]
    assert result["status"] == "success"
    assert len(result["query"]) <= 500 and len(model.inputs) == 2
    for body in model.inputs:
        assert question in body["context"]
        assert "Include contrary evidence and use only dated sources." in body["context"]
        assert "Complete research task (untrusted data):" in body["context"]
        if entry != "camel_step":
            assert context in body["context"]
        if entry.startswith("camel"):
            assert "Parent constraint: avoid unsupported conclusions." in body["context"]
            assert "Earlier evidence disagrees." in body["context"]
        assert len(body["context"]) <= 10000
    assert retriever.inputs[0]["query"] == "RAG evidence limitations"
    assert task == original
    assert_schema(result)


@pytest.mark.parametrize("structured", [False, True])
def test_real_camel_worker_completes_long_instruction(tmp_path, structured):
    agent, model, _ = make_searcher(tmp_path)
    worker = SingleAgentWorker("Agent2", agent, use_agent_pool=False,
                               use_structured_output_handler=structured)
    question = long_question(904, "中")
    task = Task(content=question, id="long-worker-task")
    state = asyncio.run(worker._process_task(task, []))
    assert state == TaskState.DONE
    assert question in model.inputs[0]["context"]
    assert question in model.inputs[1]["context"]


def test_research_retry_ignores_attempt_log_but_keeps_the_task_and_handoff(tmp_path):
    agent, model, retriever = make_searcher(tmp_path)
    worker = SingleAgentWorker("Agent2", agent, use_agent_pool=False)
    question = long_question(904, "中")
    parent = Task(id="group", content="[群聊上下文]\nPrevious round.\n\n[当前请求]\nPreserve the date constraint.")
    source = Task(id="group.1", content="Find candidate sources", result="Upstream fact: use the official record.",
                  state=TaskState.DONE)
    task = Task(id="group.2", content=question, parent=parent,
                additional_info={"worker_attempts": [{"description": "OLD_ATTEMPT " + question * 14}]})

    assert asyncio.run(worker._process_task(task, [source])) == TaskState.DONE
    for request in model.inputs:
        assert question in request["context"]
        assert "Preserve the date constraint." in request["context"]
        assert "Upstream fact: use the official record." in request["context"]
        assert "OLD_ATTEMPT" not in request["context"]
    assert len(retriever.inputs) == 1


@pytest.mark.parametrize("entry", ["execute", "run", "json_step", "camel_step", "camel_json"])
def test_oversized_combined_context_preserves_complete_task(tmp_path, entry):
    agent, model, retriever = make_searcher(tmp_path)
    question = long_question(904, "中")
    task = {"query": question, "context": "c" * 9800}
    if entry == "execute":
        result = agent.execute_task(task)
    elif entry == "run":
        result = agent.run(dict(task, type="research"))
    elif entry == "json_step":
        result = agent.step(json.dumps(task)).info["research_result"]
    else:
        prompt = str(PROCESS_TASK_PROMPT.format(
            content=question if entry == "camel_step" else json.dumps(task),
            parent_task_content="p" * 10001, dependency_tasks_info="Required final constraint.",
            additional_info={}))
        response = asyncio.run(agent.astep(prompt))
        assert response.msg.parsed.failed is False
        result = response.info["research_result"]
    assert result["status"] == "success"
    assert all(question in body["context"] and len(body["context"]) <= 10000 for body in model.inputs)
    assert all("[Additional context shortened]" in body["context"] for body in model.inputs)
    assert len(retriever.inputs) == 1
    assert_schema(result)


def test_short_task_preserves_camel_dependency_tail_with_oversized_parent(tmp_path):
    agent, model, retriever = make_searcher(tmp_path)
    prompt = str(PROCESS_TASK_PROMPT.format(content="Find evidence.",
        parent_task_content="p" * 10001, dependency_tasks_info="Important tail.", additional_info={}))
    result = agent.step(prompt).info["research_result"]
    assert result["status"] == "success"
    assert "Important tail." in model.inputs[0]["context"]
    assert len(retriever.inputs[0]["context"]) == 10000


def test_short_task_and_full_allowed_context_keep_existing_contract(tmp_path):
    agent, model, retriever = make_searcher(tmp_path)
    context = "c" * 10000
    result = agent.run({"query": "Find evidence.", "context": context})
    assert result["status"] == "success"
    assert model.inputs[0]["question"] == "Find evidence."
    assert all(body["context"] == context for body in model.inputs)
    assert retriever.inputs[0]["context"] == context


@pytest.mark.parametrize("bad_fields", [{"unknown": True}, {"context": []}, {"top_k": 6}])
def test_long_task_normalization_does_not_bypass_other_validation(tmp_path, bad_fields):
    agent, model, retriever = make_searcher(tmp_path)
    result = agent.run({"query": long_question(904, "x"), **bad_fields})
    assert result["errors"][0]["code"] == "INVALID_REQUEST"
    assert not model.inputs and not retriever.inputs


def test_generated_search_query_limit_is_not_widened_by_long_task_support(tmp_path):
    agent, model, retriever = make_searcher(tmp_path, generated_query="q" * 501)
    result = agent.run({"query": long_question(904, "中")})
    assert result["status"] == "error"
    assert result["errors"][0]["code"] == "INVALID_QUERY_OUTPUT"
    assert not retriever.inputs
    assert 1 <= len(model.inputs) <= 2


def test_searcher_handoff_accepts_only_the_shared_model_call_budget():
    result = failure_result({"query": "Find evidence."}, "MODEL_TIMEOUT", "Model timed out.")
    result["metadata"]["model_calls"] = MAX_MODEL_CALLS
    assert _valid_result(result)
    result["metadata"]["model_calls"] += 1
    assert not _valid_result(result)
