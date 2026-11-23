"""Agent 3：CAMEL worker + mini-swe-agent 风格有界反馈循环与结构化交接。"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import PurePath
import threading
import time
import uuid

from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse
from camel.societies.workforce.utils import TaskResult
from camel.toolkits import FunctionTool
from openai import APIConnectionError, APITimeoutError

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..core.task_context import worker_task
from ..memory.store import JsonlStore
from ..results import ToolResult
from ..tools.code_tools import CodeTools
from ..tools.coder_support import CoderSession, code_path, fingerprint, redact, snapshot
from ..tools.git_tools import GitTools
from .coder_models import CoderTask, CoderTaskResult, coder_summary

SYSTEM = """你是 Agent3 Coder，负责在自己的工作区编写、运行、测试 Python 和管理 Git。
先 read_code/list_code 理解现有代码，再最小修改；需要代码时同时编写测试。
流程：写代码 → run_tests → 阅读真实错误 → 修复 → 再验证。不要删除/削弱既有测试来凑通过。
测试通过后如需提交，核对 git_diff 再 git_commit；git_init 会写 .gitignore，最好在最终测试前初始化。
普通 shell 中 pytest 的文本不能代替 run_tests 的验收。写入或运行命令后旧测试证据可能失效。
仅在任务明确要求时 commit/push，push 必须审批，不强推，不请求把 Token 作为工具参数。
做冒烟测试或临时文件验证时，优先用 mktemp -d 或 Python tempfile 创建独立临时目录，避免在 shell 中使用 rm -rf / rm -r / rm -f 触发危险命令审批。
验证/QA 任务优先复跑已有测试，仅补充精简、聚焦的关键用例（避免编写冗余探针脚本或超长测试文件消耗预算）。
工具失败要如实修复；受预算约束，无法完成则报告失败，不根据自己的文字宣告成功。
缺少检索资料、文件或权限时使用 request_handoff 向 planner/searcher/filer/human 说明所需输入；
交接请求只作为结果交给调度器，不直接执行其他 agent 的职责。
输出简短结论，客观状态由框架根据工具证据填写。"""

DELIVERY_SYSTEM = """你是交付文档与网页编写专家，负责基于上游证据与分析，直接撰写并保存用户要求的 .md / .txt / .html 文件。
流程：先用 list_code / read_code 查看上游交接文件 → 写入完整、规范的最终文件 → 用 read_code 回读核对。
严格遵守：
1. 只产出用户要求的目标文档或单个自包含 HTML 演示文件，禁止编写 Python 补丁脚本、单元测试、Git 命令，也禁止把成品拆成 _part1.html / _part2.html 碎片文件。
2. 制作 HTML 幻灯片时，控制在 8–12 页精炼幻灯片（总计约 10–18KB），在同一个 .html 文件内包含完整 CSS、<section> 幻灯片、上一页/下一页 <button> 以及支持 ArrowLeft/ArrowRight 翻页的 <script>；若文件较长，先用 write_code 写前半部分，再用 append_code 追加到同一个文件直到 </html>。
3. 最终交付物和汇报语言必须严格与用户的原始请求语言保持一致。
4. 缺少关键资料或需要用户补充决定时，使用 request_handoff 说明所需输入；写完核对后简短汇报文件路径。"""

log = logging.getLogger(__name__)
_LOCKS: dict[str, threading.RLock] = {}
_LOCK_GUARD = threading.Lock()


class _CoderStopped(Exception):
    """在 CAMEL 下一次模型调用前结束当前回合。"""


def _has_deliverable(runtime, before, suffixes):
    for path, metadata in snapshot(runtime).items():
        suffix = PurePath(path).suffix.lower()
        name = PurePath(path).name.lower()
        if (suffix not in suffixes or metadata == before.get(path) or metadata["size"] > 1_000_000
                or name.startswith("_slides_part") or "_part" in name):
            continue
        full, _ = code_path(runtime, path)
        text = full.read_text(encoding="utf-8", errors="replace").strip()
        lower = text.lower()
        if suffix == ".html" and not ("<html" in lower and "</html>" in lower):
            continue
        if text:
            return True
    return False


def _has_feature_changes(runtime, before, test_path, passed_tests):
    tests = PurePath(test_path)
    passed_files = {PurePath(path) for path in passed_tests}
    source_changed = tests_changed = False
    for name, metadata in snapshot(runtime).items():
        path = PurePath(name)
        if metadata == before.get(name) or not metadata["size"]:
            continue
        is_test = path.is_relative_to(tests) if tests.suffix != ".py" else path == tests
        if is_test:
            tests_changed |= path in passed_files and path.suffix == ".py"
        elif path.suffix in {".py", ".html", ".css", ".js"} and not (
                path.name.startswith("test_") or path.name.endswith("_test.py")):
            source_changed = True
    return source_changed and tests_changed


def _workspace_lock(rt):
    with _LOCK_GUARD:
        return _LOCKS.setdefault(str(rt.workspace.root), threading.RLock())


class CoderAgent(MasAgent):
    handles_worker_result = True

    def __init__(self, runtime: AgentRuntime, system_message: str = SYSTEM, *, model=None,
                 max_actions: int = 40, max_test_runs: int = 4, max_iteration: int = 8,
                 delivery_only: bool = False, **kwargs):
        if max_iteration < 1:
            raise ValueError("max_iteration 必须大于 0")
        self.session = CoderSession(runtime, max_actions, max_test_runs)
        self.code_tools = CodeTools(runtime, self.session)
        self.git_tools = GitTools(runtime, self.session)
        self.delivery_only = delivery_only
        self._run_lock = _workspace_lock(runtime)
        self._task: CoderTask | None = None
        self._in_task = False
        self._summary = ""
        self._episode_start = 0
        self.last_result: CoderTaskResult | None = None
        if delivery_only:
            tools = [FunctionTool(self.code_tools.read_code),
                     FunctionTool(self.code_tools.list_code),
                     FunctionTool(self.code_tools.write_code),
                     FunctionTool(self.code_tools.append_code),
                     FunctionTool(self.request_handoff)]
        else:
            tools = (self.code_tools.get_tools() + self.git_tools.get_tools()
                     + [FunctionTool(self.request_handoff)])
        super().__init__(runtime, system_message, tools=tools, model=model,
                         max_iteration=max_iteration, **kwargs)
        self.session.stop_requested = lambda: bool(self.stop_event and self.stop_event.is_set())
        if self.model_backend.model_config_dict.get("stream", False):
            raise ValueError("Agent 3 当前要求非流式模型，以便在返回前完成客观验收")

    def request_handoff(self, target: str, reason: str, needed_input: str) -> dict:
        """生成交接请求，由人类或 Planner 后续接收，不直接调用其他 agent。

        Args:
            target: planner、searcher、filer 或 human。
            reason: 当前阻塞原因。
            needed_input: 下一步需要的资料、文件或决定。
        """
        def request():
            if target not in {"planner", "searcher", "filer", "human"} or not reason.strip():
                raise ValueError("需要有效目标和明确原因")
            self.session.handoff = redact({
                "source": "coder", "target": target, "task_id": self.current_task_id,
                "reason": reason[:2000], "needed_input": needed_input[:4000],
            })
            return {"ok": True, "handoff": self.session.handoff}
        return self.session.invoke("request_handoff", {"target": target, "reason": reason}, request)

    def _get_model_response(self, *args, **kwargs):
        # CAMEL 0.2.90 的 stop_event 在模型返回后才检查；在边界前额外检查。
        if self.session.cancelled or self.session.handoff:
            raise _CoderStopped('任务已取消或交接')
        response = super()._get_model_response(*args, **kwargs)
        if self.session.cancelled:
            raise _CoderStopped('模型请求返回时任务已取消')
        return response

    def _before(self, input_message):
        self._episode_start = len(self.session.actions)
        ep, msg = super()._before(input_message)
        if self._task is not None:
            ep.parent_id = self._task.parent_id
        return ep, msg

    def judge_success(self, response, exc):
        self._summary = redact(response.msgs[0].content[:6000] if response and response.msgs else "")
        if exc is not None:
            return False, self._summary, redact(f"{type(exc).__name__}: {exc}")
        if self._task and self._task.required_artifact_suffixes and not self._task.required_tools:
            # execute_task checks the actual output files at each round boundary.
            ready = not (self.session.cancelled or self.session.handoff or self.session.exhausted)
            return ready, self._summary, None if ready else "任务仍在等待输入或已用完执行预算"
        try:
            # 未提供结构化验收条件时按代码任务处理，不能仅凭 read/status 成功就完成。
            success, error = self.session.check(
                self._task.required_tools if self._task else ("run_tests",),
                test_path=self._task.test_path if self._task else None,
            )
        except Exception as error:
            return False, self._summary, redact(str(error))
        return success, self._summary, error

    def _after(self, ep, response=None, exc=None):
        results = []
        for action in self.session.actions[self._episode_start:]:
            normalized = ToolResult.from_value(action["result"])
            ep.log_action(action["tool"], action["args"], normalized.ok,
                          json.dumps(normalized.output, ensure_ascii=False),
                          exit_code=normalized.exit_code, timed_out=normalized.timed_out,
                          error=normalized.error)
            results.append({"tool": action["tool"], "args": redact(action["args"]), **normalized.to_dict()})
        if response is not None:
            response.info["tool_results"] = results
        success, result, error = self.judge_success(response, exc)
        reflect = self.auto_reflect
        try:
            if self.session.cancelled or self.session.handoff:
                self.auto_reflect = False
            self._complete_episode(ep, success, result, error, response)
        finally:
            self.auto_reflect = reflect

    def step(self, input_message, response_format=None, *, _cancel_event=None):
        with self._run_lock:
            if not self._in_task:
                self.session.reset()
                if _cancel_event is not None:
                    self.session.cancel_event = _cancel_event
                self.last_result = None
                identity = worker_task.get()
                self.current_task_id = identity.task_id if identity else f"coder-{uuid.uuid4().hex[:12]}"
                self.current_parent_id = identity.parent_id if identity else None
            try:
                effective_format = None if response_format is TaskResult else response_format
                response = super().step(input_message, effective_format)
            except _CoderStopped:
                response = ChatAgentResponse(msgs=[], terminated=True, info={})
            success, _, error = self.judge_success(response, None)
            # Workforce 同时读取内容 / parsed。两者都由客观证据填充，模型不能伪报 failed=False。
            payload = {
                "summary": self._summary, "task_id": self.current_task_id,
                "success": success, "error": error, "tests": self.session.tests,
                "handoff": self.session.handoff,
            }
            parsed = TaskResult(content=json.dumps(redact(payload), ensure_ascii=False), failed=not success)
            message = BaseMessage.make_assistant_message("Coder", parsed.model_dump_json())
            message.parsed = parsed
            info = dict(response.info or {}, coder_result=redact(payload))
            return ChatAgentResponse(msgs=[message], terminated=response.terminated, info=info)

    async def astep(self, input_message, response_format=None):
        # 同一工作区的完整任务串行；阻塞锁放在线程内，不阻塞多 agent 的事件循环。
        cancel = threading.Event()
        return await self._drain_on_cancel(asyncio.to_thread(
            self.step, input_message, response_format, _cancel_event=cancel), cancel)

    @staticmethod
    async def _drain_on_cancel(operation, cancel):
        worker = asyncio.create_task(operation)
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancel.set()
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            # 收尾异常已由 step/execute_task 记录；调用方仍应接收原取消信号。
            if not worker.cancelled():
                worker.exception()
            raise

    def clone(self, with_memory: bool = False):
        new = type(self)(
            self.runtime, self._system_message.content, model=self.model_backend.models,
            max_actions=self.session.max_actions, max_test_runs=self.session.max_test_runs,
            max_iteration=self.max_iteration, delivery_only=self.delivery_only,
            recall_k=self.recall_k, auto_reflect=self.auto_reflect,
            reflection_model=self.reflection_model, persist_chat=self.persist_chat,
            chat_key=self.chat_key,
            pause_event=self.pause_event, stop_event=self.stop_event,
            tool_execution_timeout=self.tool_execution_timeout,
        )
        if with_memory:
            new.reset()
            # 新 agent 已有 system record，仿 CAMEL 的复制路径避免重复 system record。
            new.memory.clear()
            for record in self.memory.retrieve():
                new.memory.write_record(record.memory_record)
            new._seen_chat_ids = set(self._seen_chat_ids)
        else:
            new.reset()
        return new

    def cancel_task(self) -> None:
        """合作式取消：当前操作收尾后拒绝新工具调用。"""
        self.session.cancel_event.set()

    def execute_task(self, task: CoderTask, *, max_rounds: int = 3,
                     _cancel_event: threading.Event | None = None) -> CoderTaskResult:
        """独立运行 / Planner 对接入口；每轮复用工具证据，失败反馈后有界修复。"""
        if max_rounds < 1:
            raise ValueError("max_rounds 必须大于 0")
        with self._run_lock:
            if self._in_task:
                raise RuntimeError("不能在一个 CoderAgent 上嵌套任务")
            self.reset()
            self.session.reset()
            self.session.reuse_tests = task.auto_verify
            if _cancel_event is not None:
                self.session.cancel_event = _cancel_event
            self._summary = ""
            self.last_result = None
            self._task, self._in_task = task, True
            self.current_task_id = task.task_id
            self.current_parent_id = task.parent_id
            started, rounds, success, error = time.monotonic(), 0, False, None
            fatal_error = False
            initial, before_delivery = {}, {}
            task_log = JsonlStore(self.runtime.memory.dir / "coder_tasks.jsonl")
            try:
                initial = snapshot(self.runtime)
                for path, content in task.inputs.items():
                    outcome = self.code_tools.write_code(path, content)
                    if not outcome["ok"]:
                        raise ValueError(outcome.get("error", "输入文件导入失败"))
                    # Imported files are inputs and do not consume the worker's action budget.
                    self.session.actions.clear()
                prompt = json.dumps({
                    "task_id": task.task_id, "description": task.description,
                    "required_tools": task.required_tools, "test_path": task.test_path,
                    "context_data": task.context,
                    "input_files": list(task.inputs),
                    "required_artifact_suffixes": task.required_artifact_suffixes,
                    "require_new_code_and_tests": task.require_code_changes,
                    "execution_notes": "Build the smallest working deliverable. Use the supplied files. "
                    "Keep each write small. Save the final requested artifact on disk; generator sources alone do not count. "
                    "Write all output before final tests under the requested test path. "
                    "Do not commit or reorganize working files unless explicitly requested by the user. "
                    "If a report or usage guide is required, write it before running final tests. "
                    "After the tools finish, report results and written paths; do not end with a statement of planned work.",
                }, ensure_ascii=False)
                verify_deliverable = task.required_artifact_suffixes or task.require_code_changes
                before_delivery = snapshot(self.runtime) if verify_deliverable else {}
                if verify_deliverable:
                    # A retry uses the same task baseline, including a scheduler quality retry.
                    attempts = task_log.read_all()
                    same_task = next((row for row in reversed(attempts)
                                      if row.get("task_id") == task.task_id and "delivery_baseline" in row), None)
                    if same_task is not None:
                        before_delivery = same_task["delivery_baseline"]
                for rounds in range(1, max_rounds + 1):
                    if self.session.cancelled:
                        error = "任务已取消"
                        break
                    try:
                        response = self.step(prompt)
                    except (APIConnectionError, APITimeoutError, json.JSONDecodeError) as exc:
                        error = type(exc).__name__
                        if self.session.cancelled or rounds == max_rounds:
                            break
                        # A malformed tool argument was never executed. Inspect files already
                        # written, then retry with smaller, complete tool calls.
                        self.reset()
                        prompt = json.dumps({
                            "description": task.description, "context_data": task.context,
                            "required_tools": task.required_tools, "test_path": task.test_path,
                            "required_artifact_suffixes": task.required_artifact_suffixes,
                            "require_new_code_and_tests": task.require_code_changes,
                            "instruction": "恢复暂时失败的任务。检查已写的文件，继续完成剩余工作。"
                                           "不要重写已完成文件。把很长的文件分成更小的工具调用。",
                        }, ensure_ascii=False)
                        continue
                    payload = response.info["coder_result"]
                    success, error = payload["success"], payload["error"]
                    if (task.auto_verify and not success and "run_tests" in task.required_tools
                            and not self.session.handoff and not self.session.exhausted and not self.session.cancelled
                            and self.runtime.workspace.exists(task.test_path)
                            and (self.session.last_test_fingerprint != fingerprint(snapshot(self.runtime))
                                 or bool(self.session.tests and self.session.tests.get("test_path") != task.test_path))):
                        evidence = self.code_tools.run_tests(task.test_path)
                        success, error = self.session.check(task.required_tools, test_path=task.test_path)
                        ep = self.runtime.memory.start_episode("Verify the current deliverable", task.task_id, task.parent_id)
                        ep.log_action("run_tests", {"path": task.test_path}, evidence["ok"], evidence.get("summary", ""))
                        self.runtime.memory.finish_episode(ep, success, evidence.get("summary"), error)
                    if (success and task.required_artifact_suffixes and not _has_deliverable(
                            self.runtime, before_delivery, task.required_artifact_suffixes)):
                        success = False
                        error = f"缺少新生成或更新的交付文件（{', '.join(task.required_artifact_suffixes)}）"
                    if success and task.require_code_changes and not _has_feature_changes(
                            self.runtime, before_delivery, task.test_path,
                            (self.session.tests or {}).get("passed_test_files", [])):
                        success = False
                        error = "This task requires new or updated source and feature tests. Passing old tests alone is insufficient."
                    if success or self.session.handoff or self.session.exhausted or self.session.cancelled:
                        break
                    prompt = json.dumps({
                        "instruction": "验收尚未通过。先定位下方真实失败，再做最小修复。"
                                       "如果新测试中的预期值有矛盾，请按实际测试数据重新计算，保留覆盖范围。"
                                       "修改后重跑测试，原文件未变时不要反复运行同一失败用例。",
                        "description": task.description,
                        "required_artifact_suffixes": task.required_artifact_suffixes,
                        "require_new_code_and_tests": task.require_code_changes,
                        "error": error, "tests": self.session.tests,
                        "remaining_rounds": max_rounds - rounds,
                        "required_tools": task.required_tools,
                    }, ensure_ascii=False)
            except Exception as exc:
                fatal_error = True
                error = redact(f"{type(exc).__name__}: {exc}")
            finally:
                self._in_task = False
            try:
                current = snapshot(self.runtime)
                artifacts = []
                manifest = {}
                for path, metadata in current.items():
                    try:
                        code_path(self.runtime, path)
                    except ValueError:
                        continue
                    if success and task.auto_verify:
                        manifest[path] = metadata
                    # Keep the task's own deliverable visible when a later
                    # attempt verifies it without rewriting identical bytes.
                    is_delivery = (success and PurePath(path).suffix.lower() in task.required_artifact_suffixes
                                   and before_delivery.get(path) != metadata)
                    if initial.get(path) == metadata and not is_delivery:
                        continue
                    artifacts.append({"agent_id": self.runtime.agent_id, "task_id": task.task_id,
                                      "path": path, **metadata})
            except Exception as exc:
                artifacts, success, error = [], False, redact(str(exc))
                manifest = {}
            if self.session.cancelled:
                success, error = False, "任务已取消"
            status = ("cancelled" if self.session.cancelled else
                      "completed" if success else "needs_input" if self.session.handoff else
                      "budget_exhausted" if not fatal_error and (
                          self.session.exhausted or rounds == max_rounds) else "failed")
            git = {a["tool"]: a["result"] for a in self.session.actions if a["tool"].startswith("git_")}
            summary = self._summary.strip()
            if success and not summary:
                summary = coder_summary(artifacts, self.session.tests)
            result = CoderTaskResult(task.task_id, task.parent_id, success, status, summary, error,
                                     rounds, round(time.monotonic() - started, 3), artifacts,
                                     self.session.tests, git, self.session.handoff, agent_id=self.runtime.agent_id,
                                     workspace_files=manifest if success else {})
            record = result.to_dict()
            if task.required_artifact_suffixes or task.require_code_changes:
                record["delivery_baseline"] = before_delivery
            task_log.append(redact(record))
            self.last_result, self._task = result, None
            return result

    async def aexecute_task(self, task: CoderTask, *, max_rounds: int = 3) -> CoderTaskResult:
        cancel = threading.Event()
        return await self._drain_on_cancel(asyncio.to_thread(
            self.execute_task, task, max_rounds=max_rounds, _cancel_event=cancel), cancel)


def build_coder(rt: AgentRuntime, model=None) -> CoderAgent:
    delivery_only = not rt.config.required_tools and bool(rt.config.artifact_formats)
    base_prompt = DELIVERY_SYSTEM if delivery_only else SYSTEM
    budget = {} if delivery_only else {"max_actions": 64, "max_test_runs": 6}
    return CoderAgent(rt, f"{base_prompt}\n\n{rt.config.prompt}".strip(), model=model,
                      delivery_only=delivery_only, **budget)
