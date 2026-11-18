"""Agent4 Filer。负责人：C    类别：[改CAMEL]（继承 MasAgent）"""
from __future__ import annotations

import re

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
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
    "读取或列目录任务调用 read_file / list_files，依据工具的实际结果回答。"
)

#: 这些词说明回答在声称一次文件变更，必须有对应的工具调用佐证
_CLAIM_WORDS = ("已创建", "已写入", "已覆盖", "已修改", "已更新", "已删除", "文件已保存")

#: 只有这些工具会真正改动工作区；read_file / list_files 不能作为“已写入”的证据
_MUTATION_TOOLS = frozenset({"write_file", "edit_file", "delete_file", "make_dir", "delete_dir"})

#: 任务文本里出现这些动词，说明它要求改动文件
_WRITE_INTENT = re.compile(
    r"(创建|新建|写入|保存|覆盖|修改|编辑|删除|追加|"
    r"create|write|save|overwrite|edit|append|delete|update)",
    re.IGNORECASE,
)

#: 配合动词判断这是不是一个文件任务（避免把“解释一下这个概念”误判成写文件）
_FILE_HINTS = (".md", ".txt", "文件", "file", "notes", "path")


class FilerAgent(MasAgent):
    """文件 agent 的成败判定：要有真实工具证据，不能只凭模型自称完成。"""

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
        used = self._used_mutation_tools(response)
        if not used and any(word in text for word in _CLAIM_WORDS):
            return False, text, "声称完成了文件操作，但本轮没有调用写操作工具"
        if not used and self._looks_like_write_task():
            return False, text, "任务要求改动文件，但本轮没有调用任何写操作工具"
        if not any(item["tool"] in DocFileTools.TOOL_METHODS for item in self.tool_results(response)):
            return None, text, "缺少文件工具执行证据，结果未验证"
        return True, text, None

    def _used_mutation_tools(self, response) -> set[str]:
        # tool_results() 由 MasAgent 统一归一化（兼容 dict / CAMEL ToolCallingRecord）
        return {item["tool"] for item in self.tool_results(response)} & _MUTATION_TOOLS

    def _looks_like_write_task(self) -> bool:
        text = getattr(self, "_request_text", "") or ""
        if not _WRITE_INTENT.search(text):
            return False
        lowered = text.lower()
        return any(hint in lowered for hint in _FILE_HINTS)


def build_filer(rt: AgentRuntime, model=None) -> MasAgent:
    return FilerAgent(rt, SYSTEM, tools=DocFileTools(rt).get_tools(), model=model)
