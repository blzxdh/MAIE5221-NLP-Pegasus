"""Agent3 代码工具：写代码、运行、测试。全部在 coder 的沙箱中执行。

负责人：D    类别：[直接用] + [自研]
参考：
    - CAMEL camel/toolkits/code_execution.py 的 CodeExecutionToolkit
    - CAMEL TerminalToolkit（shell_exec / shell_view / shell_kill_process）；
      Docker 模式下可直接用 DockerExecutor.as_terminal_toolkit()
    - Reflexion（https://arxiv.org/abs/2303.11366）在编程任务上用测试反馈驱动反思与重写
"""
from __future__ import annotations

from ..core.toolkit import MasToolkit


class CodeTools(MasToolkit):
    TOOL_METHODS = ("run_shell", "write_code", "run_tests")

    def run_shell(self, cmd: str, timeout: int = 60) -> str:
        """在 coder 的沙箱里执行 shell 命令。

        Args:
            cmd: 要执行的命令。
            timeout: 超时秒数。
        """
        try:
            r = self.rt.executor.run(cmd, timeout=timeout)
            return f"exit_code={r.exit_code}\n--- stdout ---\n{r.stdout[-4000:]}\n--- stderr ---\n{r.stderr[-2000:]}"
        except Exception as e:
            return f"ERROR: {e}"

    def write_code(self, path: str, code: str) -> str:
        """把代码写入工作区文件。

        Args:
            path: 相对于工作区的路径，例如 src/main.py。
            code: 代码内容。
        """
        # TODO(D, 第 1 周)：self.rt.workspace.write_text(path, code)，返回写入的路径
        raise NotImplementedError

    def run_tests(self, path: str = "tests") -> dict:
        """运行 pytest，返回 {passed, failed, errors, summary}。

        Args:
            path: 测试目录或文件。
        """
        # TODO(D, 第 2 周)：run_shell(f"python -m pytest {path} -q") 并解析结果；
        #   结果供 CoderAgent.judge_success 使用
        raise NotImplementedError
