"""评测运行器：批量执行测试任务，记录结果与耗时，生成报告。

负责人：B    类别：[自研]
任务文件格式（JSONL，每行一个任务）：
    {"id": "t-001", "task": "……", "expect": "可选：人工或自动判定的标准"}
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from ..config import runs_dir
from ..memory.store import JsonlStore


def load_tasks(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def run_eval(tasks: list[dict], run_fn: Callable[[str, str], tuple[bool, str]],
             run_id: str | None = None) -> dict:
    """run_fn(task_id, task_text) -> (success, result)。不依赖具体实现，方便测试和替换。"""
    run_id = run_id or time.strftime("run-%Y%m%d-%H%M%S")
    out = JsonlStore(runs_dir() / run_id / "results.jsonl")
    n_ok = 0
    t_all = time.time()
    for t in tasks:
        t0 = time.time()
        try:
            ok, result = run_fn(t["id"], t["task"])
            err = None
        except Exception as e:  # 单个任务崩溃不影响后续任务
            ok, result, err = False, None, f"{type(e).__name__}: {e}"
        n_ok += int(ok)
        out.append({"task_id": t["id"], "success": ok, "result": (result or "")[:2000],
                    "error": err, "duration_s": round(time.time() - t0, 3)})
    return {"run_id": run_id, "tasks": len(tasks), "completed": n_ok,
            "completion_rate": round(n_ok / len(tasks), 4) if tasks else None,
            "total_duration_s": round(time.time() - t_all, 3)}
    # TODO(B, 第 3 周)：
    #   - 成功判定：Task.state == DONE 之外，加上按 expect 的自动 / 人工判定
    #   - 输出 data/runs/<run_id>/report.md（合并 A 的 metrics.to_markdown）
