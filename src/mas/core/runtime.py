"""AgentRuntime：为一个 agent 组装它专属的工作区、记忆、策略和执行器。

负责人：A    类别：[自研]（CAMEL 没有对应概念，由使用者自行组装）
用法：
    rt = AgentRuntime("coder")
    rt.workspace / rt.memory / rt.policy / rt.executor
"""
from __future__ import annotations

from pathlib import Path

from ..config import Settings, data_dir, load_settings, memory_dir, workspace_dir
from ..memory import MemoryManager
from ..sandbox import Policy, SandboxPolicy, Workspace, make_executor
from ..sandbox.policy import ApprovalFn
from ..sandbox.executor import execution_backend


class AgentRuntime:
    def __init__(self, agent_id: str, *, data_root: Path | str | None = None,
                 approval_fn: ApprovalFn | None = None, prefer_docker: bool | None = None,
                 settings: Settings | None = None, backend: str | None = None):
        self.settings = settings or load_settings()
        if agent_id not in self.settings.agents:
            raise KeyError(f"未在 configs/agents.yaml 中配置：{agent_id}")
        self.agent_id = agent_id
        self.config = self.settings.agents[agent_id]
        self.backend = execution_backend(backend, prefer_docker)
        base = Path(data_root).resolve() if data_root else data_dir()

        self.workspace = Workspace(agent_id, workspace_dir(base))
        self.imported_artifacts: dict[str, str] = {}
        self.filer_deliveries: dict[tuple[str, str], dict] = {}
        self.memory = MemoryManager(agent_id, memory_dir(base))
        sb = self.settings.sandbox
        self.policy = Policy(
            SandboxPolicy(agent_id=agent_id, network=self.config.network,
                          mem_limit=sb.get("mem_limit", "1g"), cpus=sb.get("cpus", 1.0),
                          timeout_s=sb.get("timeout_s", 60), secrets=list(self.config.secrets)),
            approval_fn=approval_fn,
        )
        self._executor = None

    @property
    def executor(self):
        """按需创建执行器（planner 不需要）。"""
        if not self.config.needs_sandbox:
            raise RuntimeError(f"{self.agent_id} 不需要执行环境（needs_sandbox=false）")
        if self._executor is None:
            images = self.settings.sandbox
            image = images.get(f"{self.agent_id}_image") or images.get(f"{self.config.kind}_image")
            self._executor = make_executor(self.workspace, self.policy, backend=self.backend,
                                           image=image or images.get("image", "maie5221-mas-sandbox:latest"))
        return self._executor

    def __repr__(self) -> str:
        return f"AgentRuntime({self.agent_id!r}, backend={self.backend!r}, workspace={self.workspace.root})"

    def close(self) -> None:
        """清理已创建的执行器；不会为清理操作额外启动 Docker。"""
        if self._executor is not None:
            self._executor.stop()
            self._executor = None

    def __enter__(self) -> "AgentRuntime":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
