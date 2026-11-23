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

import re
from datetime import date

from camel.agents import ChatAgent
from camel.societies.workforce import Workforce
from camel.societies.workforce.utils import FailureHandlingConfig, RecoveryStrategy
from camel.tasks import Task
from camel.tasks.task import TaskState

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..llm import create_model
from . import prompts
from .acceptance import current_request, implementation_task, requested_outputs, task_tree
from .artifacts import task_deliveries
from .assignments import InvalidPlan
from .coder_handoff import PlannerCoder as PlannerCoder
from .hitl import needs_clarification
from .worker import TaskAwareWorkforce


class PlannerMemoryAgent(MasAgent):
    """规划阶段的验收只检查请求的结构，不将它当作总任务完成率。"""

    def _before(self, input_message):
        from camel.societies.workforce import utils
        text = input_message if isinstance(input_message, str) else input_message.content
        match = re.search(r"conforms to the (TaskAssignResult|TaskAnalysisResult|WorkerConf) schema\.", text)
        self._phase_schema = getattr(utils, match[1]) if match else None
        return super()._before(input_message)

    def judge_success(self, response, exc):
        success, content, error = super().judge_success(response, exc)
        if exc is not None or response is None or response.terminated:
            return success, content, error
        schema = getattr(self, "_active_response_format", None) or getattr(self, "_phase_schema", None)
        from camel.societies.workforce.utils import TaskResult
        if schema is None or schema is TaskResult or not hasattr(schema, "model_validate_json"):
            return success, content, error
        try:
            raw = content.strip()
            fenced = re.search(r"```(?:json)?\s*\r?\n(.*?)\r?\n```", raw, re.DOTALL | re.IGNORECASE)
            if fenced:
                raw = fenced.group(1).strip()
            parsed = schema.model_validate_json(raw)
            if hasattr(parsed, "assignments") and not parsed.assignments:
                raise ValueError("分配列表为空")
        except Exception:
            return False, content, "规划输出未通过结构验收"
        return True, content, None


def build_workforce(workers: dict, model=None, *, task_timeout_seconds: float = 600.0,
                    planner_runtime: AgentRuntime | None = None, callbacks=None) -> Workforce:
    """workers: {agent_id: MasAgent}，描述取自 configs/agents.yaml。

    TODO(B)：
      - 根据 planner 经验库中各 agent 的成功率调整分配（可作为原创点）
    """
    model = model or create_model()
    configured_team = bool(planner_runtime and planner_runtime.config.prompt)
    configs = {aid: worker.runtime.config for aid, worker in workers.items() if isinstance(worker, MasAgent)}
    roster = "\n".join(
        f"{aid}: {config.role} ({config.kind}). "
        + (f"Stage: [{config.workflow_stage}]. " if config.workflow_stage else "")
        + f"{config.description}\n{config.prompt}"
        for aid, config in configs.items()
    )
    role = planner_runtime.config.prompt if planner_runtime else ""
    team_context = (f"\n{role}\nWorker roster:\n{roster}\nCurrent date: {date.today().isoformat()}. "
                    "Include the date in delegated time-sensitive research tasks.") if roster else ""
    if any(config.workflow_stage for config in configs.values()):
        team_context += prompts.RESEARCH_ASSESSMENT_WORKFLOW
    coordinator = ChatAgent(system_message=prompts.COORDINATOR_SYSTEM + team_context, model=model,
                            agent_id="planner-coordinator")
    task_agent = ChatAgent(system_message=prompts.TASK_AGENT_SYSTEM + team_context, model=model,
                           agent_id="planner-task")
    wf = TaskAwareWorkforce(
        "MAIE5221 Multi-Agent System",
        coordinator_agent=coordinator,
        task_agent=task_agent,
        default_model=model,
        share_memory=False,
        task_timeout_seconds=task_timeout_seconds,
        graceful_shutdown_timeout=0,
        callbacks=callbacks,
        failure_handling_config=FailureHandlingConfig(
            max_retries=2,
            enabled_strategies=[RecoveryStrategy.RETRY, RecoveryStrategy.REPLAN,
                                RecoveryStrategy.DECOMPOSE, RecoveryStrategy.REASSIGN],
        ),
    )
    wf.clarification_model = model if configured_team else None
    if planner_runtime is None:
        first_runtime = next((getattr(worker, "runtime", None) for worker in workers.values()), None)
        planner_runtime = AgentRuntime(
            "planner", data_root=first_runtime.memory.dir.parent.parent if first_runtime else None,
            settings=first_runtime.settings if first_runtime else None,
        )
    # CAMEL 构造器会把传入的 agent 重建成普通 ChatAgent。构造后再包装，
    # 保留其追加的规划指令与工具，确保记忆钩子实际存在于最终使用的对象上。
    for attribute, chat_key in (("coordinator_agent", "coordinator"), ("task_agent", "tasks")):
        original = getattr(wf, attribute)
        wrapped = PlannerMemoryAgent(
            planner_runtime, original.system_message.content, model=original.model_backend.models,
            tools=list(original._internal_tools.values()), chat_key=chat_key,
            max_iteration=original.max_iteration, stop_event=original.stop_event,
            pause_event=original.pause_event,
        )
        setattr(wf, attribute, wrapped)
    for aid, agent in workers.items():
        if isinstance(agent, MasAgent):
            agent.enforce_worker_result = True
        desc = agent.runtime.config.description if hasattr(agent, "runtime") else aid
        wf.add_single_agent_worker(f"{aid}: {desc}", worker=agent)
    return wf


