from __future__ import annotations

from types import SimpleNamespace

import pytest
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse

from mas.agents import BUILDERS
from mas.agents.filer import FilerAgent, build_filer
from mas.core import AgentRuntime
from mas.llm import create_model


def reply(text: str, tool_calls: list | None = None) -> ChatAgentResponse:
    return ChatAgentResponse(
        msgs=[BaseMessage.make_assistant_message("agent", text)],
        terminated=False,
        info={"tool_calls": tool_calls or []},
    )


def tool_call(name: str, result: str = "ok") -> SimpleNamespace:
    return SimpleNamespace(tool_name=name, args={}, result=result)


@pytest.fixture
def filer(tmp_path):
    with AgentRuntime("filer", data_root=tmp_path) as rt:
        yield build_filer(rt, model=create_model("stub"))


def test_builder_registered():
    assert BUILDERS["filer"] is build_filer


def test_agent_uses_expected_class(filer):
    assert isinstance(filer, FilerAgent)


def test_system_prompt_states_the_rules():
    from mas.agents import filer as filer_module

    assert ".md" in filer_module.SYSTEM and ".txt" in filer_module.SYSTEM
    assert "批准" in filer_module.SYSTEM and "ERROR:" in filer_module.SYSTEM
    assert "write_file" in filer_module.SYSTEM


@pytest.mark.parametrize(
    "text, calls, success",
    [
        ("已写入 notes/a.md", [tool_call("write_file")], True),
        ("已修改 notes/a.md", [tool_call("edit_file")], True),
        ("已删除 a.md", [tool_call("delete_file")], True),
        ("文件已创建", [], False),                        # 只口头报成功，没有工具证据
        ("已创建 a.md", [tool_call("read_file")], False),  # 调了工具，但不是写操作
        ("完成。ERROR: 文件不存在：a.md", [tool_call("read_file")], False),
        ("这个目录里有 a.md 和 b.md", [], True),           # 没有声称变更，不要求工具证据
        # 工具本身失败：基类按真实工具结果判失败，不再看模型怎么说
        ("已写入 a.md", [tool_call("write_file", result="ERROR: 磁盘已满")], False),
    ],
)
def test_filer_judge(filer, text, calls, success):
    ok, result, error = filer.judge_success(reply(text, calls), None)
    assert ok is success
    assert result == text
    assert (error is None) is success


def test_filer_rejects_claim_without_evidence(filer):
    ok, _, error = filer.judge_success(reply("文件已创建"), None)
    assert ok is False and "没有调用" in error


def test_filer_rejects_write_task_without_tool_call(filer):
    """真实 s-001 里出现过的退化行为：模型把文件内容当回答输出，没有落盘。"""
    filer._request_text = "create notes/py313.md with the feature list"
    ok, _, error = filer.judge_success(reply("# Python 3.13\n- free-threaded"), None)
    assert ok is False and "没有调用" in error


def test_filer_accepts_write_task_with_tool_call(filer):
    filer._request_text = "create notes/py313.md with the feature list"
    ok, _, error = filer.judge_success(
        reply("已写入 notes/py313.md", [tool_call("write_file")]), None
    )
    assert ok is True and error is None


def test_filer_read_only_task_needs_no_tool_call(filer):
    filer._request_text = "这个目录里有哪些文件？"
    ok, _, error = filer.judge_success(reply("目前工作区是空的"), None)
    assert ok is True and error is None


def test_filer_before_records_request_text(filer):
    filer._before("创建 notes/a.md")
    assert "notes/a.md" in filer._request_text


def test_filer_step_records_episode(filer):
    filer.step("把会议纪要整理成 notes/summary.md")
    episode = filer.runtime.memory.list_episodes()[-1]
    assert episode.success is True


def test_filer_step_records_failure(filer):
    """StubModel 不会调工具，写文件任务应记为失败而不是"未验证"。"""
    filer.step("create notes/summary.md")
    episode = filer.runtime.memory.list_episodes()[-1]
    assert episode.success is False
    assert episode.task_id


def test_exception_is_a_failure(filer):
    ok, _, error = filer.judge_success(None, RuntimeError("boom"))
    assert ok is False and "boom" in error
