"""Agent 3 的任务 / 产物 / 交接契约，供 Planner 显式分派及续跑。"""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

ACCEPTANCE_TOOLS = frozenset({"run_tests", "run_code", "git_init", "git_status", "git_log",
                              "git_commit", "git_push", "git_remote", "git_clone", "write_code", "read_code"})


@dataclass
class CoderTask:
    """调用方指定验收条件。inputs 的键是 Coder 工作区内的相对路径。"""

    description: str
    task_id: str = field(default_factory=lambda: f"coder-{uuid.uuid4().hex[:12]}")
    parent_id: str | None = None
    required_tools: tuple[str, ...] = ("run_tests",)
    test_path: str = "tests"  # 仅在 required_tools 包含 run_tests 时作为验收目标。
    inputs: dict[str, str] = field(default_factory=dict)
    context: list[str] = field(default_factory=list)
    auto_verify: bool = False
    required_artifact_suffixes: tuple[str, ...] = ()
    require_code_changes: bool = False

    def __post_init__(self):
        self.required_tools = tuple(self.required_tools)
        self.required_artifact_suffixes = tuple(self.required_artifact_suffixes)
        if not self.description.strip() or not self.task_id.strip():
            raise ValueError("任务描述与 task_id 不能为空")
        if (not self.required_tools and not self.required_artifact_suffixes
                or set(self.required_tools) - ACCEPTANCE_TOOLS):
            raise ValueError("required_tools 必须是受支持的非空验收操作列表")
        if set(self.required_artifact_suffixes) - {".md", ".txt", ".html"}:
            raise ValueError("不支持的交付格式")
        if self.require_code_changes and "run_tests" not in self.required_tools:
            raise ValueError("代码变更验收要求 run_tests")


@dataclass
class CoderTaskResult:
    """调度器读取 success/status 和工具证据，并用 artifacts 定位相对路径产物。"""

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
    workspace_files: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def coder_summary(artifacts, tests=None, *, success=True, error=None):
    lines = ["代码任务已完成。" if success else "代码任务未通过。"]
    if isinstance(tests, dict) and isinstance(tests.get("summary"), str) and tests["summary"]:
        lines.append(f"测试结果：{tests['summary']}")
    paths = list(dict.fromkeys(row["path"] for row in artifacts
                               if isinstance(row, dict) and isinstance(row.get("path"), str)))
    if paths:
        lines.append("本轮文件：" + "、".join(paths[:8]))
    if error and not success:
        lines.append(f"错误：{error}")
    return "\n".join(lines)
