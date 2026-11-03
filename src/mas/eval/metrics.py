"""指标统计：任务完成率、执行时间、记忆演化。

负责人：A    类别：[改CAMEL]
参考：CAMEL camel/societies/workforce/workforce_logger.py 的 WorkforceLogger
      （log_task_created / completed / failed、get_kpis、dump_to_json）
      以及 workforce_metrics.py
我们的改动：数据来源是各 agent 的 episodes.jsonl；增加记忆演化指标
"""
from __future__ import annotations

from pathlib import Path

from ..config import AGENT_IDS, memory_dir
from ..memory import MemoryManager


def summarize(memory_root: Path | None = None, agent_ids: tuple[str, ...] = AGENT_IDS) -> dict:
    root = memory_root or memory_dir()
    per_agent = {aid: MemoryManager(aid, root).stats() for aid in agent_ids}
    total = sum(s["episodes"] for s in per_agent.values())
    succ = sum((s["success_rate"] or 0) * s["episodes"] for s in per_agent.values())
    dur = sum((s["avg_duration_s"] or 0) * s["episodes"] for s in per_agent.values())
    return {
        "episodes": total,
        "success_rate": round(succ / total, 4) if total else None,
        "avg_duration_s": round(dur / total, 3) if total else None,
        "per_agent": per_agent,
    }
    # TODO(A, 第 3–4 周)：
    #   - 区分"顶层任务完成率"与"子任务完成率"（按 parent_id 聚合）
    #   - 记忆演化：经验数量随 episode 序号的曲线、经验命中率、
    #     注入经验 vs 未注入经验的成功率对比
    #   - 消融实验：无记忆 / 只有对话记忆 / 完整经验库


def to_markdown(summary: dict) -> str:
    lines = ["| agent | episodes | success_rate | avg_duration_s | lessons |",
             "|---|---|---|---|---|"]
    for aid, s in summary["per_agent"].items():
        lines.append(f"| {aid} | {s['episodes']} | {s['success_rate']} | {s['avg_duration_s']} | {s['lessons']} |")
    lines.append(f"| **合计** | {summary['episodes']} | {summary['success_rate']} | {summary['avg_duration_s']} | |")
    return "\n".join(lines)
