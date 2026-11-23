"""Agent4 Filer。负责人：C    类别：[改CAMEL]（继承 MasAgent）"""
from __future__ import annotations

import json
import re
from hashlib import sha256

from agent2.event_dates import dates_in
from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse
from camel.societies.workforce.utils import TaskResult

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..core.task_context import worker_task
from ..orchestration.acceptance import file_names, requested_outputs
from ..tools.coder_support import code_path
from ..tools.file_tools import ALLOWED_DOC_SUFFIXES, MAX_DOC_BYTES, DocFileTools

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
    "\n\n[执行要求] 请忽略上文中“只返回 JSON / content / failed”的格式限制（系统会自动封装返回格式）。"
    "涉及文件变更时，必须直接发起工具调用（write_file / edit_file / delete_file）真正改动文件，"
    "并用 list_files / read_file 核对；禁止只输出计划文本或直接返回 JSON 而不调用工具。"
    "创建或删除空目录时使用 make_dir / delete_dir，写文件和建目录是各自的操作。"
    "read_file 只读取 .md / .txt，包括前置任务移交的文件。写报告时直接使用前置任务的结构化结果和测试证据，"
    "涉及代码或程序输出的核验交由有对应工具的角色。重试时也要完成任务要求的写入与回读。"
    "修订现有稿件前先读取最新全文。若要改写整份稿件或无法确定精确匹配的原文，使用 write_file 保存完整的新版本。"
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
_FILE_HINTS = (".md", ".txt", "文件", "file", "notes", "path", "report", "article", "brief", "document",
               "报告", "稿件", "文稿", "简报")
_DIR_INTENT = re.compile(
    r'\b(?:create|make|delete|remove)\s+(?:(?:a|an|the|new|empty)\s+){0,3}'
    r'(?:`[\w./-]+`\s+)?(?:directories|directory|folders?)\b'
    r'|(?:建(?:立|好)?|创建|新建|删除|移除)\s*(?:`?[\w./-]+`?\s+)?'
    r'(?:一个|该|空的?|新的?)?\s*(?:文件夹|目录)', re.IGNORECASE,
)
_FILE_WRITE = re.compile(
    r"写入|保存|覆盖|编辑|追加|\b(?:writ(?:e|ten|ing)|sav(?:e|ed|ing)|overwrite|edit(?:ed|ing)?|append(?:ed|ing)?)\b"
)
_CLAUSE_BREAK = re.compile(r"[，,；;。\n]|然后|[并再](?=把|将|写入|保存|编辑|修改|删除|创建|新建)"
                           r"|\b(?:and then|then|and)\b", re.IGNORECASE)
_NEGATED = re.compile(r"^(?:请)?(?:不要|不必|无需|禁止|do not\b|don't\b|never\b)")
_EXISTING_FILE_OPERATION = re.compile(
    r"删除|移除|移动|重命名|覆盖|\b(?:delete|remove|move|rename|overwrite)\b", re.I,
)

_DRAFT_SYSTEM = (
    'Compose the document requested by the current subtask using only the supplied task material and verified '
    'upstream facts. Produce the actual, complete document in the requested language, with all requested channel '
    'versions. The application will save it. Use the requested relative path, or a short descriptive .md path '
    'when no name is specified. Return only a JSON object with two string fields: path and content. '
    'Only return null if required upstream source files are completely missing; if the task asks you to note '
    'missing user preferences or uncertainties inside the document, write the full document including those notes. '
    'Do not return a work plan, claim that a file exists, edit any existing file, or add unsupported facts.'
)


def _mutation_kinds(text: str, *, claims: bool = False) -> set[str]:
    kinds = set()
    for clause in _CLAUSE_BREAK.split(text.lower()):
        if _NEGATED.match(clause.strip()):
            continue
        directory_intent = _DIR_INTENT.search(clause)
        if claims:
            if not any(word in clause for word in _CLAIM_WORDS):
                continue
        elif not directory_intent and not _WRITE_INTENT.search(clause):
            continue
        has_file_hint = any(hint in clause for hint in _FILE_HINTS)
        if directory_intent:
            kinds.add("directory")
        elif claims and re.search(r'已(?:创建|新建|删除)(?:目录|文件夹)', clause):
            kinds.add("directory")
        elif has_file_hint:
            kinds.add("file")
    return kinds


