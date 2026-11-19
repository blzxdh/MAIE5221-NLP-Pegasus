"""Agent 3 的工具结果、任务内状态与验证快照；不改变其他 agent 的接口。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Callable

from ..core.runtime import AgentRuntime

INTERNAL_DIRS = {".git", ".mas", "__pycache__", ".pytest_cache", ".venv", "venv"}
TEXT_SUFFIXES = {".py", ".md", ".txt", ".toml", ".ini", ".cfg", ".json", ".yaml", ".yml",
                 ".html", ".css", ".js"}
SECRET_KEYS = ("GITHUB_TOKEN", "DEEPSEEK_API_KEY", "HKGAI_API_KEY", "GITHUB_ACCESS_TOKEN")


def is_internal_part(name: str) -> bool:
    return name in INTERNAL_DIRS or name.startswith((".venv_", ".venv-", "venv_", "venv-"))


def execution_result(result) -> dict:
    return {"ok": result.ok, "exit_code": result.exit_code, "timed_out": result.timed_out,
            "stdout": result.stdout[-6000:], "stderr": result.stderr[-3000:],
            "duration_s": result.duration_s}


def redact(value):
    """工具输出 / 日志只保存脱敏值，真实凭据不作为 LLM 参数。"""
    if isinstance(value, dict):
        return {str(k): redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if not isinstance(value, str):
        return value
    for key in SECRET_KEYS:
        secret = os.getenv(key)
        if secret:
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"https://[^/\s@]+@", "https://[REDACTED]@", value)
    return re.sub(r"(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,})",
                  "[REDACTED]", value)


def code_path(rt: AgentRuntime, path: str) -> tuple[Path, str]:
    full = rt.workspace.resolve(path)
    relative = full.relative_to(rt.workspace.root)
    if any(is_internal_part(p) or p.startswith(".env") for p in relative.parts):
        raise ValueError("不能通过代码工具访问内部目录或 .env 文件")
    if full.suffix.lower() not in TEXT_SUFFIXES and full.name != ".gitignore":
        raise ValueError("仅支持 Python、网页源码、文本项目配置及 .md / .txt 文档")
    return full, relative.as_posix()


def snapshot(rt: AgentRuntime) -> dict[str, dict]:
    """按内容识别验证后的修改，包括通过 shell 改写的文件；不遍历内部目录。"""
    files, total = {}, 0
    for directory, dirs, names in os.walk(rt.workspace.root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not is_internal_part(d))
        for name in sorted(names):
            path = Path(directory) / name
            rel = path.relative_to(rt.workspace.root).as_posix()
            full = rt.workspace.resolve(rel)
            if path.is_symlink() or not full.is_file():
                raise ValueError(f"不支持快照中的符号链接或特殊文件：{rel}")
            size = full.stat().st_size
            total += size
            if size > 8_000_000 or total > 32_000_000 or len(files) >= 2000:
                raise ValueError("工作区快照超过限制（单文件 8MB / 总计 32MB / 2000 文件）")
            files[rel] = {"sha256": hashlib.sha256(full.read_bytes()).hexdigest(), "size": size}
    return files


def fingerprint(files: dict) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


class CoderSession:
    """每个 worker / clone 独立，所有工具共享同一任务的预算与证据。"""

    def __init__(self, rt: AgentRuntime, max_actions: int = 40, max_test_runs: int = 4):
        if max_actions < 1 or max_test_runs < 1:
            raise ValueError("工具和测试预算必须大于 0")
        self.rt, self.max_actions, self.max_test_runs = rt, max_actions, max_test_runs
        self.lock = threading.RLock()
        self.stop_requested = lambda: False
        self.reset()

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set() or bool(self.stop_requested())

    def reset(self) -> None:
        self.cancel_event = threading.Event()
        self.actions: list[dict] = []
        self.tests: dict | None = None
        self.test_fingerprint: str | None = None
        self.last_test_fingerprint: str | None = None
        self.reuse_tests = False
        self.test_runs = 0
        self.exhausted = False
        self.handoff: dict | None = None

    def invoke(self, tool: str, args: dict, operation: Callable[[], dict]) -> dict:
        with self.lock:
            if self.cancelled or self.handoff:
                return {"ok": False, "error": "任务已取消或已交接，停止接收工具调用",
                        "cancelled": self.cancelled}
            if len(self.actions) >= self.max_actions:
                self.exhausted = True
                return {"ok": False, "error": "工具调用预算已耗尽", "budget_exhausted": True}
            try:
                result = operation()
            except Exception as exc:
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            result = redact(result)
            if tool == "run_tests":
                self.tests = result
            self.actions.append({"tool": tool, "args": redact(args), "ok": result["ok"],
                                 "result": result})
            return result

    def check(self, required: tuple[str, ...] = (), *, test_path: str | None = None) -> tuple[bool, str | None]:
        if self.cancelled:
            return False, "任务已取消"
        if self.handoff:
            return False, "任务需要外部输入，已生成交接请求"
        if self.exhausted:
            return False, "任务执行预算已耗尽"
        latest = {a["tool"]: a["result"] for a in self.actions}
        if not required:
            required = (("run_tests",) if any(k in latest for k in ("write_code", "run_tests"))
                        else (tuple(latest)[-1:] if latest else ("run_tests",)))
        for name in required:
            result = latest.get(name)
            if not result or not result["ok"]:
                return False, f"缺少成功的验收操作：{name}"
            if name == "run_tests":
                # 任务指定目标时，其他目录的绿色结果不能充当验收证据。
                if test_path is not None:
                    expected = self.rt.workspace.resolve(test_path).relative_to(self.rt.workspace.root).as_posix()
                    if result.get("test_path") != expected:
                        return False, f"验收要求运行 {expected}，实际运行 {result.get('test_path')}"
                if self.test_fingerprint != fingerprint(snapshot(self.rt)):
                    return False, "测试后工作区已变化，必须重新运行测试"
            if name in {"git_commit", "git_push"} and result.get("worktree_fingerprint"):
                if result["worktree_fingerprint"] != fingerprint(snapshot(self.rt)):
                    return False, "Git 操作后工作区已变化，提交 / 推送证据已过期"
        if {"git_commit", "git_push"}.issubset(required):
            if latest["git_commit"].get("commit_sha") != latest["git_push"].get("commit_sha"):
                return False, "推送的提交与本任务新提交不一致"
        return True, None
