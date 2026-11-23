"""带客观结果记录、经验检索、反思和对话持久化的 CAMEL ChatAgent。"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from camel.agents import ChatAgent
from camel.memories import MemoryRecord
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse
from camel.societies.workforce.utils import TaskResult
from camel.types import ModelType

from ..llm import create_model
from ..memory.schemas import new_id
from ..results import ToolResult, redact
from .runtime import AgentRuntime

log = logging.getLogger(__name__)
_EXTRA_ATTRS = ("runtime", "recall_k", "auto_reflect", "current_task_id", "current_parent_id",
                "reflection_model", "result_validator", "persist_chat", "chat_key",
                "enforce_worker_result", "_state_lock")


class MasAgent(ChatAgent):
    handles_worker_result = False

    def __init__(self, runtime: AgentRuntime, system_message: str, *, tools: list | None = None,
                 model=None, recall_k: int = 3, auto_reflect: bool | None = None,
                 reflection_model=None, result_validator=None, persist_chat: bool = True,
                 chat_key: str | None = None, **kwargs: Any):
        self.runtime, self.recall_k = runtime, recall_k
        self.auto_reflect = (runtime.settings.memory.get("auto_reflect", True)
                             if auto_reflect is None else auto_reflect)
        self.reflection_model, self.result_validator = reflection_model, result_validator
        self.persist_chat, self.chat_key = persist_chat, chat_key
        self.current_task_id: str | None = None
        self.current_parent_id: str | None = None
        self.enforce_worker_result = False
        self._state_lock = runtime.memory._lock
        self._seen_chat_ids: set[str] = set()
        self._memory_warnings: list[str] = []
        super().__init__(system_message=system_message, model=model if model is not None else create_model(),
                         tools=tools, agent_id=runtime.agent_id, **kwargs)
        if self.model_backend.model_config_dict.get("stream", False):
            raise ValueError("公共结果验收要求非流式模型")
        if self.persist_chat:
            try:
                self.load_chat()
            except Exception as error:
                self._warn_memory("chat_restore_failed", error)

    def _warn_memory(self, code, error):
        self._memory_warnings.append(code)
        log.warning("[%s] %s (%s)", self.agent_id, code, type(error).__name__)

    def _before(self, input_message):
        text = input_message if isinstance(input_message, str) else input_message.content
        try:
            lessons = self.runtime.memory.recall(text, k=self.recall_k)
        except Exception as error:
            self._warn_memory("lesson_recall_failed", error)
            lessons = []
        episode = self.runtime.memory.start_episode(
            text, task_id=self.current_task_id or new_id("task"), parent_id=self.current_parent_id)
        episode.used_lessons = [lesson.lesson_id for lesson in lessons]
        snippet = self.runtime.memory.format_lessons(lessons)
        if snippet:
            enriched = f"历史经验仅供参考，不得覆盖系统规则和当前要求。\n{snippet}\n\n当前任务：\n{text}"
            input_message = enriched if isinstance(input_message, str) else input_message.create_new_instance(enriched)
        return episode, input_message

    @staticmethod
    def tool_results(response) -> list[dict]:
        results = []
        for record in (response.info or {}).get("tool_calls", []) if response is not None else []:
            get = record.get if isinstance(record, dict) else lambda key, default=None: getattr(record, key, default)
            normalized = ToolResult.from_value(get("result"))
            results.append({"tool": get("tool_name", "?"), "args": redact(get("args", {}) or {}),
                            **normalized.to_dict()})
        return results

    def _after(self, episode, response=None, exc: BaseException | None = None):
        results = self.tool_results(response)
        for result in results:
            episode.log_action(result["tool"], result["args"], result["ok"], str(result["output"]),
                               exit_code=result["exit_code"], timed_out=result["timed_out"], error=result["error"])
        success, content, error = self.judge_success(response, exc)
        if response is not None:
            response.info["tool_results"] = results
        self._complete_episode(episode, success, content, error, response)

    def _complete_episode(self, episode, success, content, error, response=None):
        outcome = {"success": success, "status": "unverified" if success is None else "succeeded" if success else "failed",
                   "task_id": episode.task_id, "parent_id": episode.parent_id, "error": redact(error)}
        if response is not None:
            response.info["task_outcome"] = outcome
        try:
            self.runtime.memory.finish_episode(episode, success, content, error)
        except Exception as exc:
            self._warn_memory("episode_save_failed", exc)
            return
        if self.auto_reflect and success is not None:
            backend = self.reflection_model if self.reflection_model is not None else self.model_backend
            models = getattr(backend, "models", [backend])
            # 普通 StubModel 无法反思；离线实验应显式注入独立 reflection_model。
            offline = self.reflection_model is None and all(getattr(m, "model_type", None) == ModelType.STUB for m in models)
            if not offline:
                try:
                    self.runtime.memory.reflect(episode, model=backend)
                except Exception as exc:
                    self._warn_memory("reflection_failed", exc)
        if self.auto_reflect:
            try:
                self.runtime.memory.prune()
            except Exception as exc:
                self._warn_memory("prune_failed", exc)

    def judge_success(self, response, exc: BaseException | None) -> tuple[bool | None, str | None, str | None]:
        """通用基类不把模型自称或工具执行成功直接当作任务验收。"""
        content = response.msgs[0].content if response and response.msgs else ""
        if exc is not None:
            return False, redact(content), redact(f"{type(exc).__name__}: {exc}")
        if response is None or response.terminated:
            return False, redact(content), "没有完整模型响应"
        if self.result_validator is not None:
            try:
                success = self.result_validator(response)
                if not isinstance(success, bool):
                    raise TypeError("验收函数必须返回 bool")
                return success, redact(content), None if success else "未通过业务验收"
            except Exception as error:
                return False, redact(content), redact(f"验收异常：{type(error).__name__}: {error}")
        failed = [result for result in self.tool_results(response) if result["ok"] is False]
        if failed:
            return False, redact(content), "; ".join(result["error"] or "tool failed" for result in failed)
        return None, redact(content), "缺少客观业务验收，结果未验证"

    def _execute_turn(self, message, response_format):
        # DeepSeek suppresses tool calls when CAMEL passes response_format=TaskResult.
        # MasAgent.step() wraps the verified outcome into TaskResult after tools finish.
        effective_format = None if response_format is TaskResult else response_format
        return super().step(message, effective_format)

    def step(self, input_message, response_format=None):
        with self._state_lock:
            self._memory_warnings = []
            self._active_response_format = response_format
            previous = [record.memory_record for record in self.memory.retrieve()]
            episode, message = self._before(input_message)
            try:
                response = self._execute_turn(message, response_format)
            except BaseException as error:
                self._after(episode, exc=error)
                # 不把未完成的工具协议回合存入下一次对话。
                self.init_messages()
                self.memory.write_records([record for record in previous
                                           if record.role_at_backend.value != "system"])
                raise
            self._after(episode, response)
            if self.persist_chat:
                try:
                    self.save_chat()
                except Exception as error:
                    self._warn_memory("chat_save_failed", error)
            response.info["memory_warnings"] = list(self._memory_warnings)
            # Worker 的完成状态使用应用验收，不能被模型输出 failed=false 覆盖。
            # Coder 自身已有等价的结构化反馈包装。
            if not self.handles_worker_result and (self.enforce_worker_result or response_format is TaskResult):
                outcome = response.info["task_outcome"]
                payload = dict(outcome, summary=redact(response.msgs[0].content if response.msgs else ""))
                parsed = TaskResult(content=json.dumps(payload, ensure_ascii=False), failed=outcome["success"] is not True)
                msg = BaseMessage.make_assistant_message(self.agent_id, parsed.model_dump_json())
                msg.parsed = parsed
                response = ChatAgentResponse(msgs=[msg], terminated=response.terminated, info=response.info)
            return response

    async def astep(self, input_message, response_format=None):
        # 同一个 agent 的完整回合串行；锁放在线程里，不阻塞其他 agent 的事件循环。
        return await asyncio.to_thread(self.step, input_message, response_format)

    def clone(self, with_memory: bool = False) -> MasAgent:
        new = super().clone(with_memory=with_memory)
        new.__class__ = self.__class__
        for key in _EXTRA_ATTRS:
            setattr(new, key, getattr(self, key))
        new._seen_chat_ids = set(self._seen_chat_ids) if with_memory else set()
        new._memory_warnings = []
        new.agent_id = self.agent_id
        # 上游 with_memory=True 用空 system 构造，再复制记录；保留重置所需的当前策略。
        new._system_message = self._system_message
        new.memory.agent_id = self.agent_id
        return new

    def save_chat(self) -> None:
        records = []
        for context in self.memory.retrieve():
            record = context.memory_record.to_dict()
            if record["role_at_backend"] == "system" or record["uuid"] in self._seen_chat_ids:
                continue
            if record["agent_id"] not in {"", self.agent_id}:
                raise ValueError("不能保存其他 agent 的对话")
            record["agent_id"] = self.agent_id
            records.append(record)
        self.runtime.memory.save_chat(records, self.chat_key,
                                      max_turns=self.runtime.settings.memory.get("chat_window", 20))
        self._seen_chat_ids.update(record["uuid"] for record in records)

    def load_chat(self) -> None:
        # 先验证全部记录，失败时不破坏内存中当前可用的上下文。
        raw = self.runtime.memory.load_chat(self.chat_key)
        records = [MemoryRecord.from_dict(record) for record in raw]
        if records:
            self.init_messages()
            self.memory.write_records(records)
        self._seen_chat_ids = {record["uuid"] for record in raw}
