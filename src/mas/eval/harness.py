"""评测运行器：批量执行测试任务，记录结果与耗时，生成报告。

负责人：B    类别：[自研]
任务文件格式（JSONL，每行一个任务）：
    {"id": "t-001", "task": "……", "expect": {"files": [{"path": "report.md"}]}}
自然语言 expect 记录为待人工验收，不能计入通过。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable

from ..config import runs_dir
from ..memory.store import JsonlStore
from ..orchestration.acceptance import task_tree
from ..orchestration.artifacts import result_payload, task_deliveries


def load_tasks(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def check_expectation(expect, task, runtimes) -> bool | None:
    if not isinstance(expect, dict) or not expect or expect.keys() - {'files', 'tests_passed', 'git_message'}:
        return None
    files = expect.get('files', [])
    if not isinstance(files, list) or any(
        not isinstance(rule, dict) or not isinstance(rule.get('path'), str)
        or rule.keys() - {'path', 'contains', 'min_urls'}
        or not isinstance(rule.get('contains', []), list)
        or not all(isinstance(s, str) and s for s in rule.get('contains', []))
        or type(rule.get('min_urls', 0)) is not int or rule.get('min_urls', 0) < 0 for rule in files
    ):
        return None
    if ('files' in expect and not files or 'tests_passed' in expect and expect['tests_passed'] is not True
            or 'git_message' in expect and not isinstance(expect['git_message'], str)):
        return None
    if files:
        delivered = {}
        for _, record, data in task_deliveries(task, runtimes):
            delivered.setdefault(record['path'], []).append(data.decode('utf-8', errors='replace'))
        for rule in files:
            variants = delivered.get(rule['path'], [])
            if not any(text.strip() and all(word in text for word in rule.get('contains', []))
                       and len(set(re.findall(r'https?://[^\s\])>]+', text))) >= rule.get('min_urls', 0)
                       for text in variants):
                return False
    results = [result_payload(sub) for sub in task_tree(task) if getattr(sub.state, 'name', '') == 'DONE']
    verified = [r for r in results if isinstance(r, dict) and r.get('success') is True]
    if expect.get('tests_passed') and not any(
        (r.get('tests') or {}).get('ok') is True and (r['tests'].get('passed') or 0) > 0 for r in verified
    ):
        return False
    if 'git_message' in expect and not any(
        (commit := (r.get('git') or {}).get('git_commit', {})).get('ok') is True
        and commit.get('message') == expect['git_message'] and commit.get('commit_sha') for r in verified
    ):
        return False
    return True


def run_eval(tasks: list[dict], run_fn: Callable[[str, str], tuple[bool, str]],
             run_id: str | None = None, *, verify: Callable[[object], bool | None] | None = None) -> dict:
    """Run tasks, optionally checking the latest run's evidence against each expectation."""
    run_id = run_id or time.strftime("run-%Y%m%d-%H%M%S")
    out = JsonlStore(runs_dir() / run_id / "results.jsonl")
    n_ok = n_unverified = 0
    t_all = time.time()
    for t in tasks:
        t0 = time.time()
        try:
            ok, result = run_fn(t["id"], t["task"])
            err = None
            if ok and t.get('expect') is not None:
                ok = verify(t['expect']) if verify else None
                if ok is not True:
                    err = '交付证据未满足验收条件' if ok is False else '验收条件待人工核对'
        except Exception as e:  # 单个任务崩溃不影响后续任务
            ok, result, err = False, None, f"{type(e).__name__}: {e}"
        n_ok += ok is True
        n_unverified += ok is None
        out.append({"task_id": t["id"], "success": ok, "result": (result or "")[:2000],
                    "error": err, "duration_s": round(time.time() - t0, 3)})
    return {"run_id": run_id, "tasks": len(tasks), "completed": n_ok,
            "unverified": n_unverified,
            "completion_rate": round(n_ok / len(tasks), 4) if tasks else None,
            "total_duration_s": round(time.time() - t_all, 3)}
