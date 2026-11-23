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
