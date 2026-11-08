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

import atexit
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from typing import Sequence

from .policy import Action, Policy
from .workspace import Workspace

log = logging.getLogger(__name__)

# 普通代码执行不注入凭据（包括旧配置 secrets 中列出的变量）。
# Git push 的临时凭据通道留给后续专用 Git 工具，不能放进长期容器。
SECRET_ENV_KEYS = ("DEEPSEEK_API_KEY", "HKGAI_API_KEY", "GITHUB_TOKEN")


def _text(value: str | bytes | None) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value or ""


def _argv(args: Sequence[str]) -> list[str]:
    if isinstance(args, (str, bytes)) or not args:
        raise ValueError("args 必须是非空的字符串参数列表")
    if any(not isinstance(arg, str) or "\0" in arg for arg in args):
        raise ValueError("每个参数必须是不含 NUL 的字符串")
    if not args[0]:
        raise ValueError("命令名不能为空")
    return list(args)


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

    @abstractmethod
    def run_argv(self, args: Sequence[str], timeout: int | None = None) -> ExecResult:
        """直接执行参数列表，不经过 shell 解释。"""
        ...

    def stop(self) -> None:
        """释放执行环境；本地执行器没有长期资源。"""

    def path_in_environment(self, relative: str) -> str:
        """将工作区相对路径映射到执行环境；不接受工作区外路径。"""
        return str(self.workspace.resolve(relative))

    @property
    def python_executable(self) -> str:
        return sys.executable

    def _timeout(self, timeout: int | None) -> int:
        limit = self.policy.cfg.timeout_s if timeout is None else timeout
        if limit <= 0:
            raise ValueError("timeout 必须大于 0")
        return limit

    def _check_argv(self, args: list[str]) -> None:
        action = Action(self.workspace.agent_id, "shell", shlex.join(args))
        self.policy.check(action)
        # git -C repo push 也必须触发审批，不依赖只匹配 'git push' 的正则。
        if args[0].replace("\\", "/").split("/")[-1] in {"git", "git.exe"}:
            if "push" in args[1:] and not self.policy.is_dangerous(action):
                self.policy.check(Action(self.workspace.agent_id, "git_push", shlex.join(args)))
            if ("reset" in args[1:] and "--hard" in args[1:]
                    and not self.policy.is_dangerous(action)):
                self.policy.check(Action(self.workspace.agent_id, "shell", "git reset --hard"))


def execution_backend(backend: str | None = None, prefer_docker: bool | None = None) -> str:
    """默认使用 Docker；兼容已有调用方显式传入的 prefer_docker。"""
    if backend is not None and backend not in {"docker", "local"}:
        raise ValueError("backend 必须是 docker 或 local")
    legacy = None if prefer_docker is None else ("docker" if prefer_docker else "local")
    if backend is not None and legacy is not None and backend != legacy:
        raise ValueError("backend 与 prefer_docker 的设置冲突")
    return backend or legacy or "docker"


