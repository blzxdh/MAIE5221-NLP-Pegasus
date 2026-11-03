"""Planner（Agent1）：基于 CAMEL Workforce 的任务拆解、分配与失败恢复。

负责人：B    类别：[改CAMEL]
参考：
    - CAMEL camel/societies/workforce/workforce.py 的 Workforce
      （_decompose_task、coordinator / task agent、pause / resume、get_workforce_kpis）
    - CAMEL camel/societies/workforce/utils.py 的 RecoveryStrategy / FailureHandlingConfig
注意：
    - share_memory=False，保证 worker 之间记忆隔离
    - coordinator / task / default_model 都必须显式传入 DeepSeek 模型，否则会默认使用 OpenAI
"""
from __future__ import annotations

from camel.agents import ChatAgent
from camel.societies.workforce import Workforce
from camel.societies.workforce.utils import FailureHandlingConfig, RecoveryStrategy
from camel.tasks import Task

from ..llm import create_model
from . import prompts


def build_workforce(workers: dict, model=None, *, task_timeout_seconds: float = 600.0) -> Workforce:
    """workers: {agent_id: MasAgent}，描述取自 configs/agents.yaml。

    TODO(B)：
      - coordinator / task agent 改为接入 planner 的 AgentRuntime，让拆解也能检索 / 积累经验
      - 根据 planner 经验库中各 agent 的成功率调整分配（可作为原创点）
    """
    model = model or create_model()
    coordinator = ChatAgent(system_message=prompts.COORDINATOR_SYSTEM, model=model,
                            agent_id="planner-coordinator")
    task_agent = ChatAgent(system_message=prompts.TASK_AGENT_SYSTEM, model=model,
                           agent_id="planner-task")
    wf = Workforce(
        "MAIE5221 Multi-Agent System",
        coordinator_agent=coordinator,
        task_agent=task_agent,
        default_model=model,
        share_memory=False,
        task_timeout_seconds=task_timeout_seconds,
        failure_handling_config=FailureHandlingConfig(
            max_retries=2,
            enabled_strategies=[RecoveryStrategy.RETRY, RecoveryStrategy.REPLAN,
                                RecoveryStrategy.DECOMPOSE, RecoveryStrategy.REASSIGN],
        ),
    )
    for aid, agent in workers.items():
        desc = agent.runtime.config.description if hasattr(agent, "runtime") else aid
        wf.add_single_agent_worker(f"{aid}: {desc}", worker=agent)
    return wf


def run_task(wf: Workforce, content: str, task_id: str) -> Task:
    """同步执行一个顶层任务，返回带 result / state 的 Task。"""
    return wf.process_task(Task(content=content, id=task_id))
