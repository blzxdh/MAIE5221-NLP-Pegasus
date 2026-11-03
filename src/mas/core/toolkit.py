"""MasToolkit：所有自定义工具的基类。

负责人：A    类别：[改CAMEL]
参考：CAMEL camel/toolkits/base.py 的 BaseToolkit、function_tool.py 的 FunctionTool
约定：
    - 在 TOOL_METHODS 中列出要暴露给 LLM 的方法名
    - 方法必须有类型注解和 docstring（CAMEL 会据此生成 tools schema）
    - 文件操作用 self.rt.workspace，命令执行用 self.rt.executor，不要直接 open() / subprocess
    - 出错时返回错误字符串，不要让异常导致整个系统崩溃
"""
from __future__ import annotations

from camel.toolkits import BaseToolkit, FunctionTool

from .runtime import AgentRuntime


class MasToolkit(BaseToolkit):
    TOOL_METHODS: tuple[str, ...] = ()

    def __init__(self, runtime: AgentRuntime, timeout: float | None = None):
        super().__init__(timeout=timeout)
        self.rt = runtime

    def get_tools(self) -> list[FunctionTool]:
        return [FunctionTool(getattr(self, name)) for name in self.TOOL_METHODS]
