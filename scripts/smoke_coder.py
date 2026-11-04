"""无 API 的 Agent 3 演示：脚本化 StubModel，真实 CAMEL 工具调用 + Docker + pytest + commit。

这是工程链路验证，不用于声称真实 LLM 的任务完成能力。
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from camel.models.stub_model import StubModel
from camel.types import ChatCompletion, ModelType

from mas.agents.coder import CoderAgent
from mas.agents.coder_models import CoderTask
from mas.core import AgentRuntime


class ScriptedCoderModel(StubModel):
    def __init__(self, actions):
        super().__init__(ModelType.STUB)
        self.actions = iter(actions)
        self.calls = 0

    def _run(self, messages, response_format=None, tools=None):
        self.calls += 1
        action = next(self.actions, None)
        message = {"role": "assistant", "content": "scripted offline observation"}
        if action:
            name, arguments = action
            message["tool_calls"] = [{"id": f"call-{self.calls}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]
        return ChatCompletion.model_validate({
            "id": f"offline-{self.calls}", "object": "chat.completion", "model": "stub",
            "created": int(time.time()), "choices": [{"index": 0, "message": message,
                "finish_reason": "tool_calls" if action else "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        })


def demo_actions():
    return [
        ("git_init", {}),
        ("write_code", {"path": "answer.py", "code": "def answer(): return 1\n"}),
        ("write_code", {"path": "tests/test_answer.py",
                        "code": "from answer import answer\ndef test_answer(): assert answer() == 2\n"}),
        ("run_tests", {}),
        ("write_code", {"path": "answer.py", "code": "def answer(): return 2\n"}),
        ("run_tests", {}),
        ("git_commit", {"message": "feat: implement verified answer"}),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/coder-demo"))
    args = parser.parse_args()
    with AgentRuntime("coder", data_root=args.data_dir) as runtime:
        if list(runtime.workspace.root.iterdir()):
            raise SystemExit("演示要求空工作区，请为 --data-dir 指定新目录")
        agent = CoderAgent(runtime, model=ScriptedCoderModel(demo_actions()))
        result = agent.execute_task(CoderTask("修复 answer，使测试通过并本地提交；不要 push。",
                                              required_tools=("run_tests", "git_commit")))
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        if not result.success:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
