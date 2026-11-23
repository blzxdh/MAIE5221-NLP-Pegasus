from __future__ import annotations

import asyncio
import json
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


def tool_call(name: str, result: str | list = "ok") -> SimpleNamespace:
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
        ("已创建目录 notes/2026", [tool_call("make_dir")], True),
        ("已删除目录 notes/2026", [tool_call("delete_dir")], True),
        ("已创建目录 notes/2026", [tool_call("list_files", result=["notes/"])], False),
        ("文件已创建", [], False),                        # 只口头报成功，没有工具证据
        ("已创建 a.md", [tool_call("read_file")], False),  # 调了工具，但不是写操作
        ("完成。ERROR: 文件不存在：a.md", [tool_call("read_file")], False),
        ("这个目录里有 a.md 和 b.md", [], None),           # 缺少文件工具证据，保留未验证
        ("这个目录里有 a.md", [tool_call("list_files", result=["a.md"])], True),
        # 工具本身失败：基类按真实工具结果判失败，不再看模型怎么说
        ("已写入 a.md", [tool_call("write_file", result="ERROR: 磁盘已满")], False),
    ],
)
def test_filer_judge(filer, text, calls, success):
    ok, result, error = filer.judge_success(reply(text, calls), None)
    assert ok is success
    assert result == text
    assert (error is None) is (success is True)


def test_filer_rejects_claim_without_evidence(filer):
    ok, _, error = filer.judge_success(reply("文件已创建"), None)
    assert ok is False and "没有调用" in error


def test_filer_rejects_write_task_without_tool_call(filer):
    """真实 s-001 里出现过的退化行为：模型把文件内容当回答输出，没有落盘。"""
    filer._request_text = "create notes/py313.md with the feature list"
    ok, _, error = filer.judge_success(reply("# Python 3.13\n- free-threaded"), None)
    assert ok is False and "没有调用" in error


@pytest.mark.parametrize('path,expected', [('notes/py313.md', True), ('notes/other.md', False)])
def test_filer_requires_requested_path_with_tool_call(filer, path, expected):
    filer._request_text = "create notes/py313.md with the feature list"
    filer.runtime.workspace.write_text(path, "# Feature list")
    call = tool_call("write_file")
    call.args = {"path": path}
    ok, _, error = filer.judge_success(
        reply(f"已写入 {path}", [call]), None
    )
    assert ok is expected
    assert (error is None) is expected


def test_report_saved_in_working_directory_is_a_file_mutation(filer):
    filer._request_text = "Deliver a markdown news report saved in the working directory as a .md file."
    ok, _, error = filer.judge_success(reply("Saved the article.", [tool_call("write_file")]), None)
    assert ok is True and error is None


def test_filer_can_choose_file_name_when_only_an_example_is_given(filer):
    filer._request_text = "将报道保存为 Markdown 文件（如 report.md）并回读。"
    filer.runtime.workspace.write_text('campus-news.md', '# Campus news')
    call = tool_call("write_file")
    call.args = {"path": "campus-news.md"}
    ok, _, error = filer.judge_success(reply('已保存 campus-news.md', [call]), None)
    assert ok is True and error is None


def test_filer_accepts_verified_write_after_an_unrelated_read_error(filer):
    filer._request_text = "Write the report in the working directory."
    filer.runtime.workspace.write_text('report.md', '# Checked')
    wrong = tool_call('read_file', 'ERROR: only Markdown supported')
    wrong.args = {'path': 'implementation.py'}
    write = tool_call('write_file')
    write.args = {'path': 'report.md'}
    assert filer.judge_success(reply('Saved.', [wrong, write]), None)[0] is True
    assert filer.judge_success(reply('Saved.', [write, wrong]), None)[0] is False


def test_filer_retry_revalidates_bytes_written_by_the_same_task(filer):
    from mas.core.task_context import TaskIdentity, worker_task

    filer._request_text = "Write and save report.md."
    token = worker_task.set(TaskIdentity('deliver', 'group', filer._request_text))
    try:
        filer.runtime.workspace.write_text('report.md', '# Checked')
        write = tool_call('write_file')
        write.args = {'path': 'report.md'}
        episode = filer.runtime.memory.start_episode(filer._request_text, 'deliver')
        filer._after(episode, reply('Saved.', [write, tool_call('read_file', 'ERROR: earlier attempt incomplete')]))
        read = tool_call('read_file', '# Checked')
        read.args = {'path': 'report.md'}
        assert filer.judge_success(reply('Read back.', [read]), None)[0] is True
        filer.runtime.workspace.write_text('report.md', '# Another version')
        assert filer.judge_success(reply('Read back.', [read]), None)[0] is False
    finally:
        worker_task.reset(token)


