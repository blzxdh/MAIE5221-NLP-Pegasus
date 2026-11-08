"""经验淘汰：清理长期无效或很久没用过的经验。

负责人：A    类别：[自研]
参考：ExpeL 中 REMOVE 操作与重要度计数降为 0 时删除经验的做法
"""
from __future__ import annotations

from .schemas import Lesson


def prune(lessons: list[Lesson], min_uses: int = 5, min_confidence: float = 0.3,
          max_idle_days: float | None = None, *, now: float | None = None) -> tuple[list[Lesson], list[Lesson]]:
    """低可靠度经验须积累足够使用次数；闲置淘汰为显式可选策略。"""
    import time

    if min_uses < 1 or not 0 <= min_confidence <= 1 or (max_idle_days is not None and max_idle_days <= 0):
        raise ValueError("经验淘汰参数无效")
    now = time.time() if now is None else now
    kept, removed = [], []
    for lesson in lessons:
        unreliable = lesson.use_count >= min_uses and lesson.confidence < min_confidence
        idle = max_idle_days is not None and now - lesson.updated_at > max_idle_days * 86400
        (removed if unreliable or idle else kept).append(lesson)
    return kept, removed