def run_task(wf: Workforce, content: str, task_id: str) -> Task:
    """同步执行一个顶层任务，返回带 result / state 的 Task。"""
    clarified = "\n\n[澄清问题]\n" in content and "\n\n[用户补充]\n" in content
    question = None if clarified else needs_clarification(content, getattr(wf, "clarification_model", None))
    if question:
        return Task(content=content, id=task_id, state=TaskState.OPEN, result=question,
                    additional_info={"status": "needs_input"})
    planners = [agent for agent in (wf.coordinator_agent, wf.task_agent) if isinstance(agent, MasAgent)]
    previous = [(agent, agent.current_task_id, agent.current_parent_id) for agent in planners]
    try:
        for agent in planners:
            agent.current_task_id, agent.current_parent_id = task_id, None
        try:
            task = wf.process_task(Task(content=content, id=task_id))
        except InvalidPlan as error:
            return Task(content=content, id=task_id, state=TaskState.FAILED, result=str(error))
        for sub in task_tree(task):
            outcome = (sub.additional_info or {}).get("coder_result", {})
            handoff = outcome.get("handoff") or {}
            if outcome.get("status") == "needs_input" and handoff.get("target") == "human":
                if clarified:
                    task.state = TaskState.FAILED
                    task.result = "补充后仍缺少必要信息：" + (handoff.get("needed_input") or handoff.get("reason") or "请重新提交完整要求。")
                    break
                task.state = TaskState.OPEN
                task.result = handoff.get("needed_input") or handoff.get("reason") or "请补充任务所需信息。"
                task.additional_info = dict(task.additional_info or {}, status="needs_input")
                break
        if (isinstance(wf, TaskAwareWorkforce) and task.state == TaskState.DONE
                and implementation_task(current_request(content))):
            pending = [task]
            while pending:
                candidate = pending.pop()
                if candidate.state == TaskState.DONE and (candidate.additional_info or {}).get('feature_verified'):
                    break
                pending.extend(candidate.subtasks)
            else:
                task.state = TaskState.FAILED
                task.result = "未验证新功能：没有交付同时具有源码变更和通过测试的实现子任务。\n" + (task.result or "")
        if isinstance(wf, TaskAwareWorkforce) and task.state == TaskState.DONE:
            req_text = current_request(content, include_clarification=True)
            required = requested_outputs(req_text)
            delivered_paths = {record['path'] for _, record, _ in task_deliveries(
                task, getattr(wf, 'artifact_workers', {}))}
            if required:
                missing = sorted(required - delivered_paths)
                if missing:
                    task.state = TaskState.FAILED
                    task.result = "缺少本轮指定交付文件：" + "、".join(missing) + "\n" + (task.result or "")
            elif (re.search(r"\bHTML\b|网页(?:版)?(?:幻灯片|演示)", req_text, re.I)
                  and any(".html" in rt.config.artifact_formats
                          for rt in getattr(wf, 'artifact_workers', {}).values())
                  and not any(p.lower().endswith(".html") for p in delivered_paths)):
                task.state = TaskState.FAILED
                task.result = "缺少本轮要求的 HTML 交付文件。\n" + (task.result or "")
        if isinstance(wf, TaskAwareWorkforce) and task.state == TaskState.FAILED:
            gaps = [sub for sub in task.subtasks if (sub.additional_info or {}).get('research_gap')]
            gap_ids = {sub.id for sub in gaps}
            delivery = list(task_deliveries(task, getattr(wf, 'artifact_workers', {}))) if gaps else []
            required = requested_outputs(current_request(content, include_clarification=True))
            if delivery and all(sub.state == TaskState.DONE or sub.id in gap_ids for sub in task.subtasks) and required <= {
                record['path'] for _, record, _ in delivery
            }:
                task.additional_info = dict(task.additional_info or {}, status="partial")
                missing_evidence = "、".join(sub.content.splitlines()[0][:120] for sub in gaps)
                task.result = f"已基于可核实证据生成部分交付。仍缺少证据：{missing_evidence}\n\n{task.result or ''}"
        return task
    finally:
        for agent, old_task, old_parent in previous:
            agent.current_task_id, agent.current_parent_id = old_task, old_parent
