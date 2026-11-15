"""Planner 分派、真实 CAMEL worker 和各 Agent 的经历必须关联同一任务。"""
import asyncio
import json
import threading

import pytest
from camel.tasks import Task
from camel.tasks.task import TaskState
from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse

from mas.agents.coder import build_coder
from mas.agents.searcher import build_searcher, failure_result
from mas.core import AgentRuntime
from mas.core.base_agent import MasAgent
from mas.core.task_context import worker_task
from mas.llm import create_model
from mas.orchestration.planner import build_workforce
from mas.orchestration.worker import TaskAwareWorker


def make_worker(agent_id="filer", **kwargs):
    agent = MasAgent(AgentRuntime(agent_id), "test worker", model=create_model("stub"),
                     result_validator=lambda response: True)
    agent.enforce_worker_result = True
    return agent, TaskAwareWorker("test worker", agent, **kwargs)


@pytest.mark.parametrize("pool", [True, False])
@pytest.mark.parametrize("structured", [True, False])
def test_real_worker_binds_borrowed_clone_and_cleans_pool(pool, structured):
    agent, node = make_worker(use_agent_pool=pool, use_structured_output_handler=structured)
    root = Task(content="parent request", id="root-1")
    task = Task(content="worker request", id="child-1", parent=root)
    assert asyncio.run(node._process_task(task, [])) == TaskState.DONE
    episode = agent.runtime.memory.list_episodes()[-1]
    assert (episode.task_id, episode.parent_id) == ("child-1", "root-1")
    assert json.loads(task.result)["task_id"] == "child-1"
    assert worker_task.get() is None
    assert agent.current_task_id is None
    if pool:
        assert all(a.current_task_id is None and a.current_parent_id is None
                   for a in node.agent_pool._available_agents)


def test_parallel_tasks_and_retries_keep_separate_identity():
    agent, node = make_worker(pool_max_size=2)
    left = Task(content="left", id="left", parent=Task(content="left parent", id="parent-left"))
    right = Task(content="right", id="right", parent=Task(content="right parent", id="parent-right"))

    async def execute():
        await asyncio.gather(node._process_task(left, []), node._process_task(right, []))
        await node._process_task(left, [])

    asyncio.run(execute())
    ids = [(e.task_id, e.parent_id) for e in agent.runtime.memory.list_episodes()]
    assert ids.count(("left", "parent-left")) == 2
    assert ids.count(("right", "parent-right")) == 1
    assert worker_task.get() is None


def test_nested_task_uses_immediate_parent_and_root_has_no_parent():
    agent, node = make_worker()
    root = Task(content="root", id="root")
    parent = Task(content="parent", id="parent", parent=root)
    child = Task(content="child", id="child", parent=parent)

    async def execute():
        await node._process_task(child, [])
        await node._process_task(root, [])

    asyncio.run(execute())
    assert [(e.task_id, e.parent_id) for e in agent.runtime.memory.list_episodes()] == [
        ("child", "parent"), ("root", None)]


def test_workforce_registers_task_aware_workers_including_later_additions():
    agent, _ = make_worker()
    workforce = build_workforce({"filer": agent}, model=create_model("stub"))
    extra, _ = make_worker("coder")
    workforce.add_single_agent_worker("extra", extra)
    assert all(isinstance(child, TaskAwareWorker) for child in workforce._children)


def test_coder_does_not_replace_dispatched_task_id():
    agent = build_coder(AgentRuntime("coder"), model=create_model("stub"))
    node = TaskAwareWorker("coder", agent)
    task = Task(content="write code", id="assigned-code", parent=Task(content="root", id="root-code"))
    assert asyncio.run(node._process_task(task, [])) == TaskState.FAILED
    episode = agent.runtime.memory.list_episodes()[-1]
    assert (episode.task_id, episode.parent_id) == ("assigned-code", "root-code")
    assert json.loads(task.result)["task_id"] == "assigned-code"
    # 独立调用继续生成自己的 ID，防止复用已结束的委派任务。
    agent.step("private task")
    private = agent.runtime.memory.list_episodes()[-1]
    assert private.task_id != "assigned-code" and private.parent_id is None


