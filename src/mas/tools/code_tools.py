"""Agent 3 代码工具：参考 CAMEL Toolkit 结构，以真实执行反馈验收（mini-swe-agent）。"""
from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET

from ..core.toolkit import MasToolkit
from .coder_support import CoderSession, code_path, execution_result, fingerprint, is_internal_part, snapshot


class CodeTools(MasToolkit):
    TOOL_METHODS = ("read_code", "list_code", "write_code", "run_code", "run_shell", "run_tests")

    def __init__(self, runtime, session: CoderSession | None = None):
        super().__init__(runtime)
        self.session = session or CoderSession(runtime)

    def read_code(self, path: str) -> dict:
        """读取工作区内的源码或文本配置。

        Args:
            path: 工作区相对路径。
        """
        def read():
            full, rel = code_path(self.rt, path)
            if full.stat().st_size > 1_000_000:
                raise ValueError("读取文件超过 1MB")
            text = full.read_text(encoding="utf-8")
            return {"ok": True, "path": rel, "content": text[:20000], "truncated": len(text) > 20000}
        return self.session.invoke("read_code", {"path": path}, read)

    def list_code(self, path: str | None = ".") -> dict:
        """列出目录的直接子项，不暴露 .git 等内部目录。

        Args:
            path: 工作区相对目录，默认为当前根目录 "."。
        """
        target = path or "."

        def listing():
            full = self.rt.workspace.resolve(target)
            rel = full.relative_to(self.rt.workspace.root)
            if any(is_internal_part(p) or p.startswith(".env") for p in rel.parts):
                raise ValueError("不能列出内部目录")
            items = [p.name + ("/" if p.is_dir() else "") for p in full.iterdir()
                     if not is_internal_part(p.name) and not p.name.startswith(".env")]
            return {"ok": True, "files": sorted(items)[:200]}
        return self.session.invoke("list_code", {"path": target}, listing)

    def write_code(self, path: str, code: str) -> dict:
        """写入源码、文本配置或 .md / .txt / .html，并使先前测试证据失效。

        Args:
            path: 工作区相对路径，例如 src/main.py。
            code: UTF-8 文件内容。
        """
        def write():
            _, rel = code_path(self.rt, path)
            if len(code.encode("utf-8")) > 1_000_000:
                raise ValueError("写入文件超过 1MB")
            self.rt.workspace.write_text(rel, code)
            self.session.test_fingerprint = None
            return {"ok": True, "path": rel, "bytes": len(code.encode("utf-8"))}
        return self.session.invoke("write_code", {"path": path}, write)

    def append_code(self, path: str, code: str) -> dict:
        """向已有文件末尾追加内容，适合分段写入较长的 .html / .md 文件。

        Args:
            path: 工作区相对路径。
            code: 要追加的 UTF-8 内容。
        """
        def append():
            full, rel = code_path(self.rt, path)
            existing = full.read_text(encoding="utf-8") if full.is_file() else ""
            combined = existing + code
            raw_len = len(combined.encode("utf-8"))
            if raw_len > 1_000_000:
                raise ValueError("写入文件超过 1MB")
            self.rt.workspace.write_text(rel, combined)
            self.session.test_fingerprint = None
            return {"ok": True, "path": rel, "bytes": raw_len}
        return self.session.invoke("append_code", {"path": path}, append)

    def run_code(self, path: str, arguments: list[str] | None = None, timeout: int = 60) -> dict:
        """在沙箱运行 Python 文件，参数不经过 shell。

        Args:
            path: 工作区内的 .py 文件。
            arguments: 传入脚本的字符串参数。
            timeout: 超时秒数。
        """
        def run():
            full, rel = code_path(self.rt, path)
            if full.suffix != ".py" or not full.is_file():
                raise ValueError("run_code 要求存在的 .py 文件")
            return execution_result(self.rt.executor.run_argv([
                self.rt.executor.python_executable, "-B", "-X", f"pycache_prefix=.mas/bytecode/{uuid.uuid4().hex}",
                "--", rel, *(arguments or [])], timeout))
        return self.session.invoke("run_code", {"path": path, "arguments": arguments}, run)

    def run_shell(self, cmd: str, timeout: int = 60) -> dict:
        """在沙箱执行显式 shell 命令；不能代替 run_tests 验收。

        Args:
            cmd: shell 命令。
            timeout: 超时秒数。
        """
        return self.session.invoke("run_shell", {"cmd": cmd},
                                   lambda: execution_result(self.rt.executor.run(cmd, timeout)))

    def run_tests(self, path: str = "tests", timeout: int = 60) -> dict:
        """运行 pytest 并解析 JUnit XML；未收集测试、全跳过、超时均不算通过。

        Args:
            path: 工作区内的测试目录或 .py 文件。
            timeout: 超时秒数。
        """
        def test():
            full = self.rt.workspace.resolve(path)
            rel = full.relative_to(self.rt.workspace.root).as_posix()
            if any(p.startswith(".") for p in full.relative_to(self.rt.workspace.root).parts):
                raise ValueError("测试路径不能指向内部目录")
            before = fingerprint(snapshot(self.rt))
            if (self.session.reuse_tests and self.session.last_test_fingerprint == before
                    and self.session.tests and self.session.tests.get("test_path") == rel
                    and not self.session.tests.get("timed_out")):
                return {**self.session.tests, "reused": True}
            if self.session.test_runs >= self.session.max_test_runs:
                self.session.exhausted = True
                raise RuntimeError("测试 / 修复轮数已耗尽")
            self.session.test_runs += 1
            self.session.tests, self.session.test_fingerprint = None, None
            self.session.last_test_fingerprint = before
            report = f".mas/test-results/{uuid.uuid4().hex}.xml"
            self.rt.workspace.resolve(report).parent.mkdir(parents=True, exist_ok=True)
            result = self.rt.executor.run_argv([
                self.rt.executor.python_executable, "-B", "-X", f"pycache_prefix=.mas/bytecode/{uuid.uuid4().hex}",
                "-m", "pytest", "-q", "-p", "no:cacheprovider",
                "-o", "junit_family=xunit1", f"--junitxml={report}", "--", rel,
            ], timeout)
            outcome = execution_result(result)
            # 保存执行器实际收到的路径，验收时不依赖模型复述。
            outcome["test_path"] = rel
            report_file = self.rt.workspace.resolve(report)
            if not report_file.exists() or report_file.stat().st_size > 1_000_000:
                outcome.update(ok=False, passed=0, failed=0, errors=0, skipped=0,
                               summary="pytest 未生成有效 JUnit 报告", report=report)
            else:
                cases = list(ET.fromstring(report_file.read_bytes()).iter("testcase"))
                failed = sum(c.find("failure") is not None for c in cases)
                errors = sum(c.find("error") is not None for c in cases)
                skipped = sum(c.find("skipped") is not None for c in cases)
                passed = len(cases) - failed - errors - skipped
                passed_nodes = [c for c in cases if not any(
                    c.find(tag) is not None for tag in ("failure", "error", "skipped"))]
                passed_cases = [f"{c.get('classname', '')}::{c.get('name', '')}"[:240] for c in passed_nodes]
                passed_test_files = sorted({name for c in passed_nodes if (name := c.get('file'))})
                details = [node.text or node.get("message", "") for c in cases for node in c
                           if node.tag in {"failure", "error"}]
                outcome.update(ok=result.ok and passed > 0 and failed == errors == 0,
                               passed=passed, failed=failed, errors=errors, skipped=skipped,
                               summary=f"{passed} passed, {failed} failed, {errors} errors, {skipped} skipped",
                               details="\n".join(details)[:6000], report=report,
                               passed_cases=passed_cases[:80], passed_test_files=passed_test_files)
            after = fingerprint(snapshot(self.rt))
            if before != after:
                outcome.update(ok=False, error="测试期间工作区文件发生变化，请重新验证")
            if outcome["ok"]:
                self.session.test_fingerprint = after
            self.session.tests = outcome
            return outcome
        return self.session.invoke("run_tests", {"path": path}, test)
