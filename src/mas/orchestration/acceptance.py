"""Turn explicit task constraints into checks independent of model status text."""
from datetime import date
import re

_REQUEST = '\n\n[当前请求]\n'
_CLARIFICATION = '\n\n[澄清问题]\n'
_LABEL = re.compile(r'^\s*\[(implementation|verification|release)\]', re.I)
_IMPLEMENT = re.compile(
    r'\b(?:implement|extend|build|develop|fix|add)\b.{0,75}'
    r'\b(?:feature|software|application|app|system|dashboard|script|bug|code|support|functionality)\b'
    r'|(?:新增|实现|开发|构建|扩展|修复|补齐).{0,40}(?:功能|代码|应用|系统|模块|脚本|缺陷|仪表盘)', re.I,
)
_VERIFY = re.compile(r'\b(?:QA|test engineer|release manager)\b|测试工程师|发布经理|独立验收', re.I)
_RECENT = re.compile(
    r'\b(?:recent|latest)\s+(?:[\w-]+\s+){0,5}(?:event|development|announcement)s?\b'
    r'|\b(?:past|last)\s+(?:twelve|12)\s+months\b|(?:近期|最近|过去\s*(?:12|十二)\s*个月内?).{0,30}(?:活动|事件|发布|新闻)', re.I,
)


def current_request(content: str, *, include_clarification: bool = False) -> str:
    current = content.split(_REQUEST, 1)[-1]
    return current if include_clarification else current.split(_CLARIFICATION, 1)[0]


def implementation_task(content: str) -> bool:
    first = content.split('\n', 1)[0][:260]
    label = _LABEL.match(first)
    if label:
        return label[1].lower() == 'implementation'
    return not _VERIFY.search(first) and bool(_IMPLEMENT.search(first))


def recent_event_window(content: str, today: date | None = None) -> tuple[str, str] | None:
    if not _RECENT.search(content) or not re.search(r'\bevents?\b|活动|事件|發佈|发布|新闻|新聞', content, re.I):
        return None
    end = today or date.today()
    start = end.replace(year=end.year - 1, day=28 if (end.month, end.day) == (2, 29) else end.day)
    # Honor an explicit date interval supplied by the requester.
    match = re.search(r'(\d{4}-\d{2}-\d{2})\s*(?:to|through|–|—|至)\s*(\d{4}-\d{2}-\d{2})', content)
    if match:
        try:
            first, last = map(date.fromisoformat, match.groups())
            if first <= min(end, last):
                start, end = first, min(end, last)
        except ValueError:
            pass
    return start.isoformat(), end.isoformat()
