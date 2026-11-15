"""Planner 的显式 CoderTask 路由；等待输入期间不占用 coder 工作区锁。"""
from __future__ import annotations

from dataclasses import replace
import uuid

from ..agents.coder_models import CoderTask, CoderTaskResult


class PlannerCoder:
    def __init__(self, coder):
        self.coder = coder
        self.pending: dict[str, CoderTask] = {}
        self.results: dict[str, CoderTaskResult] = {}

    def dispatch(self, task: CoderTask, *, max_rounds: int = 3) -> CoderTaskResult:
        if task.task_id in self.results:
            raise ValueError('task_id 已使用；续跑请生成新的子任务')
        result = self.coder.execute_task(task, max_rounds=max_rounds)
        self.results[task.task_id] = result
        if result.status == 'needs_input':
            self.pending[task.task_id] = task
        return result

    def resume(self, task_id: str, *, inputs: dict[str, str],
               context: list[str] | None = None, max_rounds: int = 3) -> CoderTaskResult:
        if task_id not in self.pending:
            raise ValueError('任务未在等待补充输入')
        if not inputs and not context:
            raise ValueError('续跑必须提供输入或上下文')
        original = self.pending[task_id]
        task = replace(original, task_id=f'coder-{uuid.uuid4().hex[:12]}', parent_id=task_id,
                       # 同一工作区保留先前产物，只导入新资料，避免覆盖已完成代码。
                       inputs=dict(inputs), context=[*original.context, *(context or [])])
        result = self.dispatch(task, max_rounds=max_rounds)
        del self.pending[task_id]
        return result

    def cancel(self) -> None:
        self.coder.cancel_task()
