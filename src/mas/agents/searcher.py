"""Agent2 Searcher。负责人：C    类别：[改CAMEL]（继承 MasAgent）"""
from __future__ import annotations

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..tools.search_tools import SearchTools

SYSTEM = (
    "你是 Searcher，负责联网检索信息。回答必须附上来源 URL；"
    "检索不到时如实说明，不要编造。"
    # TODO(C)：完善提示词；说明何时使用 fetch_page 阅读全文
)


def build_searcher(rt: AgentRuntime, model=None) -> MasAgent:
    return MasAgent(rt, SYSTEM, tools=SearchTools(rt).get_tools(), model=model)
