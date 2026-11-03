"""私聊 / 群聊路由。

负责人：B    类别：[自研]
参考：CAMEL camel/toolkits/message_agent_toolkit.py 的 AgentCommunicationToolkit
      （register_agent / send_message / broadcast_message / get_message_history，只覆盖 agent 之间）
自研部分：把人类也作为参与者；"@agent 内容"为私聊，不带 @ 为群聊（交给 planner）
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_MENTION = re.compile(r"@(\w+)")


@dataclass
class ParsedMessage:
    targets: list[str]      # 为空表示群聊
    body: str

    @property
    def is_group(self) -> bool:
        return not self.targets


def parse_message(text: str, known_agents: tuple[str, ...]) -> ParsedMessage:
    targets = [m for m in _MENTION.findall(text) if m in known_agents]
    body = _MENTION.sub(lambda m: "" if m.group(1) in known_agents else m.group(0), text).strip()
    return ParsedMessage(targets=list(dict.fromkeys(targets)), body=body)


class ChatRouter:
    """TODO(B, 第 2 周)：
      - 私聊：直接调用目标 agent.step(body)，结果回显给人类
      - 群聊：交给 Workforce 处理（planner.run_task）
      - 保存群聊记录到 data/runs/<run_id>/chat.jsonl
      - agent 之间互相派活：给 worker 挂 AgentCommunicationToolkit
    """

    def __init__(self, agents: dict, workforce=None):
        self.agents = agents
        self.workforce = workforce

    def handle(self, text: str) -> str:
        raise NotImplementedError
