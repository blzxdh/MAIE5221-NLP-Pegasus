"""Executor：在 agent 自己的环境里执行命令。

负责人：A    类别：[改CAMEL]
参考：
    - CAMEL camel/interpreters/subprocess_interpreter.py（本地子进程执行）
    - CAMEL camel/interpreters/docker_interpreter.py（容器内执行）
    - CAMEL TerminalToolkit(working_directory=..., use_docker_backend=True,
      docker_container_name=...)：可连接到我们启动的容器
我们的改动：每个 agent 一个容器，只挂载自己的工作区；按 agent 设置网络、资源和密钥
"""
from __future__ import annotations

import logging
import os
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from .policy import Action, Policy
from .workspace import Workspace

log = logging.getLogger(__name__)

# 这些环境变量默认不传给子进程；只有 policy.secrets 中列出的才会注入
SECRET_ENV_KEYS = ("DEEPSEEK_API_KEY", "HKGAI_API_KEY", "GITHUB_TOKEN")


@dataclass
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class BaseExecutor(ABC):
    def __init__(self, workspace: Workspace, policy: Policy):
        self.workspace = workspace
        self.policy = policy

    @abstractmethod
    def run(self, cmd: str, timeout: int | None = None) -> ExecResult: ...


class LocalExecutor(BaseExecutor):
    """降级方案：本地子进程，cwd 固定为工作区。只有路径级隔离，没有进程级隔离。"""

    def __init__(self, workspace: Workspace, policy: Policy):
        super().__init__(workspace, policy)
        log.warning("[%s] 使用 LocalExecutor：只有路径级隔离，正式评测请使用 DockerExecutor",
                    workspace.agent_id)

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV_KEYS}
        for k in self.policy.cfg.secrets:
            if k in os.environ:
                env[k] = os.environ[k]
        return env

    def run(self, cmd: str, timeout: int | None = None) -> ExecResult:
        self.policy.check(Action(self.workspace.agent_id, "shell", cmd))
        timeout = timeout or self.policy.cfg.timeout_s
        t0 = time.time()
        try:
            p = subprocess.run(cmd, shell=True, cwd=self.workspace.root, env=self._env(),
                               capture_output=True, text=True, timeout=timeout)
            return ExecResult(p.returncode, p.stdout, p.stderr, round(time.time() - t0, 3))
        except subprocess.TimeoutExpired as e:
            return ExecResult(-1, e.stdout or "", f"timeout after {timeout}s",
                              round(time.time() - t0, 3), timed_out=True)


class DockerExecutor(BaseExecutor):
    """每个 agent 一个长期运行的容器，工作区挂载到 /workspace。

    TODO(A, 第 2 周)：
      1. start()：用 docker SDK 启动容器
           image=settings.sandbox["image"]，name=self.container_name，
           volumes={workspace.root: {"bind": "/workspace", "mode": "rw"}}，working_dir="/workspace"，
           network_mode="none" if not policy.cfg.network，mem_limit / nano_cpus，user="sandbox"，
           environment 只包含 policy.cfg.secrets
      2. run()：先 policy.check()，再 container.exec_run(["bash", "-lc", cmd], demux=True)，加超时
      3. stop()：停止并删除容器；注册 atexit 清理
      4. as_terminal_toolkit()：给 C / D 用的 CAMEL TerminalToolkit，连接到这个容器
    """

    def __init__(self, workspace: Workspace, policy: Policy, image: str = "maie5221-mas-sandbox:latest"):
        super().__init__(workspace, policy)
        self.image = image
        self.container_name = f"mas-{workspace.agent_id}"

    def start(self) -> None:
        raise NotImplementedError

    def run(self, cmd: str, timeout: int | None = None) -> ExecResult:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def as_terminal_toolkit(self):
        from camel.toolkits import TerminalToolkit

        return TerminalToolkit(working_directory="/workspace", use_docker_backend=True,
                               docker_container_name=self.container_name,
                               timeout=float(self.policy.cfg.timeout_s))


def make_executor(workspace: Workspace, policy: Policy, prefer_docker: bool = False,
                  image: str = "maie5221-mas-sandbox:latest") -> BaseExecutor:
    if prefer_docker:
        try:
            ex = DockerExecutor(workspace, policy, image)
            ex.start()
            return ex
        except NotImplementedError:
            log.warning("DockerExecutor 尚未实现，降级为 LocalExecutor")
        except Exception as e:  # docker 未安装 / 未启动
            log.warning("Docker 不可用（%s），降级为 LocalExecutor", e)
    return LocalExecutor(workspace, policy)
