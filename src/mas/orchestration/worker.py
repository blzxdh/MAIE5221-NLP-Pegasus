"""为 CAMEL 实际借出的 worker 实例绑定子任务身份。"""
from __future__ import annotations

import json

from camel.societies.workforce import Workforce
from camel.societies.workforce.single_agent_worker import SingleAgentWorker

from ..core.task_context import TaskIdentity, worker_task


class TaskAwareWorker(SingleAgentWorker):
    async def _process_task(self, task, dependencies, stream_callback=None):
        identity = TaskIdentity(task.id, task.parent.id if task.parent else None, task.content)
        token = worker_task.set(identity)
        try:
            return await super()._process_task(task, dependencies, stream_callback)
        finally:
            worker_task.reset(token)

    async def _get_worker_agent(self):
        agent = await super()._get_worker_agent()
        identity = worker_task.get()
        if identity is not None:
            agent.current_task_id = identity.task_id
            agent.current_parent_id = identity.parent_id
        return agent

    async def _return_worker_agent(self, agent):
        # 先清理身份再归还池，下一次借用从新任务绑定。
        agent.current_task_id = None
        agent.current_parent_id = None
        await super()._return_worker_agent(agent)


class TaskAwareWorkforce(Workforce):
    def _analyze_task(self, task, *, for_failure, error_message=None):
        if not for_failure:
            from ..agents.searcher import _successful
            from .chat import format_result_text

            try:
                result = json.loads(task.result or '')
            except (TypeError, ValueError):
                result = None
            if isinstance(result, dict) and _successful(result):
                # The judge receives the findings and source links. Raw page
                # bodies stay in the original Task for dependency handoffs.
                task = task.model_copy(update={'result': format_result_text(task.result)})
        return super()._analyze_task(task, for_failure=for_failure, error_message=error_message)

    def add_single_agent_worker(self, *args, **kwargs):
        result = super().add_single_agent_worker(*args, **kwargs)
        # CAMEL 0.2.90 在此方法中固定构造 SingleAgentWorker。
        # 子类没有额外实例状态，保留刚创建的节点、池和通道，仅扩展任务钩子。
        self._children[-1].__class__ = TaskAwareWorker
        return result