def _docker_environment() -> dict[str, str]:
    """兼容 Docker Desktop 用户 socket，同时尊重显式配置的 Docker 地址。"""
    environment = {key: os.environ[key] for key in
                   ("DOCKER_HOST", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH") if key in os.environ}
    desktop_socket = Path.home() / ".docker" / "run" / "docker.sock"
    if (not environment.get("DOCKER_HOST") and not Path("/var/run/docker.sock").exists()
            and desktop_socket.is_socket()):
        environment["DOCKER_HOST"] = f"unix://{desktop_socket}"
    return environment


class LocalExecutor(BaseExecutor):
    """显式选择的可信本地调试模式；没有进程 / 文件系统隔离。"""

    def __init__(self, workspace: Workspace, policy: Policy):
        super().__init__(workspace, policy)
        log.warning("[%s] 使用 LocalExecutor：只有路径级隔离，正式评测请使用 DockerExecutor",
                    workspace.agent_id)

    def _env(self) -> dict[str, str]:
        excluded = {k.upper() for k in (*SECRET_ENV_KEYS, *self.policy.cfg.secrets)}
        return {k: v for k, v in os.environ.items() if k.upper() not in excluded}

    def run(self, cmd: str, timeout: int | None = None) -> ExecResult:
        self.policy.check(Action(self.workspace.agent_id, "shell", cmd))
        return self._run(cmd, shell=True, timeout=self._timeout(timeout))

    def run_argv(self, args: Sequence[str], timeout: int | None = None) -> ExecResult:
        args = _argv(args)
        self._check_argv(args)
        return self._run(args, shell=False, timeout=self._timeout(timeout))

    def _run(self, cmd: str | list[str], *, shell: bool, timeout: int) -> ExecResult:
        t0 = time.monotonic()
        try:
            p = subprocess.run(cmd, shell=shell, cwd=self.workspace.root, env=self._env(),
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout)
            return ExecResult(p.returncode, p.stdout, p.stderr, round(time.monotonic() - t0, 3))
        except subprocess.TimeoutExpired as e:
            return ExecResult(-1, _text(e.stdout), f"timeout after {timeout}s",
                              round(time.monotonic() - t0, 3), timed_out=True)


class DockerExecutor(BaseExecutor):
    """参考 CAMEL DockerInterpreter 的惰性容器生命周期，统一使用 Docker SDK。

    每个实例一个容器，只挂载其工作区；普通执行不传宿主机密钥。
    超时 / 执行通信失败会强制删除整个容器，下一次执行重新创建。
    """

    def __init__(self, workspace: Workspace, policy: Policy, image: str = "maie5221-mas-sandbox:latest"):
        super().__init__(workspace, policy)
        self.image = image
        self.container_name = f"mas-{workspace.agent_id}-{uuid.uuid4().hex[:12]}"
        self._client = None
        self._container = None
        self._lock = threading.RLock()
        self._registered = False

    def start(self) -> None:
        import docker

        with self._lock:
            if self._container is not None:
                return
            try:
                self._client = docker.from_env(timeout=10, environment=_docker_environment())
                self._client.ping()
                # 镜像须事先构建；执行用户任务时不隐式拉取 / 构建镜像。
                self._client.images.get(self.image)
                self._container = self._client.containers.create(self.image, **self._container_options())
                atexit.register(self._cleanup_at_exit)
                self._registered = True
                self._container.start()
            except Exception as exc:
                self.stop()
                raise RuntimeError(
                    "Docker sandbox 启动失败；不会降级为本地执行。"
                    "请启动 Docker Linux 引擎并先构建沙箱镜像。"
                ) from exc

    def run(self, cmd: str, timeout: int | None = None) -> ExecResult:
        self.policy.check(Action(self.workspace.agent_id, "shell", cmd))
        return self._execute(["bash", "-lc", cmd], self._timeout(timeout))

    def path_in_environment(self, relative: str) -> str:
        rel = self.workspace.resolve(relative).relative_to(self.workspace.root).as_posix()
        return "/workspace" if rel == "." else f"/workspace/{rel}"

    @property
    def python_executable(self) -> str:
        return "python"

    def _container_options(self) -> dict:
        return dict(
            command=["sleep", "infinity"], detach=True,
            name=self.container_name, working_dir="/workspace", user="sandbox",
            volumes={str(self.workspace.root): {"bind": "/workspace", "mode": "rw"}},
            environment={}, network_mode="bridge" if self.policy.cfg.network else "none",
            mem_limit=self.policy.cfg.mem_limit, nano_cpus=int(self.policy.cfg.cpus * 1_000_000_000),
            pids_limit=128, cap_drop=["ALL"], security_opt=["no-new-privileges:true"], init=True,
        )

    def run_argv(self, args: Sequence[str], timeout: int | None = None) -> ExecResult:
        args = _argv(args)
        self._check_argv(args)
        return self._execute(args, self._timeout(timeout))

    def _execute(self, args: list[str], timeout: int) -> ExecResult:
        with self._lock:
            self.start()
            container = self._container
            results: Queue = Queue(maxsize=1)
            t0 = time.monotonic()

            def execute() -> None:
                try:
                    result = container.exec_run(
                        args, workdir="/workspace", user="sandbox", demux=True,
                    )
                    results.put((result, None))
                except Exception as exc:
                    results.put((None, exc))

            # SDK 的 exec_run 没有命令级超时；主线程设截止时间，超时销毁容器。
            worker = threading.Thread(target=execute, daemon=True)
            worker.start()
            try:
                result, error = results.get(timeout=timeout)
            except Empty:
                self.stop()  # 删除整个容器，包括命令启动的后台进程；失败则抛错。
                return ExecResult(-1, "", f"timeout after {timeout}s; container removed",
                                  round(time.monotonic() - t0, 3), timed_out=True)
            if error is not None:
                self.stop()
                raise RuntimeError("Docker 执行失败，容器已清理；不会在宿主机重试") from error
            stdout, stderr = result.output
            return ExecResult(result.exit_code, _text(stdout), _text(stderr),
                              round(time.monotonic() - t0, 3))

    def stop(self) -> None:
        from docker.errors import NotFound

        with self._lock:
            if self._container is not None:
                try:
                    self._container.remove(force=True)
                except NotFound:
                    pass
                # 如果删除失败，保留引用，以便显式重试 / atexit 清理。
                self._container = None
            if self._client is not None:
                self._client.close()
                self._client = None
            if self._registered:
                atexit.unregister(self._cleanup_at_exit)
                self._registered = False

    def _cleanup_at_exit(self) -> None:
        try:
            self.stop()
        except Exception as exc:
            log.error("[%s] 容器清理失败：%s", self.workspace.agent_id, type(exc).__name__)

    def as_terminal_toolkit(self):
        # 直接暴露 CAMEL TerminalToolkit 会绕过这里的审批和超时销毁逻辑。
        raise NotImplementedError("请通过 executor.run / run_argv 调用，不能绕过公共执行策略")


def make_executor(workspace: Workspace, policy: Policy, prefer_docker: bool | None = None,
                  image: str = "maie5221-mas-sandbox:latest", *,
                  backend: str | None = None) -> BaseExecutor:
    if execution_backend(backend, prefer_docker) == "docker":
        ex = DockerExecutor(workspace, policy, image)
        ex.start()
        return ex
    return LocalExecutor(workspace, policy)
