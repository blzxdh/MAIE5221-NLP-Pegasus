"""Read verified task outputs from the worker that produced them."""
from __future__ import annotations

import json
from contextvars import ContextVar
from hashlib import sha256

from camel.tasks.task import TaskState

from ..tools.coder_support import code_path
from ..tools.file_tools import MAX_DOC_BYTES
from .acceptance import task_tree


prior_deliveries: ContextVar[tuple] = ContextVar("prior_deliveries", default=())


def result_payload(task):
    research = (getattr(task, 'additional_info', None) or {}).get('research_result')
    if isinstance(research, dict):
        return research
    try:
        return json.loads(getattr(task, 'result', None) or '')
    except (TypeError, ValueError):
        return None


def output_records(task):
    payload = result_payload(task)
    if isinstance(payload, dict) and payload.get('success') is True:
        return payload.get('documents') or payload.get('artifacts', [])
    return ()


def read_verified(runtime, record):
    """Return the path and exact bytes when they still match the result receipt."""
    if runtime is None:
        return None
    try:
        path, name = code_path(runtime, record['path'])
        if not path.is_file() or not 0 <= record['size'] <= MAX_DOC_BYTES:
            return None
        if path.stat().st_size != record['size']:
            return None
        with path.open('rb') as handle:
            data = handle.read(record['size'] + 1)
        if len(data) == record['size'] and sha256(data).hexdigest() == record['sha256']:
            return name, data
    except (OSError, TypeError, ValueError, KeyError):
        return None
    return None


def task_deliveries(task, runtimes):
    for sub in task_tree(task):
        if sub.state != TaskState.DONE:
            continue
        sender = runtimes.get(getattr(sub, 'assigned_worker_id', None))
        for record in output_records(sub):
            verified = read_verified(sender, record)
            if verified is not None:
                name, data = verified
                yield sub, {"agent": sender.agent_id, "path": name, "task_id": sub.id,
                            "sha256": record['sha256'], "size": len(data)}, data


def describe_deliveries(deliveries, runtimes):
    """Record the dependency graph without serializing CAMEL's parent links."""
    graph = {}

    def visit(task):
        if task.id in graph:
            return
        runtime = runtimes.get(task.assigned_worker_id)
        info = task.additional_info or {}
        graph[task.id] = {
            "content": task.content, "result": task.result, "state": task.state.name,
            "agent": runtime.agent_id if runtime else None,
            "dependencies": [dep.id for dep in task.dependencies],
            "info": {key: info[key] for key in (
                "code_manifest", "research_result", "quality_warning", "research_gap",
                "reviewed_research", "reviewed_claims",
            ) if key in info},
        }
        for dependency in task.dependencies:
            visit(dependency)

    for task, _ in deliveries:
        visit(task)
    return {"graph": graph, "files": [record for _, record in deliveries]}


def restore_deliveries(saved, runtimes):
    from camel.tasks import Task

    by_agent = {runtime.agent_id: (worker_id, runtime) for worker_id, runtime in runtimes.items()}
    graph = saved.get("graph", {})
    tasks = {
        key: Task(id=key, content=row["content"], result=row["result"], state=TaskState[row["state"]],
                  assigned_worker_id=by_agent.get(row["agent"], (None, None))[0],
                  additional_info=row["info"])
        for key, row in graph.items()
    }
    for key, task in tasks.items():
        task.dependencies = [tasks[dep] for dep in graph[key]["dependencies"]]
    restored = []
    for record in saved.get("files", []):
        task = tasks.get(record["task_id"])
        _, runtime = by_agent.get(record["agent"], (None, None))
        if task is not None and read_verified(runtime, record) is not None:
            restored.append((task, record))
    return restored
