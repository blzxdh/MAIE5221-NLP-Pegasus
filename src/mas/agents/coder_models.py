"""Agent 3 的任务 / 产物 / 交接契约；供未来 Planner 调用，不引入新调度框架。"""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

ACCEPTANCE_TOOLS = frozenset({"run_tests", "run_code", "git_init", "git_status", "git_log",
                              "git_commit", "git_push", "git_remote", "git_clone"})


@dataclass
class CoderTask:
    description: str
    task_id: str = field(default_factory=lambda: f"coder-{uuid.uuid4().hex[:12]}")
    parent_id: str | None = None
    required_tools: tuple[str, ...] = ("run_tests",)
    test_path: str = "tests"
    inputs: dict[str, str] = field(default_factory=dict)
    context: list[str] = field(default_factory=list)

    def __post_init__(self):
        self.required_tools = tuple(self.required_tools)
        if not self.description.strip() or not self.task_id.strip():
            raise ValueError("任务描述与 task_id 不能为空")
        if not self.required_tools or set(self.required_tools) - ACCEPTANCE_TOOLS:
            raise ValueError("required_tools 必须是受支持的非空验收操作列表")


@dataclass
class CoderTaskResult:
    task_id: str
    parent_id: str | None
    success: bool
    status: str
    summary: str
    error: str | None
    rounds: int
    duration_s: float
    artifacts: list[dict] = field(default_factory=list)
    tests: dict | None = None
    git: dict = field(default_factory=dict)
    handoff: dict | None = None
    agent_id: str = "coder"

    def to_dict(self) -> dict:
        return asdict(self)
