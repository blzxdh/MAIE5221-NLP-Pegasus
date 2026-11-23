"""Turn explicit task constraints into checks independent of model status text."""
import re
from datetime import date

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
_FACT_CHECK = re.compile(r'\bfact[- ]check(?:ing)?\b|\binvestigate the following claim\b|事实核查|核查.{0,30}(?:说法|主张)', re.I)
_FILE_NAME = re.compile(
    r'(?<![\w./-])(?:\./)?([\w-][\w./-]*\.(?:md|txt|html|csv|json|py|js|css|ya?ml|toml))(?![\w/-])',
    re.IGNORECASE,
)
_OUTPUT_ACTION = re.compile(
    r'\b(?:write|save|create|generate|export|produce|deliver|update|revise|edit|append|overwrite)\b'
    r'|(?:写入|写成|整理成|保存(?:为|到|至)?|生成|创建|新建|交付|输出|导出|改写|修订|更新|编辑|覆盖|追加|修改)',
    re.IGNORECASE,
)
_READ_ACTION = re.compile(r'\b(?:read|review|check|verify|using|from|based on)\b|读取|回读|审阅|核验|依据|参考|根据',
                          re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:do not|don't|never|without)\s*$|(?:不要|无需|不必|禁止|不能)\s*$", re.IGNORECASE)
_CLAUSE = re.compile(r'[\n。；;!?]|\.(?=\s)|\b(?:and\s+)?then\b|(?:然后|再)(?=读取|检查|核对|验证)', re.IGNORECASE)
_FILE_EXAMPLE = re.compile(r'[(（]\s*(?:e\.g\.|for example\b|例如|比如|如)[^()（）]*[)）]', re.IGNORECASE)


def current_request(content: str, *, include_clarification: bool = False) -> str:
    current = content.split(_REQUEST, 1)[-1]
    return current if include_clarification else current.split(_CLARIFICATION, 1)[0]


def implementation_task(content: str) -> bool:
    first = content.split('\n', 1)[0][:260]
    label = _LABEL.match(first)
    if label:
        return label[1].lower() == 'implementation'
    return not _VERIFY.search(first) and bool(_IMPLEMENT.search(first))


def fact_check_task(content: str) -> bool:
    return bool(_FACT_CHECK.search(content))


def file_names(content: str) -> tuple[str, ...]:
    """Recognize explicitly named relative text deliverables and inputs."""
    return tuple(dict.fromkeys(m[1] for m in _FILE_NAME.finditer(content)
                               if '..' not in m[1].split('/') and '//' not in m[1]))


def requested_outputs(content: str) -> set[str]:
    """Extract named output paths from explicit write instructions."""
    outputs = set()
    instructions = _FILE_EXAMPLE.sub('', re.sub(r'```[^\n]*\n.*?```', '', content, flags=re.S))
    for clause in _CLAUSE.split(instructions):
        for action in _OUTPUT_ACTION.finditer(clause):
            if _NEGATED.search(clause[:action.start()]):
                continue
            target = clause[action.end():]
            # “Write a summary based on input.md and save it as output.md.”
            # A later save instruction is independently checked.
            target = _READ_ACTION.split(target, maxsplit=1)[0]
            target = re.split(r'\bfor\b|针对', target, maxsplit=1, flags=re.IGNORECASE)[0]
            outputs.update(file_names(target))
    return outputs


def task_tree(task):
    yield task
    for subtask in getattr(task, 'subtasks', ()):
        yield from task_tree(subtask)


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
