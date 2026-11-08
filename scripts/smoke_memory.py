"""固定离线模型 + 真实工具校验，证明失败经验在新实例中被检索并影响执行。

只验证工程链路，不代表真实 DeepSeek/HKGAI 的学习效果或任务成功率。
用法：python scripts/smoke_memory.py（不需要 API key，数据写入临时目录）。
"""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from camel.models.stub_model import StubModel
from camel.types import ChatCompletion, ModelType

from mas.core import AgentRuntime
from mas.core.base_agent import MasAgent

LESSON = "quantity_validation 提交数值前先去除文本两端空白。"


class MemoryDemoModel(StubModel):
    def __init__(self, *, reflection=False):
        super().__init__(ModelType.STUB)
        self.reflection = reflection
        self.calls = 0

    def _run(self, messages, response_format=None, tools=None):
        self.calls += 1
        message = {"role": "assistant", "content": "模型文字不充当验收证据"}
        if self.reflection:
            message["content"] = json.dumps({"operations": [
                {"op": "ADD", "content": LESSON, "tags": ["quantity_validation"]}
            ]}, ensure_ascii=False)
        elif messages[-1]["role"] != "tool":
            value = "42" if LESSON in messages[-1]["content"] else " 42 "
            message["tool_calls"] = [{"id": f"memory-call-{self.calls}", "type": "function",
                                      "function": {"name": "quantity_validation",
                                                   "arguments": json.dumps({"value": value})}}]
        return ChatCompletion.model_validate({
            "id": f"memory-demo-{self.calls}", "object": "chat.completion", "model": "stub",
            "created": int(time.time()), "choices": [{"index": 0, "message": message,
                "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        })


def quantity_validation(value: str) -> dict:
    """校验数值文本，不接受两端空白。

    Args:
        value: 待校验文本。
    """
    if value != value.strip():
        return {"ok": False, "error": "数值文本两端含空白"}
    return {"ok": True, "value": int(value)}


def accept(response) -> bool:
    records = response.info.get("tool_calls", [])
    return bool(records) and records[-1].tool_name == "quantity_validation" and records[-1].result.get("ok") is True


def run_demo(data_root: Path) -> dict:
    outcomes = []
    for _ in range(2):
        # 每次创建全新的 agent 和 runtime；模型状态不跨次复用。
        runtime = AgentRuntime("filer", data_root=data_root)
        agent = MasAgent(runtime, "用工具完成数值校验。", model=MemoryDemoModel(),
                         tools=[quantity_validation], result_validator=accept,
                         reflection_model=MemoryDemoModel(reflection=True))
        response = agent.step("quantity_validation：请验证数值文本  42 ")
        outcomes.append(response.info["task_outcome"]["success"])
    episodes = runtime.memory.list_episodes()
    return {"mode": "controlled_offline_demonstration", "outcomes": outcomes,
            "lessons_saved": len(runtime.memory.list_lessons()),
            "second_episode_used_lessons": bool(episodes[-1].used_lessons),
            "demonstration_passed": outcomes == [False, True] and bool(episodes[-1].used_lessons)}


def main():
    with tempfile.TemporaryDirectory(prefix="pegasus-memory-demo-") as temporary:
        result = run_demo(Path(temporary))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["demonstration_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
