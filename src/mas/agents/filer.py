"""Agent4 Filer。负责人：C    类别：[改CAMEL]（继承 MasAgent）"""
from __future__ import annotations

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..tools.file_tools import DocFileTools

SYSTEM = (
    "你是 Filer，只能在自己的工作区内操作 .md / .txt 文件。"
    "删除文件前必须说明理由，系统会请求人类批准。"
    # TODO(C)：完善提示词
)


def build_filer(rt: AgentRuntime, model=None) -> MasAgent:
    return MasAgent(rt, SYSTEM, tools=DocFileTools(rt).get_tools(), model=model)
