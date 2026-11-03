"""经验淘汰：清理长期无效或很久没用过的经验。

负责人：A    类别：[自研]
参考：ExpeL 中 REMOVE 操作与重要度计数降为 0 时删除经验的做法
"""
from __future__ import annotations

from .schemas import Lesson


def prune(lessons: list[Lesson], min_uses: int = 5, min_confidence: float = 0.3,
          max_idle_days: float | None = None) -> tuple[list[Lesson], list[Lesson]]:
    """返回 (保留的, 淘汰的)。

    TODO(A, 第 3 周)：
      - 规则 1：use_count >= min_uses 且 confidence < min_confidence → 淘汰
      - 规则 2：超过 max_idle_days 天未使用 → 淘汰
      - 把淘汰记录写入 data/memory/<agent_id>/pruned.jsonl（报告中"记忆演化"的素材）
    """
    raise NotImplementedError
