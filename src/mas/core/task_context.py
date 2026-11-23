"""当前 Workforce 子任务的身份，随异步调用和 asyncio.to_thread 传播。"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskIdentity:
    task_id: str
    parent_id: str | None
    content: str | None = None
    event_window: tuple[str, str] | None = None
    verified_events: tuple[dict, ...] = ()
    reference_sources: tuple[dict, ...] = ()
    fact_check: bool = False
    documents: tuple[tuple[str, str], ...] = ()


worker_task: ContextVar[TaskIdentity | None] = ContextVar("mas_worker_task", default=None)
