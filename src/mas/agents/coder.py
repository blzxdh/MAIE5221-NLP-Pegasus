"""Agent3 Coder。负责人：D    类别：[改CAMEL]（继承 MasAgent）"""
from __future__ import annotations

from ..core.base_agent import MasAgent
from ..core.runtime import AgentRuntime
from ..tools.code_tools import CodeTools
from ..tools.git_tools import GitTools

SYSTEM = (
    "你是 Coder，负责编写、测试、运行代码，并用 Git 提交。"
    "流程：写代码 → 运行测试 → 阅读报错 → 修改，直到测试通过。push 前需要人类批准。"
    # TODO(D)：完善提示词；规定最大修改轮数
)


class CoderAgent(MasAgent):
    def judge_success(self, response, exc):
        # TODO(D, 第 2 周)：以最近一次 run_tests 的结果为准，而不是"没有异常就算成功"
        return super().judge_success(response, exc)


def build_coder(rt: AgentRuntime, model=None) -> CoderAgent:
    tools = CodeTools(rt).get_tools() + GitTools(rt).get_tools()
    return CoderAgent(rt, SYSTEM, tools=tools, model=model)