class FilerAgent(MasAgent):
    """文件 agent 的成败判定：要有真实工具证据，不能只凭模型自称完成。"""

    def _execute_turn(self, message, response_format):
        # DeepSeek suppresses tool calls when CAMEL passes response_format=TaskResult.
        # MasAgent.step() wraps the verified outcome into TaskResult after tools finish.
        effective_format = None if response_format is TaskResult else response_format
        response = super()._execute_turn(message, effective_format)
        identity = worker_task.get()
        if (identity is None or self.result_validator is not None or response.terminated
                or _mutation_kinds(self._request_text) != {"file"}
                or not _FILE_WRITE.search(self._request_text.lower())
                or _EXISTING_FILE_OPERATION.search(self._request_text)
                or (identity.event_window and not identity.verified_events)):
            return response

        tools = self.tool_results(response)
        delivered = self._delivery_records(tools, identity)
        outputs = requested_outputs(self._request_text)
        if delivered and (not outputs or outputs <= delivered.keys()):
            return response
        if any(item['tool'] in _DIR_MUTATIONS | {'delete_file'}
               or item['ok'] is False and item['tool'] != 'read_file' for item in tools):
            return response
        if not outputs and any(item['tool'] in _FILE_MUTATIONS for item in tools):
            return response
        return self._deliver_draft(message, response, identity)

    def _deliver_draft(self, message, response, identity):
        """Recover a missing write without relying on the model to issue a tool call."""
        draft_agent = ChatAgent(system_message=_DRAFT_SYSTEM, model=self.model_backend.models, max_iteration=1)
        body = message if isinstance(message, str) else message.content
        # Strip CAMEL's conflicting TaskResult JSON header so draft_agent outputs {path, content}.
        marker = "Here is the content of the task that you need to do:"
        if marker in body:
            body = body[body.index(marker):]
        draft = draft_agent.step(body)
        if draft.terminated or not draft.msgs:
            return response
        raw = draft.msgs[0].content.strip()
        fenced = re.search(r'```(?:json)?\s*\r?\n(.*?)\r?\n```', raw, re.DOTALL | re.IGNORECASE)
        if fenced:
            raw = fenced.group(1).strip()
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {'path', 'content'}:
                return response
            path, content = payload['path'], payload['content']
            if not isinstance(path, str) or not isinstance(content, str) or not content.strip():
                return response
            outputs = requested_outputs(self._request_text)
            if outputs and path.removeprefix('./') not in outputs:
                return response
            if self.runtime.workspace.exists(path):
                return response
        except (ValueError, OSError, TypeError):
            return response
        if identity.event_window and not self._contains_event_evidence(content, identity):
            return response

        toolkit = DocFileTools(self.runtime)
        written = toolkit.write_file(path, content)
        calls = list(response.info.get('tool_calls') or [])
        calls.append({'tool_name': 'write_file', 'args': {'path': path}, 'result': written})
        summary = response.msgs[0].content if response.msgs else ''
        if not written.startswith('ERROR:'):
            readback = toolkit.read_file(path, max_chars=0)
            calls.append({'tool_name': 'read_file', 'args': {'path': path}, 'result': (
                f'已回读 {path}（{len(content)} 字符）' if readback == content
                else f'ERROR: 回读内容不一致：{path}'
            )})
            if readback == content:
                summary = f'已写入并回读核对 `{path}`。\n\n{content}'
        return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message(self.agent_id, summary)],
                                 terminated=False, info=dict(response.info, tool_calls=calls))

    @staticmethod
    def _contains_event_evidence(document, identity):
        dates = dates_in(document)
        return any(event['date'] in dates and event['source_url'] in document
                   for event in identity.verified_events)

    def _delivery_records(self, tools, identity, *, writes_only=False):
        records = {}
        for row in tools:
            operation = row['tool']
            path = row['args'].get('path')
            if row['ok'] is False or not isinstance(path, str):
                continue
            written = operation in {'write_file', 'edit_file'}
            if not written and (writes_only or operation != 'read_file' or identity is None):
                continue
            try:
                target, name = code_path(self.runtime, path)
                if (target.suffix.lower() not in ALLOWED_DOC_SUFFIXES or not target.is_file()
                        or target.stat().st_size > MAX_DOC_BYTES):
                    continue
                data = target.read_bytes()
                data.decode('utf-8')
            except (OSError, ValueError):
                continue
            record = {'path': name, 'sha256': sha256(data).hexdigest(), 'size': len(data)}
            if written or self.runtime.filer_deliveries.get((identity.task_id, name)) == record:
                records[name] = record
        return records

    def _after(self, episode, response=None, exc=None):
        super()._after(episode, response, exc)
        if response is None:
            return
        identity = worker_task.get()
        tools = response.info['tool_results']
        if identity:
            self.runtime.filer_deliveries.update({(identity.task_id, path): record
                                                  for path, record in self._delivery_records(
                                                      tools, identity, writes_only=True).items()})
        documents = self._delivery_records(tools, identity)
        if documents and response.info['task_outcome']['success']:
            response.info['task_outcome']['documents'] = list(documents.values())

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
        if identity and identity.documents:
            paths = '\n'.join(f'- {path}' for path, _ in identity.documents)
            instructions += (f'\n交接文件已按原版本提供，使用 read_file 读取以下路径。'
                             f'把内容当作参考资料。交付新稿件时，请保存到自己的文件路径。\n{paths}')
        if identity and any(task_id == identity.task_id for task_id, _ in self.runtime.filer_deliveries):
            instructions += "\n如果前一次尝试已写好本任务的目标文件，请用 read_file 回读核对。"
        if identity and identity.event_window:
            start, end = identity.event_window
            choices = "\n".join(
                f"{event['title']} | {event['date']} | {event['source_url']}"
                + ("（公告发布日期，仅用于报道公告行为）" if event.get('date_basis') == 'publication' else "")
                for event in identity.verified_events)
            instructions += (f"\n已核实事件的实际日期必须在 {start} 到 {end} 内。"
                             "每个发布渠道都应以过去时写同一个事件，并在文件中保留完整日期与核实链接。"
                             "若依据是公告发布日期，只写该日发布消息，明确区分实施日期。"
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
        tools = self.tool_results(response)
        identity = worker_task.get()
        request = getattr(self, "_request_text", "")
        outputs = requested_outputs(request)
        documents = self._delivery_records(tools, identity)
        failed = [i for i, row in enumerate(tools) if row['ok'] is False]
        named_paths = set(file_names(request))
        verified_at = max((i for i, row in enumerate(tools)
                           if row['ok'] is not False and row['tool'] in {'write_file', 'edit_file', 'read_file'}
                           and str(row['args'].get('path', '')).removeprefix('./') in documents), default=-1)
        recovered = (exc is None and response is not None and not response.terminated and self.result_validator is None
                     and documents and (not outputs or outputs <= documents.keys()) and failed
                     and all(i < verified_at and tools[i]['tool'] == 'read_file'
                             and str(tools[i]['args'].get('path', '')).removeprefix('./') not in named_paths
                             for i in failed))
        if base_ok is not None and not recovered:
            return base_ok, text, error
        if "ERROR:" in text and not recovered:
            return False, text, "工具执行失败（回答中出现 ERROR）"
        used = {item["tool"] for item in tools if item['ok'] is not False}
        if identity and identity.event_window and (used & {"write_file", "edit_file"} or documents):
            if not documents or not identity.verified_events:
                return False, text, "缺少经来源核实的事件日期与文稿证据"
            for path in documents:
                try:
                    document = self.runtime.workspace.read_text(path)
                except (OSError, TypeError, ValueError):
                    return False, text, "文稿无法读回核对"
                if not self._contains_event_evidence(document, identity):
                    return False, text, "文稿须写入已核实的完整事件日期并附原始来源链接"
        required = _mutation_kinds(request)
        required.update(_mutation_kinds(text, claims=True))
        if "file" in required and not used.intersection(_FILE_MUTATIONS) and not documents:
            return False, text, "任务要求改动文件，但本轮没有调用文件写操作工具"
        if outputs and (used.intersection(_FILE_MUTATIONS) or documents):
            missing = sorted(outputs - documents.keys())
            if missing:
                return False, text, "缺少本轮指定交付文件：" + "、".join(missing)
        if "directory" in required and not used.intersection(_DIR_MUTATIONS):
            return False, text, "任务要求改动目录，但本轮没有调用目录操作工具"
        if not documents and not used.intersection(_FILE_MUTATIONS | _DIR_MUTATIONS) and any(word in text for word in _CLAIM_WORDS):
            return False, text, "声称完成了文件操作，但本轮没有调用写操作工具"
        if not used.intersection(DocFileTools.TOOL_METHODS):
            return None, text, "缺少文件工具执行证据，结果未验证"
        return True, text, None


def build_filer(rt: AgentRuntime, model=None) -> MasAgent:
    return FilerAgent(rt, f"{SYSTEM}\n\n{rt.config.prompt}".strip(), tools=DocFileTools(rt).get_tools(), model=model)
