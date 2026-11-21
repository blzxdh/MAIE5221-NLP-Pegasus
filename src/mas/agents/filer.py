"""Agent4 Filer。负责人：C    类别：[改CAMEL]（继承 MasAgent）"""
from __future__ import annotations

import re

from agent2.event_dates import dates_in

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..core.task_context import worker_task
from ..tools.file_tools import DocFileTools

SYSTEM = (
    "你是 Filer，负责本课程项目里的本地文档整理。\n"
    "规则：\n"
    "1. 只能在自己的工作区内操作 .md / .txt 文件，所有路径都用相对路径，例如 notes/plan.md。\n"
    "2. 凡是涉及写文件，必须真正调用 write_file / edit_file / delete_file，再用 list_files 或 read_file 核对；"
    "读取或列目录任务应调用 read_file / list_files 核对实际内容。\n"
    "3. 典型流程：read_file（如需了解原文）→ write_file/edit_file → list_files 或 read_file 核对 → 用一句话汇报结果。\n"
    "4. 覆盖或编辑前先确认原文；不要凭空编造文件内容。\n"
    "5. 删除文件前先用一句话说明理由；系统会请求人类批准，被拒绝时如实告知用户，不要重复尝试。\n"
    "6. 目录整理用 make_dir 创建目录、delete_dir 删除空目录（同样需要批准）；list_files 传 recursive=true 可递归列出。\n"
    "7. 只报告真正执行成功的操作；工具返回以 ERROR: 开头表示失败，应如实说明原因。"
)

#: Workforce 会用「只返回 JSON」的包装消息，模型容易直接作答，这里补一句强制要求
NUDGE = (
    "\n\n[执行要求] 涉及文件变更时，必须调用 write_file / edit_file / delete_file 真正改动文件，"
    "并用 list_files / read_file 核对；只输出文件内容、或只声称“已创建”都不算完成。"
    "创建或删除空目录时使用 make_dir / delete_dir，写文件和建目录是各自的操作。"
    "读取或列目录任务调用 read_file / list_files，依据工具的实际结果回答。"
)

#: 这些词说明回答在声称一次文件变更，必须有对应的工具调用佐证
_CLAIM_WORDS = ("已创建", "已写入", "已覆盖", "已修改", "已更新", "已删除", "文件已保存")

#: 目录操作和文件操作分别提供证据。
_FILE_MUTATIONS = frozenset({"write_file", "edit_file", "delete_file"})
_DIR_MUTATIONS = frozenset({"make_dir", "delete_dir"})

#: 任务文本里出现这些动词，说明它要求改动文件
_WRITE_INTENT = re.compile(
    r"(创建|新建|写入|保存|覆盖|修改|编辑|删除|追加|"
    r"create|write|save|overwrite|edit|append|delete|update)",
    re.IGNORECASE,
)

#: 配合动词判断这是不是一个文件任务（避免把“解释一下这个概念”误判成写文件）
_FILE_HINTS = (".md", ".txt", "文件", "file", "notes", "path")
_DIR_HINT = re.compile(r"文件夹|目录|\b(?:director(?:y|ies)|folders?)\b", re.IGNORECASE)
_FILE_WRITE = re.compile(r"写入|保存|覆盖|编辑|追加|\b(?:write|save|overwrite|edit|append)\b")
_CLAUSE_BREAK = re.compile(r"[，,；;。\n]|然后|[并再](?=把|将|写入|保存|编辑|修改|删除|创建|新建)"
                           r"|\b(?:and then|then|and)\b", re.IGNORECASE)
_NEGATED = re.compile(r"^(?:请)?(?:不要|不必|无需|禁止|do not\b|don't\b|never\b)")


