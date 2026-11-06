from __future__ import annotations

from types import SimpleNamespace

import pytest
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse

from mas.agents import BUILDERS
from mas.agents.filer import FilerAgent, build_filer
from mas.agents.searcher import SearcherAgent, build_searcher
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


@pytest.fixture
def searcher(tmp_path):
    with AgentRuntime("searcher", data_root=tmp_path) as rt:
        yield build_searcher(rt, model=create_model("stub"))


def test_builders_registered():
    assert BUILDERS["filer"] is build_filer
    assert BUILDERS["searcher"] is build_searcher


def test_agents_use_expected_classes(filer, searcher):
    assert isinstance(filer, FilerAgent) and isinstance(searcher, SearcherAgent)


def test_system_prompts_state_the_rules():
    from mas.agents import filer as filer_module
    from mas.agents import searcher as searcher_module

    assert ".md" in filer_module.SYSTEM and ".txt" in filer_module.SYSTEM
    assert "批准" in filer_module.SYSTEM and "ERROR:" in filer_module.SYSTEM
    assert "write_file" in filer_module.SYSTEM
    assert "web_search" in searcher_module.SYSTEM and "URL" in searcher_module.SYSTEM
    assert "ERROR:" in searcher_module.SYSTEM


# ------------------------------- Filer -------------------------------
@pytest.mark.parametrize(
    "text, calls, success",
    [
        ("已写入 notes/a.md", [tool_call("write_file")], True),
        ("已删除 a.md", [tool_call("delete_file")], True),
        ("文件已创建", [], False),                        # 只口头报成功，没有工具证据
        ("已创建 a.md", [tool_call("read_file")], False),  # 调了工具，但不是写操作
        ("完成。ERROR: 文件不存在：a.md", [tool_call("read_file")], False),
        ("这个目录里有 a.md 和 b.md", [], True),           # 没有声称变更，不要求工具证据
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


# ------------------------------ Searcher -----------------------------
@pytest.mark.parametrize(
    "text, calls, task_text, success",
    [
        (
            "Python 3.13 引入自由线程 https://docs.python.org/3.13/whatsnew/",
            [tool_call("web_search")],
            "搜索 Python 3.13 的主要新特性",
            True,
        ),
        ("未找到可用的检索结果。", [tool_call("web_search")], "搜索 Python 3.13", True),
        ("Python 3.13 引入了自由线程模式。", [tool_call("web_search")], "搜索 Python 3.13", False),
        (
            "Python 3.13 https://docs.python.org/3.13/whatsnew/",
            [],
            "随便聊聊",
            False,
        ),
        (
            "Python 3.13 引入自由线程 https://docs.python.org/3.13/whatsnew/",
            [],
            "搜索 Python 3.13 的新特性",
            False,
        ),
        ("搜索失败 ERROR: 网络错误", [tool_call("web_search")], "搜索 X", False),
    ],
)
def test_searcher_judge(searcher, text, calls, task_text, success):
    searcher._request_text = task_text
    ok, _, error = searcher.judge_success(reply(text, calls), None)
    assert ok is success
    if not success:
        assert error


def test_searcher_rejects_url_without_tool_call(searcher):
    ok, _, error = searcher.judge_success(
        reply("见 https://example.com/a"), None
    )
    assert ok is False and "没有调用" in error


def test_searcher_step_records_episode(searcher):
    # StubModel 的回答既没有 URL 也没有工具调用，按规则应判失败
    searcher._request_text = "搜索一下今天的新闻"
    searcher.step("搜索一下今天的新闻")
    episode = searcher.runtime.memory.list_episodes()[-1]
    assert episode.success is False
    assert "检索" in (episode.error or "") or "URL" in (episode.error or "")


def test_filer_step_records_episode(filer):
    filer.step("把会议纪要整理成 notes/summary.md")
    episode = filer.runtime.memory.list_episodes()[-1]
    assert episode.success is True


def test_exception_is_a_failure(filer):
    ok, _, error = filer.judge_success(None, RuntimeError("boom"))
    assert ok is False and "boom" in error
