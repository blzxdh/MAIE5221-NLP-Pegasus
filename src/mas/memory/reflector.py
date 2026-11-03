"""反思：任务结束后从经历中提炼经验，并维护经验库。

负责人：A    类别：[自研]
参考：
    - CAMEL camel/societies/workforce/workflow_memory_manager.py
      的 save_workflow() / generate_workflow_summary()：任务结束后让 agent 总结工作流，
      按角色存为 workforce_workflows/{role_name}/*.md
    - Reflexion（https://arxiv.org/abs/2303.11366）：失败后用自然语言反思"为什么失败、下次怎么做"
    - ExpeL（https://arxiv.org/abs/2308.10144）：对经验库执行 ADD / EDIT / AGREE / REMOVE
我们的改动：JSON 输出；成功与失败都总结；用 use_count / success_count 代替重要度计数
"""
from __future__ import annotations

from .schemas import Episode, Lesson

REFLECT_PROMPT = """你是 {agent_id} 的经验总结助手。下面是一次任务经历（JSON）：
{episode_json}

已有经验（JSON 列表）：
{lessons_json}

请输出 JSON：{{"operations": [ ... ]}}，每个元素是以下之一：
  {{"op": "ADD",    "content": "...", "tags": ["..."], "kind": "success_pattern|failure_avoidance"}}
  {{"op": "EDIT",   "lesson_id": "...", "content": "..."}}
  {{"op": "AGREE",  "lesson_id": "..."}}
  {{"op": "REMOVE", "lesson_id": "..."}}
要求：经验必须是可执行的一句话；最多 2 个操作；不确定时输出空列表。"""


def reflect(episode: Episode, existing: list[Lesson], model=None) -> list[dict]:
    """返回经验库操作列表（由 MemoryManager.apply_operations 执行）。

    TODO(A, 第 1–2 周)：
      1. 用 REFLECT_PROMPT 调用 model（create_model() 创建），要求返回 JSON
      2. 解析并校验 operations；lesson_id 必须存在于 existing 中
      3. 失败的经历优先生成 failure_avoidance 类经验
      4. 写单元测试：用假模型返回固定 JSON，检查 ADD / EDIT / REMOVE 都能正确生效
    """
    return []
