import asyncio
import json
from unittest.mock import Mock

import pytest
from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse

from mas.agents.coder import CoderAgent
from mas.agents.coder_models import CoderTask
from mas.core import AgentRuntime
from mas.llm import create_model


def reply(text="Model claims success"):
    return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message("Coder", text)],
                             terminated=False, info={})


@pytest.fixture
def agent(tmp_path):
    with AgentRuntime("coder", data_root=tmp_path, prefer_docker=False) as rt:
        yield CoderAgent(rt, model=create_model("stub"))


def test_fake_success_cannot_complete_task(agent, monkeypatch):
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply('{"failed":false}'))
    result = agent.execute_task(CoderTask("write code"), max_rounds=1)
    assert not result.success and result.status == "budget_exhausted"
    assert agent.runtime.memory.list_episodes()[-1].success is False


@pytest.mark.parametrize("target, success", [("other", False), ("./required", True)])
def test_task_requires_requested_test_path(agent, monkeypatch, target, success):
    def scripted(*args, **kwargs):
        result = agent.code_tools.run_tests(target)
        assert result["ok"], result
        return reply()

    monkeypatch.setattr(ChatAgent, "step", scripted)
    result = agent.execute_task(CoderTask(
        "run the acceptance tests", test_path="required",
        inputs={
            "required/test_check.py": "def test_required(): assert True",
            "other/test_check_other.py": "def test_other(): assert True",
        },
    ), max_rounds=1)
    assert result.success is success
    assert result.tests["test_path"] == target.removeprefix("./")
    if not success:
        assert "验收要求运行 required" in result.error


def test_real_feedback_repairs_in_next_round_and_records_failure(agent, monkeypatch):
    rounds = []

    def scripted(self, message, response_format=None):
        rounds.append(message)
        code = agent.code_tools
        code.write_code("answer.py", "def answer(): return " + ("1" if len(rounds) == 1 else "2"))
        if len(rounds) == 1:
            code.write_code("tests/test_answer.py", "from answer import answer\ndef test_answer(): assert answer() == 2")
        code.run_tests()
        return reply("Implemented answer")

    monkeypatch.setattr(ChatAgent, "step", scripted)
    result = agent.execute_task(CoderTask("implement answer", task_id="child-1", parent_id="parent"))
    assert result.success and result.rounds == 2 and result.tests["passed"] == 1
    assert "验收尚未通过" in rounds[1]
    episodes = agent.runtime.memory.list_episodes()
    assert [ep.success for ep in episodes] == [False, True]
    assert all(ep.task_id == "child-1" and ep.parent_id == "parent" for ep in episodes)
    assert any(not a["ok"] for a in episodes[0].actions)
    assert {a["path"] for a in result.artifacts} == {"answer.py", "tests/test_answer.py"}
    saved = json.loads((agent.runtime.memory.dir / "coder_tasks.jsonl").read_text(encoding="utf-8"))
    assert saved["success"] is True and saved["parent_id"] == "parent"


def test_handoff_is_structured_and_not_marked_completed(agent, monkeypatch):
    def scripted(*args, **kwargs):
        agent.request_handoff("searcher", "需要 API 资料", "请提供官方接口说明及来源")
        return reply("need sources")
    monkeypatch.setattr(ChatAgent, "step", scripted)
    result = agent.execute_task(CoderTask("use external API"))
    assert result.status == "needs_input" and not result.success and result.rounds == 1
    assert result.handoff["target"] == "searcher"


def test_clone_fresh_tools_and_task_state(agent, monkeypatch):
    agent.session.handoff = {"target": "human"}
    clone = agent.clone()
    assert clone.runtime is agent.runtime and clone.session is not agent.session
    assert clone.code_tools is not agent.code_tools and clone.session.handoff is None
    assert clone.code_tools.session is clone.git_tools.session is clone.session
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply())
    result = asyncio.run(clone.astep("do work"))
    assert result.msg.parsed.failed is True
    assert json.loads(result.msg.content)["failed"] is True


def test_git_only_acceptance_does_not_require_tests(agent, monkeypatch):
    def scripted(*args, **kwargs):
        agent.git_tools.git_init()
        return reply("initialized")
    monkeypatch.setattr(ChatAgent, "step", scripted)
    result = agent.execute_task(CoderTask("init repository", required_tools=("git_init",)))
    assert result.success and result.tests is None


def test_consecutive_tasks_do_not_reuse_success(agent, monkeypatch):
    def scripted(*args, **kwargs):
        agent.code_tools.write_code("tests/test_a.py", "def test_a(): assert True")
        agent.code_tools.run_tests()
        return reply()
    monkeypatch.setattr(ChatAgent, "step", scripted)
    assert agent.execute_task(CoderTask("test first task")).success
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply())
    assert not agent.execute_task(CoderTask("second task"), max_rounds=1).success


def test_schema_registration_and_input_import(agent, monkeypatch):
    assert len(agent._internal_tools) == 15
    def scripted(*args, **kwargs):
        agent.code_tools.run_code("main.py")
        return reply()
    monkeypatch.setattr(ChatAgent, "step", scripted)
    result = agent.execute_task(CoderTask("run supplied code", required_tools=("run_code",),
                                         inputs={"main.py": "print('hello')"}))
    assert result.success and result.artifacts[0]["path"] == "main.py"


def test_model_exception_is_failed_and_recorded(agent, monkeypatch):
    monkeypatch.setattr(ChatAgent, "step", Mock(side_effect=RuntimeError("fake model failure")))
    result = agent.execute_task(CoderTask("task"))
    assert not result.success and "fake model failure" in result.error
    assert agent.runtime.memory.list_episodes()[-1].success is False


def test_real_camel_tool_calling_and_worker_clone(tmp_path):
    from camel.societies.workforce.single_agent_worker import SingleAgentWorker
    from camel.tasks import Task
    from camel.tasks.task import TaskState
    from scripts.smoke_coder import ScriptedCoderModel

    actions = [("write_code", {"path": "tests/test_actual.py", "code": "def test_a(): assert True"}),
               ("run_tests", {})]
    with AgentRuntime("coder", data_root=tmp_path, prefer_docker=False) as rt:
        agent = CoderAgent(rt, model=ScriptedCoderModel(actions))
        worker = SingleAgentWorker("coder", worker=agent, use_agent_pool=False,
                                   use_structured_output_handler=False)
        task = Task(content="write a test and run it", id="worker-test")
        state = asyncio.run(worker._process_task(task, []))
        assert state == TaskState.DONE, task.result
        assert rt.memory.list_episodes()[-1].success is True
        assert agent.session.actions == []  # 执行发生在 fresh clone，工具状态不回流到原实例。


def test_reading_alone_cannot_complete_worker_task(agent, monkeypatch):
    def scripted(*args, **kwargs):
        agent.code_tools.list_code()
        return reply()
    monkeypatch.setattr(ChatAgent, "step", scripted)
    response = agent.step("implement code")
    assert response.msg.parsed.failed


def test_async_clones_serialize_work_on_shared_workspace(agent, monkeypatch):
    import threading
    import time
    active, peak = 0, 0
    guard = threading.Lock()

    def scripted(*args, **kwargs):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with guard:
            active -= 1
        return reply()

    monkeypatch.setattr(ChatAgent, "step", scripted)
    async def concurrent():
        await asyncio.gather(agent.clone().astep("one"), agent.clone().astep("two"))
    asyncio.run(concurrent())
    assert peak == 1
