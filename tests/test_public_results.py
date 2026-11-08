import asyncio
import json
from types import SimpleNamespace

import pytest
from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse
from camel.societies.workforce.single_agent_worker import SingleAgentWorker
from camel.tasks import Task
from camel.tasks.task import TaskState

from mas.core import AgentRuntime
from mas.core.base_agent import MasAgent
from mas.llm import create_model
from mas.results import ToolResult
from scripts.smoke_memory import MemoryDemoModel, accept, quantity_validation


def response(value=None, *, tool=True, text="I succeeded"):
    calls = [SimpleNamespace(tool_name="operation", args={"input": "data"}, result=value)] if tool else []
    return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message("test", text)], terminated=False,
                             info={"tool_calls": calls})


@pytest.mark.parametrize("value, expected", [
    ({"ok": True}, True), ({"ok": False}, False), ({"exit_code": 7}, False),
    ({"exit_code": 0}, True), ({"ok": True, "exit_code": 2}, False),
    ({"ok": True, "timed_out": True}, False), ({"ok": True, "error": "broken"}, False),
    ("ERROR: unavailable", False), ('{"ok":false,"error":"broken"}', False),
    ([{"error": "DNS_ERROR"}], False), ("File created", None), ({"ok": "false"}, None),
    ([], None), ({"sources": ["a"]}, None), ("exit_code=2\nfailed", False),
])
def test_tool_result_does_not_infer_success_from_claims(value, expected):
    assert ToolResult.from_value(value).ok is expected


def test_failure_record_captures_exit_code_timeout_and_real_status(monkeypatch):
    agent = MasAgent(AgentRuntime("filer"), "test", model=create_model("stub"))
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: response({"ok": True, "exit_code": 3,
                                                                   "timed_out": True}))
    result = agent.step("run task")
    episode = agent.runtime.memory.list_episodes()[0]
    assert episode.success is False and episode.status == "failed"
    assert episode.actions[0]["ok"] is False
    assert episode.actions[0]["exit_code"] == 3 and episode.actions[0]["timed_out"]
    assert result.info["task_outcome"]["success"] is False


def test_no_tools_and_successful_read_do_not_prove_task_completion(monkeypatch):
    agent = MasAgent(AgentRuntime("filer"), "test", model=create_model("stub"))
    for raw in (response(tool=False), response({"ok": True, "data": "file contents"})):
        monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: raw)
        result = agent.step("write a file")
        assert result.info["task_outcome"]["success"] is None
    assert agent.runtime.memory.stats()["unverified_episodes"] == 2
    assert agent.runtime.memory.stats()["success_rate"] == 0


def test_validator_checks_actual_file_instead_of_model_text(monkeypatch):
    runtime = AgentRuntime("filer")
    agent = MasAgent(runtime, "test", model=create_model("stub"),
                     result_validator=lambda response: runtime.workspace.exists("answer.md"))
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: response(tool=False))
    assert agent.step("write answer.md").info["task_outcome"]["success"] is False
    runtime.workspace.write_text("answer.md", "actual artifact")
    assert agent.step("write answer.md").info["task_outcome"]["success"] is True


def test_secret_redaction_covers_tasks_arguments_outputs_and_chat(monkeypatch):
    secret = "TEST-PRIVATE-KEY-12345"
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)
    agent = MasAgent(AgentRuntime("filer"), "test", model=create_model("stub"))
    record = response({"ok": False, "error": secret}, text=secret)
    record.info["tool_calls"][0].args = {"value": secret, "token": "unknown-token"}
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: record)
    agent.step("task " + secret)
    for file in agent.runtime.memory.dir.glob("*.json*"):
        assert secret not in file.read_text()
        assert "unknown-token" not in file.read_text()


def test_actual_tool_loop_preserves_typed_result_and_async_records_once():
    runtime = AgentRuntime("filer")
    agent = MasAgent(runtime, "test", tools=[quantity_validation], model=MemoryDemoModel(),
                     result_validator=accept, auto_reflect=False)
    result = asyncio.run(agent.astep("quantity_validation 42"))
    assert result.info["tool_results"][0]["ok"] is False
    assert len(runtime.memory.list_episodes()) == 1
    assert runtime.memory.list_episodes()[0].success is False


@pytest.mark.parametrize("agent_id", ["filer", "coder"])
def test_worker_cannot_override_missing_evidence_with_failed_false(monkeypatch, agent_id):
    agent = MasAgent(AgentRuntime(agent_id), "test", model=create_model("stub"))
    agent.enforce_worker_result = True
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: response(tool=False, text='{"content":"done","failed":false}'))
    worker = SingleAgentWorker("filer", worker=agent, use_agent_pool=False,
                               use_structured_output_handler=False)
    task = Task(content="create a file", id="worker-no-evidence")
    assert asyncio.run(worker._process_task(task, [])) == TaskState.FAILED
    assert json.loads(task.result)["success"] is None
