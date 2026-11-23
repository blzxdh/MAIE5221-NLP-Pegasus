"""私聊 / 群聊路由的离线测试：不调用真实模型，Workforce 用假实现。"""
import json
from types import SimpleNamespace

from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse
from camel.societies.workforce.utils import TaskResult
from camel.tasks import Task
from camel.tasks.task import TaskState

from mas.core import AgentRuntime
from mas.core.base_agent import MasAgent
from mas.llm import create_model
from mas.orchestration.chat import ChatRouter, chat_loop, parse_message, reply_text


def _response(text, **info):
    return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message("a", text)], terminated=False, info=info)


class FakeAgent:
    def __init__(self, aid, reply=None, error=None):
        self.agent_id, self.reply, self.error = aid, reply or f"{aid} 收到", error
        self.received, self.current_task_id, self.current_parent_id = [], None, None

    def step(self, body):
        self.received.append((body, self.current_task_id))
        if self.error:
            raise self.error
        return _response(self.reply)


class FakeWorkforce:
    def __init__(self):
        self._children = [SimpleNamespace(node_id="n1", description="searcher: 联网检索"),
                          SimpleNamespace(node_id="n2", description="filer: 文件操作")]
        self.prompts = []

    def run(self, wf, prompt, task_id):
        self.prompts.append(prompt)
        task = Task(content=prompt, id=task_id)
        task.subtasks = [Task(content="查资料", id=f"{task_id}.1"), Task(content="写文件", id=f"{task_id}.2")]
        task.subtasks[0].assigned_worker_id, task.subtasks[1].assigned_worker_id = "n1", "n2"
        task.subtasks[0].state = task.subtasks[1].state = TaskState.DONE
        task.state, task.result = TaskState.DONE, "已完成：notes.md"
        return task


def _router(tmp_path, **agents):
    agents = agents or {"searcher": FakeAgent("searcher"), "filer": FakeAgent("filer")}
    wf = FakeWorkforce()
    return ChatRouter(agents, wf, run_task=wf.run, run_id="r1", log_dir=tmp_path), agents, wf


def _log(tmp_path):
    return [json.loads(line) for line in (tmp_path / "chat.jsonl").read_text(encoding="utf-8").splitlines()]


def test_parse_message_keeps_unknown_mentions_and_dedups():
    p = parse_message("@filer @filer 发邮件给 @bob", ("filer", "coder"))
    assert p.targets == ["filer"] and p.body == "发邮件给 @bob"
    assert parse_message("@bob 你好", ("filer",)).is_group


def test_private_message_reaches_only_target_and_is_logged(tmp_path):
    router, agents, wf = _router(tmp_path)
    [reply] = router.handle("@filer 列出文件")
    assert reply.sender == "filer" and reply.channel == "private:filer" and reply.content == "filer 收到"
    assert agents["filer"].received[0][0] == "列出文件"
    assert agents["filer"].received[0][1].startswith("chat-")   # episode 带私聊 task_id
    assert agents["filer"].current_task_id is None               # 结束后恢复
    assert agents["searcher"].received == [] and wf.prompts == []
    log = _log(tmp_path)
    assert [(e["sender"], e["channel"]) for e in log] == [("human", "private:filer"), ("filer", "private:filer")]


def test_multiple_mentions_are_separate_private_chats(tmp_path):
    router, agents, _ = _router(tmp_path)
    replies = router.handle("@searcher @filer 自我介绍")
    assert [r.sender for r in replies] == ["searcher", "filer"]
    assert all(a.received[0][0] == "自我介绍" for a in agents.values())


def test_group_message_goes_to_workforce_with_group_context_only(tmp_path):
    router, agents, wf = _router(tmp_path)
    router.handle("@filer 我的密码是 123")
    [first] = router.handle("查一下 CAMEL 是什么")
    assert wf.prompts[0] == "查一下 CAMEL 是什么"       # 首条群聊无上下文
    assert first.sender == "planner" and first.success is True
    assert [(s["worker"], s["state"]) for s in first.subtasks] == [("searcher", "DONE"), ("filer", "DONE")]
    assert "子任务" in first.render() and "searcher" in first.render()
    router.handle("把结果写成 md")
    second_prompt = wf.prompts[1]
    assert "查一下 CAMEL 是什么" in second_prompt and "已完成：notes.md" in second_prompt
    assert "密码" not in second_prompt                  # 私聊对群聊不可见
    assert all(a.received == [] for name, a in agents.items() if name != "filer")
    group = [e for e in _log(tmp_path) if e["channel"] == "group"]
    assert [e["sender"] for e in group] == ["human", "planner", "human", "planner"]
    assert group[1]["subtasks"][0]["worker"] == "searcher"


def test_failures_are_reported_and_do_not_stop_chat(tmp_path):
    router, _, wf = _router(tmp_path, coder=FakeAgent("coder", error=RuntimeError("沙箱不可用")))
    [reply] = router.handle("@coder 跑测试")
    assert reply.success is False and "沙箱不可用" in reply.content
    wf.run = lambda *a: (_ for _ in ()).throw(TimeoutError("超时"))
    router._run_task = wf.run
    [reply] = router.handle("大家一起做")
    assert reply.success is False and "超时" in reply.content
    assert len(_log(tmp_path)) == 4


def test_group_without_workforce_explains_private_only(tmp_path):
    router = ChatRouter({"filer": FakeAgent("filer")}, None, log_dir=tmp_path)
    [reply] = router.handle("帮我整理笔记")
    assert "@filer" in reply.content and reply.success is None


