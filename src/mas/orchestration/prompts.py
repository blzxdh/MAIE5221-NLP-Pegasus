"""拆解 / 分配 / 失败分析的提示词。

负责人：B    类别：[改CAMEL]
参考：CAMEL camel/societies/workforce/prompts.py
      （TASK_DECOMPOSE_PROMPT、ASSIGN_TASK_PROMPT、失败分析相关提示词）
TODO(B, 第 1 周)：读懂 CAMEL 原版提示词，改写成适合本项目四个 agent 的版本；
      加入"拆解前参考 planner 的过往经验"和"遇到歧义先问人"的要求
"""

COORDINATOR_SYSTEM = (
    "你是任务协调者（Coordinator）。根据每个 worker 的能力描述，把子任务分配给最合适的 worker。"
    "可用 worker：searcher（联网检索）、coder（写代码 / 测试 / Git）、filer（.md / .txt 文件操作）。"
)

TASK_AGENT_SYSTEM = (
    "你是任务规划者（Task Planner）。把高层任务拆成可独立执行、有明确完成标准的子任务。"
    "需求有歧义或涉及删除文件、推送代码等高风险操作时，先向人类确认。"
)