@pytest.mark.parametrize('case', ['valid', 'wrong-date', 'existing-file', 'outside-workspace'])
def test_worker_recovers_an_editor_reply_that_never_used_file_tools(filer, case):
    from mas.core.task_context import TaskIdentity, worker_task
    from scripts.smoke_coder import ScriptedCoderModel

    source = 'https://example.org/forum'
    path = '../article.md' if case == 'outside-workspace' else 'news/article.md'
    day = '2025-10-01' if case == 'wrong-date' else '2026-06-18'
    article = f'# Forum\n\nThe forum was held on {day}. [Source]({source})\n\n## Short version\nCampus forum.'
    if case == 'existing-file':
        filer.runtime.workspace.write_text(path, 'Keep the existing article.')

    class RecoverableEditor(ScriptedCoderModel):
        def _run(self, messages, response_format=None, tools=None):
            response = super()._run(messages, response_format, tools)
            if self.calls == 1:
                assert any(tool['function']['name'] == 'write_file' for tool in tools)
                content = 'Let me first check the workspace state, then write and verify the article file.'
            else:
                assert not tools
                content = json.dumps({'path': path, 'content': article})
            response.choices[0].message.content = content
            return response

    agent = build_filer(filer.runtime, model=RecoverableEditor([None, None]))
    agent.enforce_worker_result = True
    event = {'title': 'Forum', 'date': '2026-06-18', 'source_url': source}
    request = 'Write and save the report as news/article.md.'
    token = worker_task.set(TaskIdentity('article', 'news', request,
                                        ('2025-11-22', '2026-11-22'), (event,)))
    try:
        response = asyncio.run(agent.astep(request))
    finally:
        worker_task.reset(token)

    success = case == 'valid'
    assert response.info['task_outcome']['success'] is success
    assert response.msg.parsed.failed is not success
    if success:
        assert filer.runtime.workspace.read_text(path) == article
        assert [call['tool'] for call in response.info['tool_results']] == ['write_file', 'read_file']
    elif case == 'existing-file':
        assert filer.runtime.workspace.read_text(path) == 'Keep the existing article.'
    else:
        assert not filer.runtime.workspace.exists('news/article.md')


def test_directory_only_task_does_not_require_a_file_mutation(filer):
    filer._request_text = "删除 notes/empty 空目录，不要删除任何文件。"
    ok, _, _ = filer.judge_success(reply("已删除空目录", [tool_call("delete_dir")]), None)
    assert ok is True
    ok, _, _ = filer.judge_success(reply("完成", [tool_call("list_files", result=[])]), None)
    assert ok is False


def test_worker_cannot_pass_a_file_write_with_only_mkdir(filer):
    import asyncio

    from camel.tasks import Task
    from camel.tasks.task import TaskState
    from mas.orchestration.worker import TaskAwareWorker
    from scripts.smoke_coder import ScriptedCoderModel

    model = ScriptedCoderModel([("make_dir", {"path": "archive"}), None])
    agent = build_filer(filer.runtime, model=model)
    agent.enforce_worker_result = True
    worker = TaskAwareWorker("filer", agent, use_agent_pool=False)
    task = Task(id="write-report", content="创建 archive 目录，并把指定内容写入该目录中的 report.md。")
    assert asyncio.run(worker._process_task(task, [])) == TaskState.FAILED
    assert filer.runtime.workspace.resolve("archive").is_dir()
    assert not filer.runtime.workspace.exists("archive/report.md")
    assert filer.runtime.memory.list_episodes()[-1].success is False


def test_worker_can_deliver_a_dated_report_from_supplied_material(filer):
    from camel.tasks import Task
    from camel.tasks.task import TaskState
    from mas.orchestration.worker import TaskAwareWorker
    from scripts.smoke_coder import ScriptedCoderModel

    notice = 'The university hosted its campus workshop on 18 June 2026.'
    path = 'report.md'
    article = f'# Workshop\n\n{notice}'
    model = ScriptedCoderModel([('write_file', {'path': path, 'content': article}),
                               ('read_file', {'path': path}), None])
    agent = build_filer(filer.runtime, model=model)
    agent.enforce_worker_result = True
    worker = TaskAwareWorker('editor', agent, use_agent_pool=False)
    worker.artifact_workers = {worker.node_id: filer.runtime}
    parent = Task(id='report', content=f'Write about the recent event using only this supplied notice: {notice}')
    task = Task(id='report.1', content=f'Write the report to {path}.', parent=parent)
    assert asyncio.run(worker._process_task(task, [])) == TaskState.DONE
    assert filer.runtime.workspace.read_text(path) == article