def test_commands(tmp_path):
    router, _, _ = _router(tmp_path)
    assert router.handle("/agents")[0].render().startswith("@searcher")
    assert "暂无记录" in router.handle("/history")[0].content
    router.handle("@filer hi")
    assert "private:filer" in router.handle("/history 5")[0].content
    assert "用法" in router.handle("/history x")[0].content
    assert "未知命令" in router.handle("/foo")[0].content
    assert router.handle("   ") == [] and "为空" in router.handle("@filer")[0].content


def test_reply_text_unwraps_worker_results():
    wrapped = TaskResult(content=json.dumps({"summary": "写好了 a.md", "success": True}), failed=False)
    msg = BaseMessage.make_assistant_message("filer", wrapped.model_dump_json())
    msg.parsed = wrapped
    assert reply_text(ChatAgentResponse(msgs=[msg], terminated=False, info={})) == ("写好了 a.md", True)
    coder = json.dumps({"summary": "测试失败", "success": False, "error": "1 failed"})
    assert reply_text(_response(coder)) == ("测试失败\n错误：1 failed", False)
    research = {"status": "success", "evidence_summary": [{"statement": "CAMEL 是多智能体框架", "citations": ["S1"]}],
                "sources": [{"source_id": "S1", "title": "CAMEL", "url": "https://github.com/camel-ai/camel"}]}
    text, ok = reply_text(_response("{}", research_result=research))
    assert ok is True and "[S1]" in text and "https://github.com/camel-ai/camel" in text
    assert reply_text(_response("普通回复", task_outcome={"success": None})) == ("普通回复", None)


def test_private_chat_with_real_agent_keeps_its_own_memory(tmp_path):
    coder = MasAgent(AgentRuntime("coder"), "你是测试 agent", model=create_model("stub"))
    filer = MasAgent(AgentRuntime("filer"), "你是测试 agent", model=create_model("stub"))
    router = ChatRouter({"coder": coder, "filer": filer}, None, log_dir=tmp_path)
    [reply] = router.handle("@coder 记住暗号 7788")
    assert reply.sender == "coder" and reply.task_id.startswith("chat-")
    coder_chat = json.dumps(coder.runtime.memory.load_chat(None), ensure_ascii=False)
    assert "7788" in coder_chat
    assert "7788" not in json.dumps(filer.runtime.memory.load_chat(None), ensure_ascii=False)
    assert [e.task_id for e in coder.runtime.memory.list_episodes()][-1] == reply.task_id


def test_chat_loop_runs_until_quit(tmp_path):
    router, _, _ = _router(tmp_path)
    inputs, out = iter(["@filer hi", "大家好", "/quit", "不会执行"]), []
    chat_loop(router, input_fn=lambda _: next(inputs), output_fn=out.append)
    text = "\n".join(out)
    assert "[私聊] filer" in text and "[群聊] planner" in text and "chat.jsonl" in text
    assert len(_log(tmp_path)) == 4


def test_research_errors_show_codes():
    research = {"status": "error", "evidence_summary": [], "sources": [],
                "errors": [{"code": "HTTP_ERROR", "message": "A search candidate could not be retrieved."}]}
    text, ok = reply_text(_response("{}", research_result=research))
    assert ok is False and "HTTP_ERROR" in text and text.startswith("[error]")


def test_group_result_with_subtask_json_is_readable(tmp_path):
    from mas.orchestration.chat import format_result_text
    research = json.dumps({"schema_version": "1.2", "status": "success",
                           "evidence_summary": [{"statement": "3.13 有新 REPL", "citations": ["S1"]}],
                           "sources": [{"source_id": "S1", "title": "What's New", "url": "https://docs.python.org/3.13/whatsnew/3.13.html"}],
                           "errors": []}, ensure_ascii=False)
    filer = json.dumps({"summary": "已写入 notes/py313.md", "success": True}, ensure_ascii=False)
    raw = f"--- Subtask t-1.1 Result ---\n{research}\n\n--- Subtask t-1.2 Result ---\n{filer}"
    text = format_result_text(raw)
    assert "【t-1.1】" in text and "3.13 有新 REPL [S1]" in text and "docs.python.org" in text
    assert "【t-1.2】\n已写入 notes/py313.md" in text and "schema_version" not in text
    worker_result = json.dumps({"content": "已核对 brief.md", "failed": False}, ensure_ascii=False)
    assert format_result_text(json.dumps(worker_result)) == "已核对 brief.md"
    assert format_result_text(json.dumps({"content": worker_result})) == "已核对 brief.md"
    assert format_result_text("普通文本") == "普通文本"


def test_legacy_empty_coder_summary_uses_readable_receipts():
    from mas.orchestration.chat import format_result_text

    raw = json.dumps({'agent_id': 'release', 'success': True, 'summary': '',
                      'artifacts': [{'path': 'dashboard.py', 'sha256': 'hidden'}],
                      'tests': {'summary': '26 passed'}})
    text = format_result_text(raw)
    assert 'dashboard.py' in text and '26 passed' in text
    assert 'sha256' not in text and 'hidden' not in text


def test_group_result_unwraps_fenced_worker_envelope():
    from mas.orchestration.chat import format_result_text

    envelope = json.dumps({"content": "已保存并回读 presentation_brief.md", "failed": False}, ensure_ascii=False)
    fenced = f"```json\n{envelope}\n```"
    result = json.dumps({"success": True, "summary": fenced}, ensure_ascii=False)
    assert format_result_text(f"--- Subtask t-1.1 Result ---\n{result}") == (
        "【t-1.1】\n已保存并回读 presentation_brief.md"
    )
    example = '```json\n{"content": "示例"}\n```'
    assert format_result_text(example) == example
