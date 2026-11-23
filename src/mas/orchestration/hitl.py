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
    question: str | None = Field(
        min_length=1, max_length=800,
        description="One question for an essential missing user input or required user decision; null to start work.",
    )


def human_tools() -> list:
    """[直接用] 给 agent 挂载的"问人"工具。"""
    from camel.toolkits import HumanToolkit

    return HumanToolkit().get_tools()


def console_approval(action: Action) -> bool:
    """危险操作审批（CLI 版本）。传给 AgentRuntime(approval_fn=console_approval)。"""
    ans = input(f"\n[审批] {action.agent_id} 请求执行 {action.kind}：{action.detail}\n允许吗？[y/N] ")
    return ans.strip().lower() in {"y", "yes"}


def needs_clarification(task: str, model=None) -> str | None:
    """Stop before execution only when an essential input must come from the user."""
    if model is None:
        return None
    from camel.agents import ChatAgent
    from camel.types import ModelType

    if getattr(model, "model_type", None) == ModelType.STUB:
        return None
    agent = ChatAgent(system_message=(
        'Decide whether the team can start executing the current request. Default to starting work. '
        'Ask only if an essential input cannot be inferred or found by the team, '
        'or if the user explicitly requires their decision before work starts. '
        'Use details the user has already provided, including a named audience of multiple groups. '
        'An instruction to choose, find, or recommend something delegates that decision. '
        'An invitation such as "you can discuss it with me" or "可以和我讨论" is optional. '
        'It does not revoke that delegation or require a reply before starting. '
        'Example: "Choose a recent campus event for students and faculty. You can discuss it with me." '
        'The team should choose the event and write for both groups. Return {"question": null}. '
        'Example: "Summarize the attached transcript" with no transcript available. Ask for the transcript. '
        'For a proposed personal allocation, missing investment horizon, risk tolerance, or objective can be material. '
        'Choose reasonable defaults for ordinary implementation and editorial details. '
        'In a follow-up that refers to an earlier deliverable, the team still has that deliverable. '
        'If a human clarification in this message already supplies the missing inputs, proceed. '
        'Tool approvals happen separately. If blocked, ask one concise question in the user language. '
        'Return only JSON: {"question": null} or {"question":"..."}.'
    ), model=model, max_iteration=1)
    for attempt in range(2):
        response = agent.step(task, response_format=Clarification)
        message = response.msgs[0] if response.msgs else None
        parsed = getattr(message, "parsed", None)
        raw = message.content.strip() if message else ""
        import re
        fenced = re.search(r"```(?:json)?\s*\r?\n(.*?)\r?\n```", raw, re.DOTALL | re.IGNORECASE)
        if fenced:
            raw = fenced.group(1).strip()
        try:
            value = parsed if isinstance(parsed, Clarification) else Clarification.model_validate_json(raw)
        except ValidationError:
            if attempt == 1:
                raise ValueError("澄清结果格式无效") from None
            agent.reset()
        else:
            return value.question.strip() if value.question else None