@pytest.mark.parametrize("pool", [True, False])
def test_dispatched_coder_keeps_cancellation_behavior(pool, monkeypatch):
    """任务身份扩展不能吞掉 main 新增的取消停点。"""
    stop = threading.Event()
    agent = build_coder(AgentRuntime("coder"), model=create_model("stub"))
    agent.stop_event = stop
    node = TaskAwareWorker("coder", agent, use_agent_pool=pool)
    observations = []

    def cancel_during_step(actual, *args, **kwargs):
        observations.append((actual.current_task_id, actual.current_parent_id))
        stop.set()
        blocked = actual.code_tools.write_code("late.py", "pass")
        assert not blocked["ok"]
        return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message("Coder", "stopped")],
                                 terminated=False, info={})

    monkeypatch.setattr(ChatAgent, "step", cancel_during_step)
    task = Task(id="stopped-child", content="code", parent=Task(id="goal", content="goal"))
    assert asyncio.run(node._process_task(task, [])) == TaskState.FAILED
    assert observations == [("stopped-child", "goal")]
    episode = agent.runtime.memory.list_episodes()[-1]
    assert (episode.task_id, episode.parent_id) == ("stopped-child", "goal")
    assert not agent.runtime.workspace.resolve("late.py").exists()
    assert worker_task.get() is None
    if pool:
        assert all(a.current_task_id is None and a.current_parent_id is None
                   for a in node.agent_pool._available_agents)


def test_dispatched_coder_handoff_stops_without_losing_identity():
    from scripts.smoke_coder import ScriptedCoderModel

    model = ScriptedCoderModel([
        ("request_handoff", {"target": "planner", "reason": "missing API", "needed_input": "spec.md"}),
        ("write_code", {"path": "late.py", "code": "pass"}),
    ])
    agent = build_coder(AgentRuntime("coder"), model=model)
    node = TaskAwareWorker("coder", agent)
    task = Task(id="handoff-child", content="use API", parent=Task(id="goal", content="goal"))
    assert asyncio.run(node._process_task(task, [])) == TaskState.FAILED
    assert model.calls == 1
    result = json.loads(task.result)
    assert result["task_id"] == result["handoff"]["task_id"] == "handoff-child"
    episode = agent.runtime.memory.list_episodes()[-1]
    assert (episode.task_id, episode.parent_id) == ("handoff-child", "goal")
    assert not agent.runtime.workspace.resolve("late.py").exists()
    assert worker_task.get() is None
    assert all(a.current_task_id is None and a.current_parent_id is None
               for a in node.agent_pool._available_agents)


def test_searcher_propagates_ids_into_research_and_episode():
    class Engine:
        def run(self, task):
            assert task["task_id"] == "assigned-search"
            return failure_result(task, "OFFLINE_FIXTURE", "controlled failure")

    agent = build_searcher(AgentRuntime("searcher"), model=create_model("stub"), research_agent=Engine())
    node = TaskAwareWorker("searcher", agent)
    task = Task(content="find sources", id="assigned-search", parent=Task(content="root", id="root-search"))
    assert asyncio.run(node._process_task(task, [])) == TaskState.FAILED
    episode = agent.runtime.memory.list_episodes()[-1]
    assert (episode.task_id, episode.parent_id) == ("assigned-search", "root-search")
    assert json.loads(task.result)["task_id"] == "assigned-search"


def test_failure_restores_context_and_clears_pooled_agent(monkeypatch):
    agent, node = make_worker()

    async def fail(*args, **kwargs):
        raise RuntimeError("controlled worker failure")

    monkeypatch.setattr(MasAgent, "astep", fail)
    task = Task(content="task", id="failed-child", parent=Task(content="root", id="failed-root"))
    assert asyncio.run(node._process_task(task, [])) == TaskState.FAILED
    assert worker_task.get() is None
    assert all(a.current_task_id is None and a.current_parent_id is None
               for a in node.agent_pool._available_agents)
