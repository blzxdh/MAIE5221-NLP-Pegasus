"""为 CAMEL 实际借出的 worker 实例绑定子任务身份。"""
from __future__ import annotations

from camel.societies.workforce import Workforce
from camel.societies.workforce.single_agent_worker import SingleAgentWorker

from ..core.task_context import TaskIdentity, worker_task


class TaskAwareWorker(SingleAgentWorker):
    async def _process_task(self, task, dependencies, stream_callback=None):
        identity = TaskIdentity(task.id, task.parent.id if task.parent else None)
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
    def add_single_agent_worker(self, *args, **kwargs):
        result = super().add_single_agent_worker(*args, **kwargs)
        # CAMEL 0.2.90 在此方法中固定构造 SingleAgentWorker。
        # 子类没有额外实例状态，保留刚创建的节点、池和通道，仅扩展任务钩子。
        self._children[-1].__class__ = TaskAwareWorker
        return result
