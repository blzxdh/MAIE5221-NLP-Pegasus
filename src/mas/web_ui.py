"""Loopback-only operator interface for the existing Pegasus chat session."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock
from urllib.parse import parse_qs, urlsplit

from markdown_it import MarkdownIt

from .memory.store import JsonDocStore
from .results import redact

_STATIC = Path(__file__).with_name("ui")
_MAX_MESSAGE = 20_000
_MAX_PREVIEW = 65_536
_ARTIFACT_SUFFIXES = {".md", ".txt", ".html", ".json", ".csv", ".py"}
_ROLE_NAMES = {"planner": "Planner", "coder": "Coder", "filer": "Filer", "searcher": "Searcher"}
_MARKDOWN = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table").disable("image")
_TASK_STATES = {"assigned": "ASSIGNED", "started": "RUNNING", "updated": "OPEN",
                "completed": "DONE", "failed": "FAILED"}


@dataclass
class SessionFile:
    agent: str
    path: Path
    task_id: str | None
    round: int | None
    saved_path: str | None = None
    save_failed: bool = False


def _worker_receipt(raw):
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not (isinstance(payload, dict) and isinstance(payload.get("agent_id"), str)
            and type(payload.get("success")) is bool and isinstance(payload.get("artifacts"), list)):
        return None

    tests = payload.get("tests")
    test_fields = ("ok", "passed", "failed", "errors", "skipped", "report", "summary", "details")
    stats = {key: tests[key] for key in test_fields if key in tests} if isinstance(tests, dict) else None
    return {
        "success": payload["success"],
        "agent_id": payload["agent_id"],
        "duration_s": payload.get("duration_s"),
        "error": payload.get("error"),
        "tests": stats,
        "artifacts": [{"path": item["path"]} for item in payload["artifacts"]
                      if isinstance(item, dict) and isinstance(item.get("path"), str)],
        "handoff_files": payload.get("handoff_files") or [],
    }


class TaskSession:
    def __init__(self, router_context, roles, root: Path, *, demo=False, provider=None, planner="Planner",
                 search_provider=None, export_dir: Path | None = None, persistent=False, read_only=False):
        self.roles = roles
        self.planner = planner
        self.root = root
        self.export_dir = (export_dir if export_dir is not None else root / "exports").absolute()
        self.demo = demo
        self.provider = provider
        self.search_provider = search_provider
        self._router_context = router_context
        self._router = None
        self._resources = ExitStack()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pegasus")
        self._lock = Lock()
        self._messages = []
        self._tasks = {}
        self._worker_results = {}
        self._approvals = {}
        self._files = {}
        self._round = 0
        self._phase = "ready"
        self._target = None
        self._started = None
        self._duration = 0
        self._closing = False
        self.read_only = read_only
        self._store = JsonDocStore(root / "state.json", {}) if persistent else None
        self._lease = None
        self._router_state = {}
        if self._store is not None:
            self._restore(self._store.load())

    def _snapshot(self):
        return {
            "messages": [{key: value for key, value in row.items() if key != "html"} for row in self._messages],
            "tasks": list(self._tasks.values()),
            "files": {key: dict(asdict(file), path=file.path.as_posix()) for key, file in self._files.items()},
            "round": self._round, "phase": self._phase, "target": self._target, "elapsed": self._duration,
            "router": self._router_state,
        }

    def _restore(self, snapshot):
        if not snapshot:
            return
        self._messages.clear()
        for row in snapshot["messages"]:
            self._append_message(**row)
        self._tasks = {row["id"]: row for row in snapshot["tasks"]}
        self._files = {key: SessionFile(**dict(row, path=Path(row["path"]))) for key, row in snapshot["files"].items()}
        self._round = snapshot["round"]
        self._phase = snapshot["phase"]
        self._target = snapshot["target"]
        self._duration = snapshot["elapsed"]
        self._router_state = snapshot.get("router", {})
        if self._phase == "running":
            self._phase = "interrupted"
            self._router_state = dict(self._router_state, pending_task=None, pending_deliveries={})

    def _claim(self):
        if self._store is None or self._lease is not None:
            return
        # A second local task console may read this conversation, but must not
        # run agents against a workspace already owned by another process.
        from fcntl import LOCK_EX, LOCK_NB, flock

        lease = (self.root / ".conversation.lock").open("a+b")
        try:
            flock(lease, LOCK_EX | LOCK_NB)
            self._restore(self._store.load())
        except BlockingIOError:
            lease.close()
            raise RuntimeError("此会话由另一个任务台使用。请到原窗口继续。") from None
        except BaseException:
            lease.close()
            raise
        self._lease = lease

    def submit(self, message, target):
        if not isinstance(message, str) or not 0 < len(message.strip()) <= _MAX_MESSAGE:
            raise ValueError(f"请输入 1 至 {_MAX_MESSAGE} 个字符。")
        if target is not None and (not isinstance(target, str) or target not in self.roles):
            raise ValueError("请选择一个可用的收件人。")
        with self._lock:
            if self._closing or self._phase == "running":
                raise RuntimeError("当前任务仍在执行。")
            if self.read_only:
                raise RuntimeError("旧版会话仅供查看，请新建会话继续。")
            self._claim()
            if self._phase == "needs_input" and target is not None:
                raise ValueError("请在群聊中回答当前任务的问题。")
            previous = self._snapshot() if self._store is not None else None
            if self._round == 0 or self._phase != "needs_input":
                self._round += 1
            self._phase = "running"
            self._target = target
            self._started = time.monotonic()
            self._duration = 0
            self._tasks.clear()
            self._worker_results.clear()
            self._append_message(sender="human", content=message.strip(),
                                 channel=f"private:{target}" if target else "group")
            if self._store is not None:
                try:
                    self._store.save(self._snapshot())
                except OSError:
                    self._restore(previous)
                    raise RuntimeError("保存会话失败，请检查数据目录。") from None
            self._executor.submit(self._run, message.strip(), target)

    def _append_message(self, *, sender, content, channel="group", **details):
        message = redact({"sender": sender, "channel": channel, "content": content, **details})
        message["html"] = _MARKDOWN.render(message["content"])
        self._messages.append(message)

    def _run(self, message, target):
        before = self._find_files()
        try:
            if self._router is None:
                self._router = self._resources.enter_context(self._router_context(self))
            reply = asdict(self._router.send(message, target))
            phase = ("needs_input" if self._router.pending_task else
                     "partial" if reply.get("status") == "partial" else
                     {True: "done", False: "failed", None: "unverified"}[reply["success"]])
        except Exception as error:
            reply = {"sender": "system", "channel": "system", "content": f"{type(error).__name__}: {error}"}
            phase = "failed"
        receipts = reply.pop("artifacts", None)
        new_files = self._collect_files(before, receipts, reply.get("task_id"), phase)
        with self._lock:
            subtasks = reply.get("subtasks") or []
            for sub in subtasks:
                row = self._tasks.setdefault(sub["id"], {})
                row.update(sub)
                if row.get("description"):
                    sub["description"] = row["description"]
            if phase == "done" and subtasks:
                forwarded = "\n\n".join(
                    f"【{sub['id']}】\n{self._worker_results.get(sub['id'], '')}" for sub in subtasks
                )
                if re.sub(r"\n{2,}(?=【)", "\n\n", reply["content"].strip()) == forwarded:
                    reply["content"] = f"本轮完成，共 {len(subtasks)} 项子任务。各角色的结果已发到群聊。"
            self._append_message(**reply)
            # Show the latest workspace version while keeping earlier copies on disk.
            for key, entry in new_files.items():
                self._files.pop(key, None)
                self._files[key] = entry
            self._duration = time.monotonic() - self._started
            self._phase = phase
            if self._store is not None:
                if hasattr(self._router, "remember_state"):
                    self._router_state = redact(self._router.remember_state())
                try:
                    self._store.save(self._snapshot())
                except OSError:
                    self._append_message(sender="system", content="当前对话保存失败，请检查数据目录。",
                                         channel="system")

    def progress(self, event, names):
        kind = event.event_type.removeprefix("task_")
        task_id = getattr(event, "task_id", None)
        with self._lock:
            if kind == "created":
                if event.parent_task_id:
                    row = self._tasks.setdefault(task_id, {"id": task_id, "state": "OPEN"})
                    row["description"] = redact(event.description)
                return
            if kind == "decomposed":
                for sub_id in event.subtask_ids:
                    self._tasks.setdefault(sub_id, {"id": sub_id, "state": "OPEN"})
                if event.subtask_ids:
                    self._append_message(sender="planner", kind="progress",
                                         content=f"已拆分出 {len(event.subtask_ids)} 项子任务。")
                return
            row = self._tasks.get(task_id)
            if row is None:
                return
            previous = (row["state"], row.get("worker"))
            worker_id = getattr(event, "worker_id", None)
            worker = names.get(worker_id, worker_id) if worker_id else row.get("worker")
            if worker:
                row["worker"] = worker
            row["state"] = _TASK_STATES[kind]
            if previous == (row["state"], worker):
                return
            self._announce_step(kind, task_id, worker, event)

    def _announce_step(self, kind, task_id, worker, event):
        if worker not in self.roles:
            return
        task_ref = f"`{task_id}`"
        if kind == "assigned":
            content = f"已将子任务 {task_ref} 交给 **{self.roles[worker]}**。"
            self._append_message(sender="planner", content=content, kind="progress")
        elif kind == "started":
            self._append_message(sender=worker, content=f"开始处理子任务 {task_ref}。", kind="progress")
        elif kind == "completed":
            from .orchestration.chat import format_result_text

            raw = getattr(event, "result_summary", None)
            result = format_result_text(raw).strip()
            self._worker_results[task_id] = result
            receipt = _worker_receipt(raw)
            if receipt:
                summary = "" if result == raw.strip() else result
                self._append_message(sender=worker, content=summary, kind="result",
                                     task_id=task_id, receipt=receipt)
            else:
                content = f"**子任务 {task_ref} 完成**" + (f"\n\n{result}" if result else "")
                self._append_message(sender=worker, content=content, kind="result")
        elif kind == "failed":
            self._append_message(sender=worker, content=f"子任务 {task_ref} 本次执行未通过。", kind="progress")

    def approve(self, action):
        answer = Event()
        request_id = uuid.uuid4().hex
        request = {"id": request_id, "agent": action.agent_id,
                   "kind": action.kind, "detail": redact(action.detail)}
        with self._lock:
            if self._closing:
                return False
            self._approvals[request_id] = (request, answer)
        answered = answer.wait(120)
        with self._lock:
            self._approvals.pop(request_id, None)
            return answered and request.get("allow") is True

    def decide(self, request_id, allow):
        with self._lock:
            if type(allow) is not bool or not isinstance(request_id, str):
                raise ValueError("请选择允许或拒绝。")
            pending = self._approvals.get(request_id)
            if not pending or pending[1].is_set():
                raise RuntimeError("该审批请求已结束。")
            request, answer = pending
            request["allow"] = allow
            answer.set()

    def status(self, since=0):
        with self._lock:
            duration = time.monotonic() - self._started if self._phase == "running" else self._duration
            return {
                "demo": self.demo, "provider": self.provider, "roles": self.roles, "planner": self.planner,
                "search_provider": self.search_provider,
                "phase": self._phase, "target": self._target,
                "elapsed": round(duration, 1), "messages": self._messages[since if since <= len(self._messages) else 0:],
                "message_count": len(self._messages), "read_only": self.read_only,
                "tasks": [dict(row) for row in self._tasks.values()],
                "approvals": [dict(request) for request, event in self._approvals.values() if not event.is_set()],
                "files": [{"id": key, "agent": file.agent, "name": file.path.as_posix(),
                           "task_id": file.task_id, "round": file.round,
                           "saved_path": file.saved_path, "save_failed": file.save_failed}
                          for key, file in reversed(list(self._files.items()))],
            }

    def _collect_files(self, before, receipts, task_id, phase):
        records = receipts
        if records is None:
            records = [
                {"agent": agent, "path": path, "task_id": task_id}
                for key, (agent, path, stamp) in self._find_files().items()
                if before.get(key) != (agent, path, stamp)
            ]
        files = {}
        for record in records:
            agent, path = record["agent"], Path(record["path"])
            if agent not in self.roles or path.suffix.lower() not in _ARTIFACT_SUFFIXES:
                continue
            file = SessionFile(agent, path, record["task_id"], self._round)
            if receipts is not None or phase == "done":
                try:
                    file.saved_path = str(self._save_file(file, record if receipts is not None else None))
                except OSError:
                    file.save_failed = True
            key = uuid.uuid5(uuid.NAMESPACE_URL, f"{agent}/{path}").hex
            files[key] = file
        return files

    def _find_files(self):
        files = {}
        for agent in self.roles:
            base = self.root / "workspaces" / agent
            for directory, subdirs, names in os.walk(base, followlinks=False):
                subdirs[:] = sorted(name for name in subdirs if not name.startswith((".", "__")))
                for name in sorted(names):
                    path = Path(directory, name).relative_to(base)
                    if (name.startswith(".") or path.suffix.lower() not in _ARTIFACT_SUFFIXES
                            or path.as_posix() == "memory/agent2_history.json"):
                        continue
                    candidate = base / path
                    if candidate.is_symlink() or not candidate.is_file():
                        continue
                    key = uuid.uuid5(uuid.NAMESPACE_URL, f"{agent}/{path}").hex
                    try:
                        info = candidate.stat()
                    except OSError:
                        continue
                    files[key] = (agent, path, (info.st_mtime_ns, info.st_size))
                    if len(files) == 100:
                        return files
        return files

    def _get_file(self, key):
        with self._lock:
            file = self._files.get(key)
        if file is None:
            raise FileNotFoundError
        return file

    @contextmanager
    def _open_workspace_file(self, file):
        # Refuse links even when a runner changes a file after it is listed or verified.
        agent, relative = file.agent, file.path
        if agent in {"", ".", ".."} or Path(agent).name != agent or relative.is_absolute() or ".." in relative.parts:
            raise FileNotFoundError
        with ExitStack() as files:
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            files.callback(os.close, directory)
            for name in ("workspaces", agent, *relative.parts[:-1]):
                directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                files.callback(os.close, directory)
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise FileNotFoundError
                yield handle

    def _save_file(self, file, receipt):
        target = self.export_dir / f"round-{file.round:02}" / file.agent / file.path
        digest = sha256() if receipt is not None else None
        with self._open_workspace_file(file) as source:
            if not target.parent.resolve().is_relative_to(self.export_dir):
                raise PermissionError("Export path leaves the session directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = tempfile.NamedTemporaryFile(dir=target.parent, prefix=".pegasus-", delete=False)
            try:
                with temporary:
                    while chunk := source.read(1024 * 1024):
                        temporary.write(chunk)
                        if digest is not None:
                            digest.update(chunk)
                    if digest is not None and (digest.hexdigest() != receipt["sha256"]
                                               or temporary.tell() != receipt["size"]):
                        raise OSError("File changed after verification")
                os.replace(temporary.name, target)
            finally:
                Path(temporary.name).unlink(missing_ok=True)
        return target

    def preview(self, key):
        file = self._get_file(key)
        with self._open_workspace_file(file) as handle:
            data = handle.read(_MAX_PREVIEW + 1)
        content = redact(data[:_MAX_PREVIEW].decode("utf-8", errors="replace"))
        return {"name": file.path.as_posix(), "agent": file.agent, "truncated": len(data) > _MAX_PREVIEW,
                "saved_path": file.saved_path, "save_failed": file.save_failed,
                "content": content, "html": _MARKDOWN.render(content) if file.path.suffix.lower() == ".md" else None}

    def raw_file(self, key):
        file = self._get_file(key)
        with self._open_workspace_file(file) as handle:
            return file.path.name, handle.read(5_000_000)

    def close(self):
        with self._lock:
            self._closing = True
            for _, event in self._approvals.values():
                event.set()
        try:
            self._executor.submit(self._resources.close).result()
        finally:
            self._executor.shutdown()
            if self._lease is not None:
                self._lease.close()


@contextmanager
def live_router(session, settings):
    from camel.societies.workforce.workforce_callback import WorkforceCallback

    from .main import _managed_system
    from .orchestration.chat import ChatRouter

    class ProgressCallback(WorkforceCallback):
        names = {}

        def report(self, event):
            session.progress(event, self.names)

        log_task_created = log_task_decomposed = log_task_assigned = report
        log_task_started = log_task_updated = log_task_completed = log_task_failed = report

        def ignore(self, event):
            pass

        log_message = log_worker_created = log_worker_deleted = log_all_tasks_completed = ignore

    if session.search_provider == "deepseek" and not os.getenv("DEEPSEEK_API_KEY", "").strip():
        raise ValueError("DeepSeek 检索需要配置 DEEPSEEK_API_KEY。")
    callback = ProgressCallback()
    with _managed_system(session.approve, settings=settings, data_root=session.root,
                         callbacks=[callback], provider=session.provider) as (workers, workforce):
        callback.names = {child.node_id: child.description.split(":", 1)[0]
                          for child in workforce._children}
        router = ChatRouter(workers, workforce, log_dir=session.root / "chat", run_id=session.root.name)
        router.restore_state(session._router_state)
        yield router


@contextmanager
def demo_router(session):
    from types import SimpleNamespace

    from .orchestration.chat import ChatReply

    class DemoRouter:
        pending_task = None

        def send(self, body, target=None):
            task_id = f"demo-{uuid.uuid4().hex[:6]}"
            worker = target or "filer"
            sub_id = f"{task_id}.1"
            if not target:
                time.sleep(0.7)
                session.progress(SimpleNamespace(event_type="task_decomposed", subtask_ids=[sub_id]), {})
                session.progress(SimpleNamespace(event_type="task_created", task_id=sub_id,
                                 parent_task_id=task_id, description="整理课堂任务并写成简报"), {})
                for stage in ("assigned", "started"):
                    time.sleep(0.75)
                    session.progress(SimpleNamespace(event_type=f"task_{stage}", task_id=sub_id,
                                     worker_id=worker), {})
            root = session.root / "workspaces" / worker
            root.mkdir(parents=True, exist_ok=True)
            (root / "demo-brief.md").write_text("# 课堂任务简报（离线示例）\n\n"
                                               "1. 读取课程任务\n2. 整理交付要求\n3. 查看生成文件\n",
                                               encoding="utf-8")
            if not target:
                time.sleep(0.75)
                session.progress(SimpleNamespace(event_type="task_completed", task_id=sub_id, worker_id=worker,
                                 result_summary="已保存 **课堂任务简报**，可预览 `demo-brief.md`。"), {})
            return ChatReply(target or "planner", f"private:{target}" if target else "group",
                             "离线示例已完成。可以在右侧打开 demo-brief.md。",
                             True, task_id, subtasks=[] if target else
                             [{"id": sub_id, "worker": worker, "state": "DONE"}])

    yield DemoRouter()


def make_server(conversations, port):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_):
            pass

        def _respond(self, status, body, content_type="application/json"):
            if content_type == "application/json":
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _local(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self._local():
                return self._respond(403, {"error": "请使用启动时显示的本地地址。"})
            url = urlsplit(self.path)
            path = url.path
            params = parse_qs(url.query)
            conversation = params.get("conversation", [None])[0]
            if path == "/api/state":
                try:
                    since = max(0, int(params.get("since", ["0"])[0]))
                    return self._respond(200, conversations.status(conversation, since))
                except ValueError as error:
                    return self._respond(400, {"error": str(error)})
                except OSError:
                    return self._respond(500, {"error": "读取会话失败，请检查数据目录。"})
            if path.startswith("/api/files/"):
                try:
                    _, session = conversations.session(conversation)
                except ValueError as error:
                    return self._respond(404, {"error": str(error)})
                key = path.removeprefix("/api/files/")
                if key.endswith("/download"):
                    try:
                        filename, raw = session.raw_file(key.removesuffix("/download"))
                    except OSError:
                        return self._respond(404, {"error": "文件已移动或无法下载。"})
                    from urllib.parse import quote
                    safe_name = re.sub(r'["\\\r\n]', "_", filename)
                    ascii_name = safe_name.encode("ascii", "ignore").decode() or "file"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Content-Disposition",
                                     f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                try:
                    return self._respond(200, session.preview(key))
                except OSError:
                    return self._respond(404, {"error": "文件已移动或无法预览。"})
            assets = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
                      "/app.js": ("app.js", "text/javascript")}
            if path in assets:
                filename, content_type = assets[path]
                return self._respond(200, (_STATIC / filename).read_bytes(), content_type)
            return self._respond(404, {"error": "页面不存在。"})

        def do_POST(self):
            if (not self._local() or
                    self.headers.get("Origin") != f"http://{self.headers.get('Host')}"):
                return self._respond(403, {"error": "请求必须来自本地任务台。"})
            if self.headers.get_content_type() != "application/json":
                return self._respond(415, {"error": "请求格式错误。"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 150_000:
                    raise ValueError("消息过长或为空。")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("请求格式错误。")
                if self.path == "/api/conversations":
                    return self._respond(201, {"id": conversations.create()})
                if self.path == "/api/conversations/select":
                    conversations.select(body.get("id"))
                elif self.path == "/api/conversations/rename":
                    conversations.rename(body.get("id"), body.get("title"))
                elif self.path in {"/api/messages", "/api/approval"}:
                    key, session = conversations.session(body.get("conversation_id"))
                    if self.path == "/api/messages":
                        session.submit(body.get("message"), body.get("target"))
                        conversations.note_message(key, body["message"])
                    else:
                        session.decide(body.get("id"), body.get("allow"))
                else:
                    return self._respond(404, {"error": "页面不存在。"})
            except (ValueError, UnicodeError) as error:
                return self._respond(400, {"error": str(error)})
            except RuntimeError as error:
                return self._respond(409, {"error": str(error)})
            except OSError:
                return self._respond(500, {"error": "读取或保存会话失败，请检查数据目录。"})
            return self._respond(202, {"ok": True})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def cmd_ui(args):
    from dotenv import load_dotenv

    from .config import data_dir, load_settings
    from .ui_history import ConversationManager

    if args.env_file:
        load_dotenv(args.env_file, override=True)
    profile = {"demo": args.demo, "provider": None, "planner": "Planner", "search_provider": None}
    if args.demo:
        profile["roles"] = {role: _ROLE_NAMES[role] for role in ("coder", "filer")}
    else:
        if args.scenario:
            from .scenarios import load_scenario

            try:
                settings = load_scenario(args.scenario, allow_search=args.allow_search,
                                         search_provider=args.search_provider)
            except (OSError, ValueError) as error:
                raise SystemExit(f"场景加载失败：{error}") from error
        elif args.team:
            settings = load_settings(args.team)
        else:
            settings = load_settings()
            settings.agents.pop("searcher", None)
            settings.agents["planner"].prompt = (
                "Coordinate offline classroom tasks with the coder and filer. "
                "Use the material and requirements provided by the user. "
                "Ask when missing information would materially change the deliverable."
            )
            for config in settings.agents.values():
                config.network = False
        roles = {aid: (cfg.role if args.scenario else _ROLE_NAMES.get(aid, cfg.role))
                 for aid, cfg in settings.agents.items() if cfg.kind != "planner"}
        planner = next((cfg.role for cfg in settings.agents.values() if cfg.kind == "planner"), "Planner")
        has_search = any(cfg.kind == "searcher" and cfg.network for cfg in settings.agents.values())
        search_provider = settings.sandbox.get("retrieval_provider", "ddgs") if has_search else None
        if settings.sandbox.get("research_uses_supplied_materials"):
            print("网页检索已关闭。研究角色只处理给定资料。复测明确要求联网的旧题时，加 --allow-search 后重启。",
                  file=sys.stderr, flush=True)

        profile.update(roles=roles, planner=planner, settings=redact(asdict(settings)),
                       provider=(args.provider or os.getenv("MAS_LLM_PROVIDER", "deepseek")).lower(),
                       search_provider=search_provider)
    conversations = ConversationManager(data_dir(), profile)
    try:
        with make_server(conversations, args.port) as server:
            url = f"http://127.0.0.1:{server.server_port}"
            print(f"Pegasus 任务台 {url}", flush=True)
            if not args.no_browser:
                try:
                    if sys.platform == "darwin":
                        subprocess.run(["/usr/bin/open", url], check=False)
                    else:
                        webbrowser.open_new_tab(url)
                except (OSError, webbrowser.Error):
                    pass  # The URL above remains available for manual opening.
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        conversations.close()
