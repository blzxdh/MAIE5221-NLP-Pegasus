"""Loopback-only operator interface for the existing Pegasus chat session."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

from .results import redact

_STATIC = Path(__file__).with_name("ui")
_MAX_MESSAGE = 20_000
_MAX_PREVIEW = 65_536
_ARTIFACT_SUFFIXES = {".md", ".txt", ".html", ".json", ".csv", ".py"}
_ROLE_NAMES = {"planner": "Planner", "coder": "Coder", "filer": "Filer", "searcher": "Searcher"}
_MARKDOWN = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table").disable("image")
_TASK_STATES = {"assigned": "ASSIGNED", "started": "RUNNING", "updated": "OPEN",
                "completed": "DONE", "failed": "FAILED"}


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
                 search_provider=None):
        self.roles = roles
        self.planner = planner
        self.root = root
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

    def submit(self, message, target):
        if not isinstance(message, str) or not 0 < len(message.strip()) <= _MAX_MESSAGE:
            raise ValueError(f"请输入 1 至 {_MAX_MESSAGE} 个字符。")
        if target is not None and (not isinstance(target, str) or target not in self.roles):
            raise ValueError("请选择一个可用的收件人。")
        with self._lock:
            if self._closing or self._phase == "running":
                raise RuntimeError("当前任务仍在执行。")
            if self._phase == "needs_input" and target is not None:
                raise ValueError("请在群聊中回答当前任务的问题。")
            if self._round == 0 or self._phase != "needs_input":
                self._round += 1
            self._phase = "running"
            self._target = target
            self._started = time.monotonic()
            self._tasks.clear()
            self._worker_results.clear()
            self._append_message(sender="human", content=message.strip(),
                                 channel=f"private:{target}" if target else "group")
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
        current_round = self._round
        if receipts is None:
            new_files = {
                key: (entry[0], entry[1], reply.get("task_id"), current_round)
                for key, entry in self._find_files().items() if before.get(key) != entry
            }
        else:
            new_files = {}
            for receipt in receipts:
                agent, path = receipt['agent'], Path(receipt['path'])
                if agent in self.roles and path.suffix.lower() in _ARTIFACT_SUFFIXES:
                    key = uuid.uuid5(uuid.NAMESPACE_URL, f"{agent}/{path}").hex
                    new_files[key] = (agent, path, receipt['task_id'], current_round)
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
            # Preserve files from earlier turns in the same session; update in place when overwritten.
            for key, entry in new_files.items():
                self._files.pop(key, None)
                self._files[key] = entry
            self._duration = time.monotonic() - self._started
            self._phase = phase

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

    def status(self):
        with self._lock:
            duration = time.monotonic() - self._started if self._phase == "running" else self._duration
            return {
                "demo": self.demo, "provider": self.provider, "roles": self.roles, "planner": self.planner,
                "search_provider": self.search_provider,
                "phase": self._phase, "target": self._target,
                "elapsed": round(duration, 1), "messages": self._messages[-50:],
                "tasks": [dict(row) for row in self._tasks.values()],
                "approvals": [dict(request) for request, event in self._approvals.values() if not event.is_set()],
                "files": [{"id": key, "agent": entry[0], "name": str(entry[1]),
                           "task_id": entry[2] if isinstance(entry[2], str) else None,
                           "round": entry[3] if len(entry) > 3 else 1}
                          for key, entry in reversed(list(self._files.items()))],
            }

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

    def preview(self, key):
        with self._lock:
            entry = self._files.get(key)
        if entry is None:
            raise FileNotFoundError
        agent, relative = entry[:2]
        # Open all path components without following symlinks, even if a runner
        # replaces a previously listed file while the browser is showing it.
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
                data = handle.read(_MAX_PREVIEW + 1)
        content = redact(data[:_MAX_PREVIEW].decode("utf-8", errors="replace"))
        return {"name": str(relative), "agent": agent, "truncated": len(data) > _MAX_PREVIEW,
                "content": content, "html": _MARKDOWN.render(content) if relative.suffix.lower() == ".md" else None}

    def raw_file(self, key):
        with self._lock:
            entry = self._files.get(key)
        if entry is None:
            raise FileNotFoundError
        agent, relative = entry[:2]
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
                data = handle.read(5_000_000)
        return relative.name, data

    def close(self):
        with self._lock:
            self._closing = True
            for _, event in self._approvals.values():
                event.set()
        try:
            self._executor.submit(self._resources.close).result()
        finally:
            self._executor.shutdown()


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

    callback = ProgressCallback()
    with _managed_system(session.approve, settings=settings, data_root=session.root,
                         callbacks=[callback]) as (workers, workforce):
        callback.names = {child.node_id: child.description.split(":", 1)[0]
                          for child in workforce._children}
        yield ChatRouter(workers, workforce, log_dir=session.root / "chat")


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


def make_server(session, port):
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
            path = urlsplit(self.path).path
            if path == "/api/state":
                return self._respond(200, session.status())
            if path.startswith("/api/files/"):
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
                if self.path == "/api/messages":
                    session.submit(body.get("message"), body.get("target"))
                elif self.path == "/api/approval":
                    session.decide(body.get("id"), body.get("allow"))
                else:
                    return self._respond(404, {"error": "页面不存在。"})
            except (ValueError, UnicodeError) as error:
                return self._respond(400, {"error": str(error)})
            except RuntimeError as error:
                return self._respond(409, {"error": str(error)})
            return self._respond(202, {"ok": True})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def cmd_ui(args):
    from dotenv import load_dotenv

    from .config import data_dir, load_settings

    if args.env_file:
        load_dotenv(args.env_file, override=True)
    if args.provider:
        os.environ["MAS_LLM_PROVIDER"] = args.provider
    root = data_dir() / "ui" / f"{'demo' if args.demo else 'session'}-{uuid.uuid4().hex[:10]}"
    if args.demo:
        session = TaskSession(demo_router, {role: _ROLE_NAMES[role] for role in ("coder", "filer")}, root, demo=True)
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
        if search_provider == "deepseek" and not os.getenv("DEEPSEEK_API_KEY", "").strip():
            raise SystemExit("DeepSeek 检索需要在本地环境文件里配置 DEEPSEEK_API_KEY。")
        if settings.sandbox.get("research_uses_supplied_materials"):
            print("网页检索已关闭。研究角色只处理给定资料。复测明确要求联网的旧题时，加 --allow-search 后重启。",
                  file=sys.stderr, flush=True)

        def router_context(current_session):
            return live_router(current_session, settings)

        session = TaskSession(router_context, roles, root, planner=planner,
                              provider=os.getenv("MAS_LLM_PROVIDER", "deepseek").lower(),
                              search_provider=search_provider)
    try:
        with make_server(session, args.port) as server:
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
        session.close()
