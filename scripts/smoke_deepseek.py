"""第一天必跑：确认 CAMEL + DeepSeek 能正常调用工具。

用法：填好 .env 后运行  python scripts/smoke_deepseek.py
通过标准：输出中 tool_calls 不为空，且答案为 42
"""
from dotenv import load_dotenv

load_dotenv()

from camel.agents import ChatAgent  # noqa: E402

from mas.llm import create_model  # noqa: E402


def add(a: int, b: int) -> int:
    """计算两个整数之和。

    Args:
        a: 第一个整数。
        b: 第二个整数。
    """
    return a + b


agent = ChatAgent(system_message="你可以使用工具。", model=create_model(), tools=[add])
resp = agent.step("请用 add 工具计算 19 + 23，只回答数字。")
calls = resp.info.get("tool_calls", [])
print("tool_calls:", [(c.tool_name, c.args, c.result) for c in calls])
print("answer:", resp.msgs[0].content)
print("PASS" if calls and "42" in resp.msgs[0].content else "FAIL：工具调用未生效，需排查")