def test_filer_read_only_task_without_evidence_is_unverified(filer):
    filer._request_text = "这个目录里有哪些文件？"
    ok, _, error = filer.judge_success(reply("目前工作区是空的"), None)
    assert ok is None and "未验证" in error


def test_filer_before_records_request_text(filer):
    filer._before("创建 notes/a.md")
    assert "notes/a.md" in filer._request_text


def test_filer_step_without_artifact_stays_unverified(filer):
    response = filer.step("把会议纪要整理成 notes/summary.md")
    episode = filer.runtime.memory.list_episodes()[-1]
    assert episode.success is None
    assert episode.status == "unverified"
    assert not filer.runtime.workspace.exists("notes/summary.md")
    assert response.info["task_outcome"]["success"] is None
    assert filer.runtime.memory.stats()["unverified_episodes"] == 1


def test_unknown_tool_does_not_verify_file_task(filer):
    ok, _, error = filer.judge_success(reply("完成", [tool_call("unrelated_tool")]), None)
    assert ok is None and "未验证" in error


def test_explicit_validator_can_accept_text_only_task(filer):
    filer.result_validator = lambda response: response.msgs[0].content == "符合要求"
    ok, _, error = filer.judge_success(reply("符合要求"), None)
    assert ok is True and error is None


def test_unverified_file_task_is_failed_for_workforce(filer):
    from camel.societies.workforce.utils import TaskResult

    response = filer.step("把会议纪要整理成 notes/summary.md", response_format=TaskResult)
    assert response.msg.parsed.failed is True
    assert response.info["task_outcome"]["status"] == "unverified"


def test_real_tool_loop_preserves_file_operations_memory_and_clones(filer):
    import asyncio

    from camel.societies.workforce.utils import TaskResult
    from scripts.smoke_coder import ScriptedCoderModel

    class FileModel(ScriptedCoderModel):
        def _run(self, messages, response_format=None, tools=None):
            response = super()._run(messages, response_format, tools)
            message = response.choices[0].message
            if not message.tool_calls:
                message.content = '{"content":"file operation completed","failed":false}'
            return response

    model = FileModel([
        ("write_file", {"path": "notes/a.md", "content": "first"}),
        ("read_file", {"path": "notes/a.md"}),
        None,
        ("edit_file", {"path": "notes/a.md", "old": "first", "new": "second"}),
        ("read_file", {"path": "notes/a.md"}),
        None,
        ("delete_file", {"path": "notes/a.md"}),
        None,
    ])
    runtime = filer.runtime
    runtime.policy.approval_fn = lambda action: True
    agent = build_filer(runtime, model=model)
    created = agent.step("创建 notes/a.md", response_format=TaskResult)
    assert created.info["task_outcome"]["success"] is True
    assert not created.msg.parsed.failed
    assert runtime.workspace.read_text("notes/a.md") == "first"

    clone = agent.clone(with_memory=True)
    edited = asyncio.run(clone.astep("修改 notes/a.md", response_format=TaskResult))
    assert edited.info["task_outcome"]["success"] is True
    assert runtime.workspace.read_text("notes/a.md") == "second"
    assert runtime.workspace.read_text(".backup/notes/a.md") == "first"

    deleted = clone.step("删除 notes/a.md", response_format=TaskResult)
    assert deleted.info["task_outcome"]["success"] is True
    assert not runtime.workspace.exists("notes/a.md")
    assert runtime.workspace.read_text(".backup/notes/a.md") == "second"
    assert runtime.memory.stats()["verified_episodes"] == 3
    assert runtime.memory.chat_path.exists()


def test_filer_step_records_failure(filer):
    """StubModel 不会调工具，写文件任务应记为失败而不是"未验证"。"""
    filer.step("create notes/summary.md")
    episode = filer.runtime.memory.list_episodes()[-1]
    assert episode.success is False
    assert episode.task_id


def test_exception_is_a_failure(filer):
    ok, _, error = filer.judge_success(None, RuntimeError("boom"))
    assert ok is False and "boom" in error
