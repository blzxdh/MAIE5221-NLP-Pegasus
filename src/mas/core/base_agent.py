"""MasAgent：带"执行前检索经验、执行后记录经历"钩子的 ChatAgent。

负责人：A    类别：[改CAMEL]
参考：CAMEL camel/agents/chat_agent.py 的 ChatAgent（step / astep / clone）

为什么要重写这三个方法（基于 camel-ai 0.2.90 源码核对）：
    - step()  ：直接对话 / 单元测试时调用
    - astep() ：Workforce 的 SingleAgentWorker 实际调用的是 `await worker_agent.astep(...)`
    - clone() ：SingleAgentWorker 默认开启 agent 池，会调用 clone()；
                而 ChatAgent.clone() 内部写死了 `ChatAgent(...)`，
                不重写的话，子类的钩子和 agent_id 都会丢失，记忆隔离随之失效
"""
from __future__ import annotations

import logging
from typing import Any

from camel.agents import ChatAgent

from ..llm import create_model
from .runtime import AgentRuntime

log = logging.getLogger(__name__)

_EXTRA_ATTRS = ("runtime", "recall_k", "auto_reflect", "current_task_id")


class MasAgent(ChatAgent):
    def __init__(self, runtime: AgentRuntime, system_message: str, *, tools: list | None = None,
                 model=None, recall_k: int = 3, auto_reflect: bool = False, **kwargs: Any):
        self.runtime = runtime
        self.recall_k = recall_k
        self.auto_reflect = auto_reflect
        self.current_task_id: str | None = None
        super().__init__(system_message=system_message, model=model or create_model(),
                         tools=tools, agent_id=runtime.agent_id, **kwargs)

    # ---------------- 钩子 ----------------
    def _before(self, input_message):
        text = input_message if isinstance(input_message, str) else input_message.content
        lessons = self.runtime.memory.recall(text, k=self.recall_k)
        ep = self.runtime.memory.start_episode(text, task_id=self.current_task_id)
        ep.used_lessons = [les.lesson_id for les in lessons]
        snippet = self.runtime.memory.format_lessons(lessons)
        if snippet:
            new_text = f"{snippet}\n\n{text}"
            input_message = (new_text if isinstance(input_message, str)
                             else input_message.create_new_instance(new_text))
        return ep, input_message

    def _after(self, ep, response=None, exc: BaseException | None = None):
        if response is not None:
            for rec in (response.info or {}).get("tool_calls", []) or []:
                ep.log_action(tool=getattr(rec, "tool_name", "?"), args=getattr(rec, "args", {}) or {},
                              ok=True, output=getattr(rec, "result", ""))
        success, result, error = self.judge_success(response, exc)
        self.runtime.memory.finish_episode(ep, success=success, result=result, error=error)
        if self.auto_reflect:
            try:
                self.runtime.memory.reflect(ep, model=self.model_backend)
            except Exception as e:  # 反思失败不能影响主流程
                log.warning("reflect 失败：%s", e)

    def judge_success(self, response, exc: BaseException | None) -> tuple[bool, str | None, str | None]:
        """判定本次是否成功。子类应按自己的标准重写（例如 coder：测试是否通过）。

        TODO(A + 各 agent 负责人)：默认规则过于宽松，只要不抛异常就算成功
        """
        if exc is not None:
            return False, None, f"{type(exc).__name__}: {exc}"
        content = response.msgs[0].content if response and response.msgs else ""
        return bool(content), content, None if content else "empty response"

    # ---------------- 重写 ChatAgent ----------------
    def step(self, input_message, response_format=None):
        ep, msg = self._before(input_message)
        try:
            resp = super().step(msg, response_format)
        except BaseException as e:
            self._after(ep, exc=e)
            raise
        self._after(ep, resp)
        return resp

    async def astep(self, input_message, response_format=None):
        ep, msg = self._before(input_message)
        try:
            resp = await super().astep(msg, response_format)
        except BaseException as e:
            self._after(ep, exc=e)
            raise
        self._after(ep, resp)
        return resp

    def clone(self, with_memory: bool = False) -> "MasAgent":
        new = super().clone(with_memory=with_memory)
        new.__class__ = self.__class__
        for k in _EXTRA_ATTRS:
            setattr(new, k, getattr(self, k))
        new.agent_id = self.agent_id
        mem = getattr(new, "_memory", None)
        if mem is not None and hasattr(mem, "agent_id"):
            mem.agent_id = self.agent_id
        return new

    # ---------------- 对话记忆持久化 ----------------
    def save_chat(self) -> None:
        """把 CAMEL 对话记忆写入 data/memory/<agent_id>/chat.jsonl。"""
        self.save_memory(str(self.runtime.memory.chat_path))

    def load_chat(self) -> None:
        if self.runtime.memory.chat_path.exists():
            self.load_memory_from_path(str(self.runtime.memory.chat_path))
