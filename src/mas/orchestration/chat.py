"""私聊 / 群聊路由。

负责人：B    类别：[自研]
参考：CAMEL camel/toolkits/message_agent_toolkit.py 的 AgentCommunicationToolkit
      （register_agent / send_message / broadcast_message / get_message_history，只覆盖 agent 之间）
自研部分：把人类也作为参与者；"@agent 内容"为私聊，不带 @ 为群聊（交给 planner）

- 私聊：直接调用目标 agent.step(body)，只使用该 agent 自己的对话记忆；私聊内容不进入群聊上下文。
- 群聊：附上最近几条群聊记录，交给 Workforce（planner.run_task）拆解并分派给各 agent。
- 每条消息（含私聊）都写入 data/runs/<run_id>/chat.jsonl，channel 区分 group / private:<agent>。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ..config import runs_dir
from ..core.task_context import TaskIdentity, worker_task
from ..memory.store import JsonlStore
from .acceptance import file_names, requested_outputs
from .artifacts import describe_deliveries, prior_deliveries, restore_deliveries, task_deliveries

_MENTION = re.compile(r"@(\w+)")
HUMAN = "human"
GROUP_CONTEXT_MESSAGES = 6
CONTEXT_CHARS = 500
_FOLLOW_UP = re.compile(r'\b(?:revise|edit|update|shorten|expand|translate)\b.{0,40}'
                        r'\b(?:previous|last|existing|it|that|the (?:file|draft|report))\b'
                        r'|\bmake\s+it\s+(?:shorter|longer|clearer)\b'
                        r'|\b(?:extend|build on|add to)\s+(?:the\s+|our\s+|this\s+)?[^.!?\n]{0,55}'
                        r'\b(?:system|app|application|dashboard|project|implementation)\b'
                        r'|(?:继续|修改|改写|润色|缩短|扩写|翻译|扩展|在).{0,20}'
                        r'(?:上一轮|上一版|刚才|刚刚|现有|这份|那份)', re.I)
_REVISION = re.compile(r'\b(?:revise|edit|update|overwrite|append)\b|改写|修订|更新|编辑|覆盖|追加|修改', re.I)
HELP = (
    "用法：\n"
    "  @searcher 内容       私聊某个 agent（可同时 @ 多个，分别私聊）\n"
    "  内容                 群聊：交给 planner 拆解并分派给各 agent\n"
    "  /agents              查看可私聊的 agent\n"
    "  /history [n]         查看最近 n 条记录（默认 10）\n"
    "  /help                显示帮助\n"
    "  /quit                退出"
)


@dataclass
class ParsedMessage:
    targets: list[str]      # 为空表示群聊
    body: str

    @property
    def is_group(self) -> bool:
        return not self.targets


def parse_message(text: str, known_agents: tuple[str, ...]) -> ParsedMessage:
    targets = [m for m in _MENTION.findall(text) if m in known_agents]
    body = _MENTION.sub(lambda m: "" if m.group(1) in known_agents else m.group(0), text).strip()
    return ParsedMessage(targets=list(dict.fromkeys(targets)), body=body)


@dataclass
class ChatReply:
    sender: str
    channel: str            # "group" 或 "private:<agent_id>"
    content: str
    success: bool | None = None
    task_id: str | None = None
    duration_s: float | None = None
    subtasks: list[dict] = field(default_factory=list)
    artifacts: list[dict] | None = None
    status: str | None = None

    def render(self) -> str:
        if self.channel == "system":
            return self.content
        where = "群聊" if self.channel == "group" else "私聊"
        status = "部分交付" if self.status == "partial" else {True: "完成", False: "失败", None: "未验证"}[self.success]
        lines = [f"[{where}] {self.sender}（{status}" + (f"，{self.duration_s:.1f}s）" if self.duration_s is not None else "）")]
        for sub in self.subtasks:
            lines.append(f"  - 子任务 {sub['id']} → {sub['worker']}：{sub['state']}")
        lines.append(self.content)
        return "\n".join(lines)


def _clip(text: str, limit: int = CONTEXT_CHARS) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _format_research(result: dict) -> str:
    lines = [f"- {item['statement']} [{', '.join(item.get('citations', []))}]"
             for item in result.get("evidence_summary") or []]
    lines += [f"[{s['source_id']}] {s.get('title', '')} {s.get('final_url') or s.get('url', '')}"
              for s in result.get("sources") or []]
    errors = []
    for e in result.get("errors") or []:
        if isinstance(e, dict):
            item = ": ".join(str(v) for v in (e.get("code"), e.get("message")) if v)
            if item and item not in errors:
                errors.append(item)
    if errors:
        lines.append(f"[{result.get('status', 'error')}] " + "; ".join(errors[:5]))
    return "\n".join(lines) or json.dumps(result, ensure_ascii=False)[:2000]


_SUBTASK_HEADER = re.compile(r"^--- Subtask (\S+) Result ---\s*$", re.M)
_JSON_FENCE = re.compile(r"```json[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.IGNORECASE | re.DOTALL)


def format_result_text(raw) -> str:
    """把 worker 的 JSON 结果（含 Workforce 聚合的多段子任务结果）转成可读文本。"""
    text = str(raw or "")
    parts = _SUBTASK_HEADER.split(text)
    if len(parts) > 1:
        blocks = [parts[0].strip()] if parts[0].strip() else []
        for sub_id, body in zip(parts[1::2], parts[2::2]):
            blocks.append(f"【{sub_id}】\n{format_result_text(body.strip())}")
        return "\n\n".join(blocks)
    fenced = _JSON_FENCE.fullmatch(text.strip())
    try:
        payload = json.loads(fenced[1] if fenced else text)
    except (TypeError, ValueError):
        return text
    is_coder = (isinstance(payload, dict) and isinstance(payload.get("artifacts"), list)
                and isinstance(payload.get("agent_id"), str) and type(payload.get("success")) is bool)
    if fenced and not is_coder and not (
        isinstance(payload, dict)
        and isinstance(payload.get("content"), str)
        and isinstance(payload.get("failed"), bool)
    ):
        return text
    if isinstance(payload, str) and payload.lstrip().startswith("{"):
        return format_result_text(payload)
    if isinstance(payload, dict) and "content" in payload and "failed" in payload:
        return format_result_text(payload["content"])
    if isinstance(payload, dict):
        if "evidence_summary" in payload or payload.get("schema_version"):
            return _format_research(payload)
        summary = payload.get("summary") or payload.get("content")
        if summary:
            error = payload.get("error")
            content = format_result_text(summary) if isinstance(summary, str) else str(summary)
            return f"{content}\n错误：{error}" if error and payload.get("success") is not True else content
        if is_coder:
            from ..agents.coder_models import coder_summary

            return coder_summary(payload["artifacts"], payload.get("tests"),
                                 success=payload["success"], error=payload.get("error"))
    return text


def reply_text(response) -> tuple[str, bool | None]:
    """把各 agent 的回复（普通文本 / TaskResult JSON / 检索结果）转成给人看的文本。"""
    info = getattr(response, "info", None) or {}
    if isinstance(info.get("research_result"), dict):
        result = info["research_result"]
        return _format_research(result), result.get("status") in {"success", "partial_success"}
    msgs = getattr(response, "msgs", None) or []
    content = msgs[0].content if msgs else ""
    parsed = getattr(msgs[0], "parsed", None) if msgs else None
    success = (info.get("task_outcome") or {}).get("success")
    raw = getattr(parsed, "content", None) or content
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict) and "content" in payload and "failed" in payload:
            success = not payload["failed"]
            payload = json.loads(payload["content"])
    except (TypeError, ValueError):
        return content, success
    if isinstance(payload, dict):
        if "success" in payload:
            success = payload["success"]
        text = payload.get("summary") or payload.get("content")
        if text:
            error = payload.get("error")
            return (f"{text}\n错误：{error}" if error and success is not True else str(text)), success
    return content, success


def _subtask_rows(task, workforce) -> list[dict]:
    names = {}
    for child in getattr(workforce, "_children", []) or []:
        names[getattr(child, "node_id", None)] = str(getattr(child, "description", "")).split(":", 1)[0]
    rows = []
    for sub in getattr(task, "subtasks", None) or []:
        worker = getattr(sub, "assigned_worker_id", None)
        rows.append({"id": sub.id, "worker": names.get(worker, worker or "未分配"),
                     "state": str(getattr(sub, "state", "")).split(".")[-1]})
    return rows


class ChatRouter:
    """人类 + 多 agent 的消息路由。私聊直达 agent，群聊交给 Workforce。

    agents：{agent_id: MasAgent}；workforce + run_task 用于群聊；
    run_task 默认使用 planner.run_task，测试时可注入假实现。
    """

    def __init__(self, agents: dict, workforce=None, *, run_task: Callable | None = None,
                 run_id: str | None = None, log_dir: Path | str | None = None,
                 context_messages: int = GROUP_CONTEXT_MESSAGES):
        self.agents = agents
        self.workforce = workforce
        if run_task is None and workforce is not None:
            from .planner import run_task as run_task  # 延迟导入，避免无 Workforce 时加载 CAMEL 调度
        self._run_task = run_task
        self.run_id = run_id or f"chat-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
        self.log_dir = Path(log_dir) if log_dir else runs_dir() / self.run_id
        self.context_messages = context_messages
        self.history: list[dict] = []
        self.pending_task: tuple[str, str, str] | None = None
        self._last_deliveries: list[tuple] = []
        self._pending_deliveries: list[tuple] = []

    @property
    def log_path(self) -> Path:
        return self.log_dir / "chat.jsonl"

    def remember_state(self):
        runtimes = getattr(self.workforce, "artifact_workers", {})
        return {
            "pending_task": self.pending_task,
            "last_deliveries": describe_deliveries(self._last_deliveries, runtimes),
            "pending_deliveries": describe_deliveries(self._pending_deliveries, runtimes),
            "imported": {rt.agent_id: rt.imported_artifacts for rt in runtimes.values() if rt.imported_artifacts},
        }

    def restore_state(self, state):
        self.history = [
            row for row in JsonlStore(self.log_path).read_all()
            if isinstance(row, dict) and all(isinstance(row.get(key), str) for key in ("sender", "channel", "content"))
        ]
        runtimes = getattr(self.workforce, "artifact_workers", {})
        self.pending_task = state.get("pending_task")
        self._last_deliveries = restore_deliveries(state.get("last_deliveries", {}), runtimes)
        self._pending_deliveries = restore_deliveries(state.get("pending_deliveries", {}), runtimes)
        imported = state.get("imported", {})
        for runtime in runtimes.values():
            runtime.imported_artifacts.update(imported.get(runtime.agent_id, {}))

    def _log(self, sender: str, channel: str, content: str, **extra) -> dict:
        entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "run_id": self.run_id,
                 "channel": channel, "sender": sender, "content": content,
                 **{k: v for k, v in extra.items() if v is not None}}
        self.history.append(entry)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def group_context(self) -> str:
        """只取群聊记录；私聊对其他 agent 不可见。"""
        group = [e for e in self.history if e["channel"] == "group"][-self.context_messages:]
        return "\n".join(f"{e['sender']}: {_clip(e['content'])}" for e in group)

    def handle(self, text: str) -> list[ChatReply]:
        text = (text or "").strip()
        if not text:
            return []
        if text.startswith("/"):
            return [self._command(text)]
        msg = parse_message(text, tuple(self.agents))
        if not msg.body:
            return [ChatReply("system", "system", "消息内容为空。")]
        if msg.is_group:
            return [self.send(msg.body)]
        return [self.send(msg.body, target) for target in msg.targets]

    def send(self, body: str, target: str | None = None) -> ChatReply:
        """Send literal text to a selected recipient without parsing CLI shortcuts."""
        return self._group(body) if target is None else self._private(target, body)

    def _private(self, agent_id: str, body: str) -> ChatReply:
        channel = f"private:{agent_id}"
        task_id = f"chat-{uuid.uuid4().hex[:8]}"
        self._log(HUMAN, channel, body, recipients=[agent_id], task_id=task_id)
        agent = self.agents[agent_id]
        previous = (getattr(agent, "current_task_id", None), getattr(agent, "current_parent_id", None))
        start = time.time()
        identity_token = worker_task.set(TaskIdentity(task_id, None))
        try:
            if hasattr(agent, "current_task_id"):
                agent.current_task_id, agent.current_parent_id = task_id, None
            content, success = reply_text(agent.step(body))
        except Exception as error:  # 单条消息失败不影响后续对话
            content, success = f"{type(error).__name__}: {error}", False
        finally:
            worker_task.reset(identity_token)
            if hasattr(agent, "current_task_id"):
                agent.current_task_id, agent.current_parent_id = previous
        reply = ChatReply(agent_id, channel, content, success, task_id, round(time.time() - start, 3))
        self._log(agent_id, channel, content, task_id=task_id, success=success, duration_s=reply.duration_s)
        return reply

    def _group(self, body: str) -> ChatReply:
        context = self.group_context()
        pending = self.pending_task
        task_id = pending[0] if pending else f"t-{uuid.uuid4().hex[:8]}"
        self._log(HUMAN, "group", body, recipients=["planner", *self.agents], task_id=task_id)
        if self.workforce is None or self._run_task is None:
            content = "群聊需要 Workforce，目前只能私聊：" + "、".join(f"@{a}" for a in self.agents)
            return ChatReply("system", "group", content, None, task_id)
        prompt = (f"[群聊上下文，最近 {self.context_messages} 条，仅供参考]\n{context}\n\n[当前请求]\n{body}"
                  if context else body)
        if pending:
            _, original, question = pending
            prompt = f"{original}\n\n[澄清问题]\n{question}\n\n[用户补充]\n{body}"
        saved_prompt = prompt
        referenced = set(file_names(body))
        if not _REVISION.search(body):
            referenced -= requested_outputs(body)
        follow_up = bool(_FOLLOW_UP.search(body))
        deliveries = self._pending_deliveries if pending else [
            (sub, record) for sub, record in self._last_deliveries
            if referenced.intersection({record['path'], Path(record['path']).name}) or follow_up
        ]
        if deliveries:
            refs = [{"task_id": sub.id, "role": record["agent"], "file": record["path"]}
                    for sub, record in deliveries]
            # Keep this block outside the current request so prior filenames
            # don't become mandatory outputs of the new turn.
            if "[当前请求]" not in prompt:
                prompt = f"[当前请求]\n{prompt}"
            prompt = f"[已验收的前置文件]\n{json.dumps(refs, ensure_ascii=False)}\n\n{prompt}"
        start = time.time()
        subtasks = []
        awaiting = False
        artifacts = []
        outcome_status = None
        token = prior_deliveries.set(tuple({sub.id: sub for sub, _ in deliveries}.values()))
        try:
            task = self._run_task(self.workforce, prompt, task_id)
            state = str(getattr(task, "state", ""))
            content = format_result_text(getattr(task, "result", "")) or f"任务结束，状态：{state}"
            outcome_status = (getattr(task, "additional_info", None) or {}).get("status")
            awaiting = outcome_status == "needs_input"
            success = state.endswith("DONE") if state and outcome_status not in {"needs_input", "partial"} else None
            subtasks = _subtask_rows(task, self.workforce)
            delivered = [(sub, record) for sub, record, _ in task_deliveries(
                task, getattr(self.workforce, "artifact_workers", {}))]
            artifacts = [record for _, record in delivered]
            if success:
                self._last_deliveries = delivered or self._last_deliveries
            if awaiting:
                self._pending_deliveries = [*deliveries, *delivered]
        except Exception as error:
            content, success = f"{type(error).__name__}: {error}", False
        finally:
            prior_deliveries.reset(token)
        if not awaiting:
            self._pending_deliveries = []
        self.pending_task = (task_id, saved_prompt, content) if awaiting else None
        reply = ChatReply("planner", "group", content, success, task_id, round(time.time() - start, 3), subtasks,
                          artifacts, outcome_status)
        self._log("planner", "group", content, task_id=task_id, success=success,
                  duration_s=reply.duration_s, subtasks=subtasks or None,
                  status=outcome_status)
        return reply

    def _command(self, text: str) -> ChatReply:
        name, _, arg = text.partition(" ")
        if name == "/help":
            return ChatReply("system", "system", HELP)
        if name == "/agents":
            lines = []
            for aid, agent in self.agents.items():
                desc = getattr(getattr(getattr(agent, "runtime", None), "config", None), "description", "")
                lines.append(f"@{aid}  {desc}".rstrip())
            return ChatReply("system", "system", "\n".join(lines) or "没有可用 agent")
        if name == "/history":
            try:
                n = max(1, int(arg)) if arg.strip() else 10
            except ValueError:
                return ChatReply("system", "system", "用法：/history [n]")
            rows = [f"{e['ts']} [{e['channel']}] {e['sender']}: {_clip(e['content'], 200)}"
                    for e in self.history[-n:]]
            return ChatReply("system", "system", "\n".join(rows) or "暂无记录")
        return ChatReply("system", "system", f"未知命令 {name}，输入 /help 查看用法")


def chat_loop(router: ChatRouter, input_fn: Callable[[str], str] = input,
              output_fn: Callable[[str], None] = print) -> None:
    """命令行交互循环；/quit、/exit 或 EOF / Ctrl-C 退出。"""
    output_fn(f"已进入聊天（run_id={router.run_id}）。{HELP}")
    while True:
        try:
            line = input_fn("你> ")
        except (EOFError, KeyboardInterrupt):
            output_fn("")
            break
        if line.strip() in {"/quit", "/exit"}:
            break
        for reply in router.handle(line):
            output_fn(reply.render())
    output_fn(f"聊天记录：{router.log_path}")