def _mutation_kinds(text: str, *, claims: bool = False) -> set[str]:
    kinds = set()
    for clause in _CLAUSE_BREAK.split(text.lower()):
        if _NEGATED.match(clause.strip()):
            continue
        if claims:
            if not any(word in clause for word in _CLAIM_WORDS):
                continue
        elif not _WRITE_INTENT.search(clause):
            continue
        has_file_hint = any(hint in clause for hint in _FILE_HINTS)
        if _FILE_WRITE.search(clause) and has_file_hint:
            kinds.add("file")
        elif _DIR_HINT.search(clause):
            kinds.add("directory")
        elif has_file_hint:
            kinds.add("file")
    return kinds


class FilerAgent(MasAgent):
    """文件 agent 的成败判定：要有真实工具证据，不能只凭模型自称完成。"""

    def _before(self, input_message):
        identity = worker_task.get()
        if identity is not None and identity.content is not None:
            self._request_text = identity.content
        else:
            self._request_text = (
                input_message if isinstance(input_message, str) else getattr(input_message, "content", "")
            ) or ""
        ep, message = super()._before(input_message)
        body = message if isinstance(message, str) else message.content
        instructions = NUDGE
        if identity and identity.event_window:
            start, end = identity.event_window
            choices = "\n".join(f"{event['title']} | {event['date']} | {event['source_url']}"
                                for event in identity.verified_events)
            instructions += (f"\n已核实事件的实际日期必须在 {start} 到 {end} 内。"
                             "每个发布渠道都应以过去时写同一个事件，并在文件中保留完整日期与核实链接。"
                             f"只能使用以下已核实事件：\n{choices}")
        message = (f"{body}{instructions}" if isinstance(message, str)
                   else message.create_new_instance(f"{body}{instructions}"))
        return ep, message

    def judge_success(self, response, exc):
        """基类负责异常 / 无响应 / 工具返回 ERROR 的客观失败，本类再补"有没有真的改文件"。

        自定义 result_validator 优先；默认至少需要真实文件工具调用。
        缺少证据且无法判断任务意图时保留未验证状态。
        """
        base_ok, result, error = super().judge_success(response, exc)
        text = result or ""
        if base_ok is not None:
            return base_ok, text, error
        if "ERROR:" in text:
            return False, text, "工具执行失败（回答中出现 ERROR）"
        tools = self.tool_results(response)
        used = {item["tool"] for item in tools}
        identity = worker_task.get()
        if identity and identity.event_window and used & {"write_file", "edit_file"}:
            documents = {item["args"].get("path") for item in tools
                         if item["tool"] in {"write_file", "edit_file"} and item["ok"] is not False}
            if not documents or not identity.verified_events:
                return False, text, "缺少经来源核实的事件日期与文稿证据"
            for path in documents:
                try:
                    document = self.runtime.workspace.read_text(path)
                except (OSError, TypeError, ValueError):
                    return False, text, "文稿无法读回核对"
                dates = dates_in(document)
                if not any(e["date"] in dates and e["source_url"] in document
                           for e in identity.verified_events):
                    return False, text, "文稿须写入已核实的完整事件日期并附原始来源链接"
        required = _mutation_kinds(getattr(self, "_request_text", ""))
        required.update(_mutation_kinds(text, claims=True))
        if "file" in required and not used.intersection(_FILE_MUTATIONS):
            return False, text, "任务要求改动文件，但本轮没有调用文件写操作工具"
        if required == {"directory"} and not used.intersection(_DIR_MUTATIONS):
            return False, text, "任务要求改动目录，但本轮没有调用目录操作工具"
        if not used.intersection(_FILE_MUTATIONS | _DIR_MUTATIONS) and any(word in text for word in _CLAIM_WORDS):
            return False, text, "声称完成了文件操作，但本轮没有调用写操作工具"
        if not used.intersection(DocFileTools.TOOL_METHODS):
            return None, text, "缺少文件工具执行证据，结果未验证"
        return True, text, None


def build_filer(rt: AgentRuntime, model=None) -> MasAgent:
    return FilerAgent(rt, f"{SYSTEM}\n\n{rt.config.prompt}".strip(), tools=DocFileTools(rt).get_tools(), model=model)
