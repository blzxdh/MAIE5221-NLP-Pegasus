"""经验检索：执行任务前，取回最相关、最可靠的 k 条经验。

负责人：A    类别：[自研]
参考：
    - CAMEL camel/societies/workforce/workflow_memory_manager.py 的 load_workflows()
      （按角色名匹配 / 由 agent 挑选 / 取最近的工作流）
    - ExpeL（https://arxiv.org/abs/2308.10144）：推理时检索经验注入提示词
当前实现：关键词重叠 × 置信度（能跑通流程的最简版本）
"""
from __future__ import annotations

import re

from .schemas import Lesson

_WORD = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]")


def tokenize(text: str) -> list[str]:
    """分词。装了 jieba 就用 jieba，否则英文按单词、中文按单字切分。"""
    try:
        import jieba  # type: ignore

        return [t.lower() for t in jieba.lcut(text) if t.strip() and not re.fullmatch(r"\W+", t)]
    except ImportError:
        return [t.lower() for t in _WORD.findall(text)]


def rank_lessons(query: str, lessons: list[Lesson], k: int = 3) -> list[Lesson]:
    if not lessons or k <= 0:
        return []
    q = set(tokenize(query))
    scored = []
    for les in lessons:
        doc = set(tokenize(les.content + " " + " ".join(les.tags)))
        overlap = len(q & doc) / (len(q) or 1)
        if overlap > 0:
            scored.append((overlap * les.confidence, les))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [les for _, les in scored[:k]]
    # TODO(A, 第 1 周)：换成 rank_bm25.BM25Okapi，分数归一化后再乘以 confidence；
    #   增加"最近使用"加分；为 recall 结果写单元测试（中英文各一组）


def format_lessons(lessons: list[Lesson]) -> str:
    """把经验拼成可注入提示词的文本。"""
    if not lessons:
        return ""
    lines = ["[过往经验，供参考]"]
    for les in lessons:
        tag = "避免" if les.kind == "failure_avoidance" else "做法"
        lines.append(f"- ({tag}，可靠度 {les.confidence:.0%}) {les.content}")
    return "\n".join(lines)
