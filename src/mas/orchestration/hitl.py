"""Human-in-the-Loop：询问人类、危险操作审批。

负责人：B    类别：[直接用] + [自研]
参考：
    - CAMEL camel/toolkits/human_toolkit.py 的 HumanToolkit
      （ask_human_via_console / send_message_to_user）——作为工具直接给 agent 用
    - CAMEL TerminalToolkit.shell_ask_user_for_help
自研部分：何时触发询问（歧义检测、危险操作）；console_approval 会作为
          Policy.approval_fn 传给 A 的沙箱
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..sandbox.policy import Action


class Clarification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str | None = Field(min_length=1, max_length=800)


def human_tools() -> list:
    """[直接用] 给 agent 挂载的"问人"工具。"""
    from camel.toolkits import HumanToolkit

    return HumanToolkit().get_tools()


def console_approval(action: Action) -> bool:
    """危险操作审批（CLI 版本）。传给 AgentRuntime(approval_fn=console_approval)。"""
    ans = input(f"\n[审批] {action.agent_id} 请求执行 {action.kind}：{action.detail}\n允许吗？[y/N] ")
    return ans.strip().lower() in {"y", "yes"}


def needs_clarification(task: str, model=None) -> str | None:
    """Only stop before execution when one missing decision changes the result."""
    if model is None:
        return None
    from camel.agents import ChatAgent
    from camel.types import ModelType

    if getattr(model, "model_type", None) == ModelType.STUB:
        return None
    agent = ChatAgent(system_message=(
        'Check the user request for missing information that materially changes the deliverable. '
        'Ask one concise question in the user language, combining related inputs if needed. '
        'For a proposed personal allocation, missing investment horizon, risk tolerance, or objective can be material. '
        'For ordinary implementation and editorial choices, choose reasonable defaults. '
        'When the requester delegates a decision to the team, do not ask about that decision. '
        'In a follow-up that refers to an earlier deliverable, the team still has that deliverable. '
        'If a human clarification in this message already supplies the missing inputs, proceed. '
        'Tool approvals happen separately. Return only JSON: {"question": null} or {"question":"..."}.'
    ), model=model, max_iteration=1)
    for attempt in range(2):
        response = agent.step(task, response_format=Clarification)
        message = response.msgs[0] if response.msgs else None
        parsed = getattr(message, "parsed", None)
        raw = message.content.strip() if message else ""
        if raw.startswith("```json\n") and raw.endswith("```"):
            raw = raw[8:-3].strip()
        try:
            value = parsed if isinstance(parsed, Clarification) else Clarification.model_validate_json(raw)
        except ValidationError:
            if attempt == 1:
                raise ValueError("澄清结果格式无效") from None
            agent.reset()
        else:
            return value.question.strip() if value.question else None
