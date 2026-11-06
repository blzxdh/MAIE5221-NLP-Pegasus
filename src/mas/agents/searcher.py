"""Agent2 Searcher。负责人：C    类别：[改CAMEL]（继承 MasAgent）"""
from __future__ import annotations

import re

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..tools.search_tools import SearchTools

SYSTEM = (
    "你是 Searcher，负责联网检索并把结果整理成可直接使用的短摘要。\n"
    "规则：\n"
    "1. 无论任务要求什么输出格式，都必须先调用 web_search 检索；需要正文细节时再用 fetch_page 打开最相关的 1–2 个链接。\n"
    "2. 不要凭记忆直接回答，也不要把没有被工具返回过的链接写进答案。\n"
    "3. 每条结论后面都要附来源 URL；没有来源的说法不要写。\n"
    "4. 检索不到或抓取失败时如实说明，不要用猜测补齐内容。\n"
    "5. 工具返回以 ERROR: 开头表示失败，应报告失败原因，不要把它说成成功。\n"
    "6. 输出用简洁的中文短段落或列表，附上来源列表，便于 Planner 直接转交给 Filer 写成 .md。"
)

#: Workforce 会用「只返回 JSON」的包装消息，模型容易直接作答，这里补一句强制要求
NUDGE = (
    "\n\n[执行要求] 本任务必须先调用 web_search 检索（需要正文再调用 fetch_page），"
    "每条结论都要有工具返回过的来源 URL；不要凭记忆直接回答。"
)

_URL_RE = re.compile(r"https?://\S+")

#: 明确说明“没有结果 / 抓不到”，这类回答即使没有 URL 也算成功
_NO_RESULT_MARKERS = ("未找到", "没有找到", "检索不到", "没有可用", "无法访问", "抓取失败", "搜索失败")

#: 任务文本里出现这些词，说明它要求联网检索
_SEARCH_INTENT = re.compile(
    r"(搜索|检索|查找|查询|搜一下|最新|search|look up|find|google)",
    re.IGNORECASE,
)

_SEARCH_TOOLS = frozenset(SearchTools.TOOL_METHODS)


class SearcherAgent(MasAgent):
    """检索 agent 的成败判定：要有真实的检索调用和来源，不能凭记忆作答。"""

    def _before(self, input_message):
        self._request_text = (
            input_message if isinstance(input_message, str) else getattr(input_message, "content", "")
        ) or ""
        ep, message = super()._before(input_message)
        body = message if isinstance(message, str) else message.content
        message = (
            f"{body}{NUDGE}"
            if isinstance(message, str)
            else message.create_new_instance(f"{body}{NUDGE}")
        )
        return ep, message

    def judge_success(self, response, exc):
        success, result, error = super().judge_success(response, exc)
        if not success:
            return success, result, error
        text = result or ""
        if "ERROR:" in text:
            return False, text, "工具执行失败（回答中出现 ERROR）"
        used = self._used_search_tools(response)
        if not used:
            if self._looks_like_search_task():
                return False, text, "任务要求检索，但本轮没有调用 web_search / fetch_page"
            if _URL_RE.search(text):
                return False, text, "回答给出了来源 URL，但没有调用检索工具"
        if not _URL_RE.search(text) and not any(m in text for m in _NO_RESULT_MARKERS):
            return False, text, "回答缺少来源 URL"
        return True, text, None

    @staticmethod
    def _used_search_tools(response) -> set[str]:
        calls = (getattr(response, "info", None) or {}).get("tool_calls", []) or []
        return {getattr(call, "tool_name", "") for call in calls} & _SEARCH_TOOLS

    def _looks_like_search_task(self) -> bool:
        return bool(_SEARCH_INTENT.search(getattr(self, "_request_text", "") or ""))


def build_searcher(rt: AgentRuntime, model=None) -> MasAgent:
    return SearcherAgent(rt, SYSTEM, tools=SearchTools(rt).get_tools(), model=model)
