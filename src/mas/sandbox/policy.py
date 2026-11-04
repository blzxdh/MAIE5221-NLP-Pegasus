"""Policy：每个 agent 的隔离策略与危险操作审批。

负责人：A    类别：[改CAMEL]
参考：CAMEL TerminalToolkit 的 safe_mode / allowed_commands
我们的改动：
    - 按 agent 配置网络、资源、可注入的密钥
    - 危险操作通过 approval_fn 回调交给 HITL（B 实现 orchestration/hitl.py）
    - 默认拒绝：没有配置审批回调时，危险操作一律不执行
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .workspace import SandboxViolation

DANGEROUS_PATTERNS: list[str] = [
    r"\brm\s+-[a-zA-Z]*[rf]",       # rm -r / rm -f / rm -rf
    r"\bgit\s+push\b",
    r"\bgit\s+reset\s+--hard\b",
    r"\bsudo\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r":\(\)\s*\{",                  # fork bomb
    r"\b(shutdown|reboot)\b",
    r"\b(curl|wget)\b[^|]*\|\s*(ba|z)?sh",
]


@dataclass
class Action:
    agent_id: str
    kind: str          # shell | file_delete | git_push | ...
    detail: str


@dataclass
class SandboxPolicy:
    agent_id: str
    network: bool = False
    mem_limit: str = "1g"
    cpus: float = 1.0
    timeout_s: int = 60
    secrets: list[str] = field(default_factory=list)  # 预留；普通执行器不注入这些凭据
    allowed_commands: list[str] | None = None   # None 表示不限制（仍会检查危险命令）


ApprovalFn = Callable[[Action], bool]


def deny_all(action: Action) -> bool:
    return False


class Policy:
    def __init__(self, sandbox_policy: SandboxPolicy, approval_fn: ApprovalFn | None = None):
        self.cfg = sandbox_policy
        self.approval_fn = approval_fn or deny_all

    def is_dangerous(self, action: Action) -> bool:
        if action.kind in {"file_delete", "git_push"}:
            return True
        if action.kind == "shell":
            return any(re.search(p, action.detail) for p in DANGEROUS_PATTERNS)
        return False

    def check(self, action: Action) -> None:
        """不允许执行时抛出 SandboxViolation。"""
        if action.kind == "shell" and self.cfg.allowed_commands is not None:
            head = action.detail.strip().split()[0] if action.detail.strip() else ""
            if head not in self.cfg.allowed_commands:
                raise SandboxViolation(f"[{action.agent_id}] 命令不在白名单：{head}")
        if self.is_dangerous(action) and not self.approval_fn(action):
            raise SandboxViolation(f"[{action.agent_id}] 危险操作未获批准：{action.detail}")
