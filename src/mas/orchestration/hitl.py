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

from ..sandbox.policy import Action


def human_tools() -> list:
    """[直接用] 给 agent 挂载的"问人"工具。"""
    from camel.toolkits import HumanToolkit

    return HumanToolkit().get_tools()


def console_approval(action: Action) -> bool:
    """危险操作审批（CLI 版本）。传给 AgentRuntime(approval_fn=console_approval)。"""
    ans = input(f"\n[审批] {action.agent_id} 请求执行 {action.kind}：{action.detail}\n允许吗？[y/N] ")
    return ans.strip().lower() in {"y", "yes"}


def needs_clarification(task: str) -> str | None:
    """判断任务是否有歧义；有则返回要问人类的问题，否则返回 None。

    TODO(B, 第 3 周)：用 LLM 判断（缺少关键参数、多种理解等），并在报告中给出触发示例
    """
    return None
