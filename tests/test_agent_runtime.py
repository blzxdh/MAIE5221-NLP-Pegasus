"""用 CAMEL 自带的 StubModel 离线测试，不需要 API key。"""
import asyncio

from mas.core import AgentRuntime
from mas.core.base_agent import MasAgent
from mas.llm import create_model
from mas.orchestration.chat import parse_message


def _agent(aid="coder"):
    rt = AgentRuntime(aid)
    return MasAgent(rt, "你是测试 agent", model=create_model("stub"))


def test_runtime_isolation():
    a, b = AgentRuntime("coder"), AgentRuntime("filer")
    assert a.workspace.root != b.workspace.root
    assert a.memory.dir != b.memory.dir
    assert a.policy.cfg.secrets == [] and b.policy.cfg.network is False


def test_step_records_episode_and_injects_lessons():
    ag = _agent()
    les = ag.runtime.memory.add_lesson("运行 pytest 前先安装依赖", tags=["pytest"])
    ag.step("帮我运行 pytest")
    ep = ag.runtime.memory.list_episodes()[-1]
    assert ep.success is None and ep.status == "unverified" and ep.used_lessons == [les.lesson_id]
    assert ag.runtime.memory.list_lessons()[0].use_count == 0


def test_astep_also_hooked():
    ag = _agent()
    asyncio.run(ag.astep("hello"))
    assert ag.runtime.memory.stats()["episodes"] == 1


def test_clone_keeps_subclass_and_agent_id():
    ag = _agent()
    c = ag.clone()
    assert isinstance(c, MasAgent) and c.agent_id == "coder" and c.runtime is ag.runtime
    c.step("from clone")
    assert ag.runtime.memory.stats()["episodes"] == 1


def test_build_workforce_offline():
    from mas.orchestration.planner import build_workforce

    m = create_model("stub")
    wf = build_workforce({"coder": MasAgent(AgentRuntime("coder"), "coder", model=m)}, model=m)
    assert wf is not None


def test_parse_message():
    p = parse_message("@coder 写个脚本", ("coder", "filer"))
    assert p.targets == ["coder"] and p.body == "写个脚本" and not p.is_group
    assert parse_message("大家一起做", ("coder",)).is_group
