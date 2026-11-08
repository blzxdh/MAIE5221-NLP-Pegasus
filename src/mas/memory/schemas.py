"""记忆数据结构：Episode（任务经历）、Lesson（经验）、Action（一次工具调用）。

负责人：A    类别：[自研]
参考：CAMEL camel/memories/records.py 的 MemoryRecord（字段组织方式与 to_dict / from_dict）
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from typing import Any


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class _Serializable:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)  # type: ignore[arg-type]

    @classmethod
    def from_dict(cls, d: dict[str, Any]):
        names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class Action(_Serializable):
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    ok: bool | None = None
    output_head: str = ""          # 输出前 500 字，避免日志过大
    exit_code: int | None = None
    timed_out: bool = False
    error: str | None = None
    ts: float = field(default_factory=time.time)


@dataclass
class Episode(_Serializable):
    agent_id: str
    task: str
    task_id: str | None = None
    parent_id: str | None = None
    episode_id: str = field(default_factory=lambda: new_id("ep"))
    actions: list[dict[str, Any]] = field(default_factory=list)
    success: bool | None = None    # None 表示未验证；ended_at 区分执行中与已结束
    status: str = "running"        # running / succeeded / failed / unverified
    error: str | None = None
    result: str | None = None
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    duration_s: float | None = None
    used_lessons: list[str] = field(default_factory=list)

    def log_action(self, tool: str, args: dict[str, Any] | None = None,
                   ok: bool | None = None, output: str = "", *, exit_code: int | None = None,
                   timed_out: bool = False, error: str | None = None) -> None:
        from ..results import redact
        self.actions.append(Action(tool=tool, args=args or {}, ok=ok,
                                   output_head=redact(str(output))[:500], exit_code=exit_code,
                                   timed_out=timed_out, error=redact(error)).to_dict())
        self.actions[-1]["args"] = redact(self.actions[-1]["args"])


@dataclass
class Lesson(_Serializable):
    agent_id: str
    content: str
    tags: list[str] = field(default_factory=list)
    kind: str = "success_pattern"  # success_pattern | failure_avoidance
    source_episode: str | None = None
    lesson_id: str = field(default_factory=lambda: new_id("l"))
    use_count: int = 0
    success_count: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    @property
    def confidence(self) -> float:
        """拉普拉斯平滑后的成功率：(success + 1) / (use + 2)。"""
        return (self.success_count + 1) / (self.use_count + 2)
