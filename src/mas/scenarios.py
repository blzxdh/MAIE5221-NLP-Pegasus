"""Load a course role brief into the existing team settings."""
from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from markdown_it import MarkdownIt

from .config import Settings, load_settings

_AGENT_ID = r"[a-z][a-z0-9_-]{0,39}"
_ROLE_HEADING = re.compile(rf"(.+?)\s+\(`?({_AGENT_ID})`?\)\s*")
_ROSTER_ROW = re.compile(rf"^[ \t]*\|[ \t]*`({_AGENT_ID})`[ \t]*\|[ \t]*[^|\r\n]+\|", re.M)
_COORDINATOR = re.compile(
    r"\b(?:(?:team|project|technical|product) lead|(?:product|project|program|fund|general) manager"
    r"|planner|coordinator|editor in chief|chief editor|chief \w+ officer|director|supervisor|chair)\b"
    r"|主编|协调[员者]|(?:技术|项目|产品|团队)负责人|总监|主管",
    re.I,
)
_COORDINATION_DUTY = re.compile(
    r"\b(?:coordinate|coordinating|lead|leading|oversee|overseeing|orchestrat(?:e|ing))\s+(?:the\s+)?(?:team|work|project|group|delivery)\b"
    r"|协调团队|安排分工|统筹负责",
    re.I,
)
_CODING = re.compile(
    r"\b(?:dev|developer|programmer|coder|software engineer|backend|frontend|full[- ]?stack|test engineer|tester|qa|release(?: manager)?)\b"
    r"|开发[员者]|程序员|工程师|测试工程师|发布经理|代码[员师]",
    re.I,
)
_CODING_DUTY = re.compile(
    r"\b(?:write|implement|test|develop|build|writing|testing)\s+(?:software|code|python|scripts?|applications?)\b|编写代码|实现软件",
    re.I,
)
_RESEARCH = re.compile(
    r"\b(?:reporter|fact checker|searcher|research(?:er)?|analyst|investigator)\b|记者|核查员|研究员|分析师|调研[员师]",
    re.I,
)
_RESEARCH_DUTY = re.compile(
    r"\b(?:research(?:ing)?|investigat(?:e|ing)|gather(?:ing)?\s+(?:information|evidence|data|facts)|fact[- ]?check(?:ing)?)\b"
    r"|检索|调研|搜集(?:资料|证据|信息)|事实核查",
    re.I,
)
_ASSESSMENT = re.compile(
    r"\b(?:risk|compliance|audit|policy|quality) (?:manager|assessor|reviewer|officer|specialist)\b|风险(?:经理|管理人员|评估师)|合规(?:专员|经理)",
    re.IGNORECASE,
)
_MARKETING = re.compile(
    r"\b(?:marketing|communications?|presentation|visual|designer)\b|营销|市场专员|传播|演示文稿|设计师",
    re.I,
)


def _read_roles(text: str) -> dict[str, tuple[str, str]]:
    tokens = MarkdownIt("commonmark").parse(text)
    headings = [index for index, token in enumerate(tokens) if token.type == "heading_open"]
    lines = text.splitlines()
    roles = {}
    for start, end in zip(headings, [*headings[1:], len(tokens)]):
        if tokens[start].tag == "h1":
            continue
        match = _ROLE_HEADING.fullmatch(tokens[start + 1].content.strip())
        if not match:
            continue
        name, agent_id = match.groups()
        if agent_id in roles:
            raise ValueError(f"角色 ID 重复：{agent_id}")
        body = tokens[start + 3:end]
        if body and body[0].type == "fence":
            prompt = body[0].content.strip()
        else:
            last_line = tokens[end].map[0] if end < len(tokens) else len(lines)
            prompt = "\n".join(lines[tokens[start].map[1]:last_line]).strip()
        if not prompt:
            raise ValueError(f"角色 {agent_id} 缺少职责说明")
        roles[agent_id] = (name.strip(), prompt)

    if not roles:
        raise ValueError("请传入角色说明文件。每个角色应有“## 角色名 (agent_id)”和职责说明。")
    missing = set(_ROSTER_ROW.findall(text)) - roles.keys()
    if missing:
        raise ValueError(f"角色表中的成员缺少职责段落：{', '.join(sorted(missing))}")
    return roles


def load_scenario(path: Path, *, allow_search: bool = False, search_provider: str | None = None) -> Settings:
    """Infer tool profiles from the roster, keeping names and role prompts intact."""
    roles = _read_roles(path.read_text(encoding="utf-8-sig"))
    identity = {agent_id: re.sub(r"[_-]+", " ", f"{agent_id} {name}")
                for agent_id, (name, _) in roles.items()}
    if len(roles) < 2:
        raise ValueError("角色说明需要至少两位成员（一位协调者和至少一位执行角色）。")
    leaders = [agent_id for agent_id, title in identity.items()
               if agent_id == "lead" or _COORDINATOR.search(title)]
    if not leaders:
        leaders = [agent_id for agent_id, (_, prompt) in roles.items() if _COORDINATION_DUTY.search(prompt)]
    if not leaders:
        # Fall back to the first role in the roster for unseen domain teams.
        leaders = [next(iter(roles))]
    elif len(leaders) > 1:
        leaders = [leaders[0]]

    defaults = load_settings()
    allow_search = allow_search or search_provider is not None
    if allow_search:
        defaults.sandbox["retrieval_provider"] = search_provider or "deepseek"
    agents = {}
    has_assessment = any(_ASSESSMENT.search(title) for title in identity.values())
    for agent_id, (name, prompt) in roles.items():
        title = identity[agent_id]
        research = bool(_RESEARCH.search(title) or (not _CODING.search(title) and not _ASSESSMENT.search(title) and _RESEARCH_DUTY.search(prompt)))
        options = {}
        if agent_id == leaders[0]:
            kind = "planner"
        elif _CODING.search(title) or _CODING_DUTY.search(prompt):
            kind = "coder"
        elif _ASSESSMENT.search(title):
            kind = "filer"
            options["workflow_stage"] = "assessment"
        elif research:
            kind = "searcher" if allow_search else "filer"
            if has_assessment:
                options["workflow_stage"] = "research"
        elif _MARKETING.search(title):
            kind = "coder"
            options.update(required_tools=[], artifact_formats=[".md", ".txt", ".html"])
            if has_assessment:
                options["workflow_stage"] = "delivery"
        else:
            kind = "filer"
        profile = defaults.agents[kind]
        description = f"{name}. {profile.description}"
        if kind == "filer" and research:
            description = f"{name}. Analyze and verify the supplied materials and record findings in text files."
        if options.get("workflow_stage") == "assessment":
            description = f"{name}. Assess options and risks using upstream evidence. Save the analysis as Markdown."
        if options.get("artifact_formats"):
            description = f"{name}. Prepare audience-facing materials and save the requested deliverable."
        agents[agent_id] = replace(profile, agent_id=agent_id, role=name,
                                   description=description, prompt=prompt,
                                   network=kind == "searcher", secrets=[], **options)
    if not allow_search and any(_RESEARCH.search(title) for title in identity.values()):
        defaults.sandbox["research_uses_supplied_materials"] = True
    return Settings(agents, defaults.sandbox, defaults.memory)
