"""Run fixed Agent2 retrieval operations through the runtime's execution backend."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import re
from time import perf_counter
import uuid

from agent2.models import SearchRequest
from agent2.pages import _validated_url
from agent2.ranking import canonical_url
from agent2.diagnostics import DIAGNOSTIC_FIELDS, valid_backend_diagnostics
from agent2.worker import MAX_INPUT_BYTES, MAX_OUTPUT_BYTES, PROTOCOL, _Plan

from ..sandbox.executor import DockerExecutor, LocalExecutor


_EMPTY_PLAN = {"preferred_domains": [], "deprioritized_domains": []}
_STATUSES = {"success", "partial_success", "no_results", "error"}


def _error(code, message):
    return {"code": code, "message": message}


def _failure(mode, task, code, message, backend, elapsed=0.0):
    error = _error(code, message)
    if mode == "fetch":
        return {"url": task.get("url", "")[:4096], "final_url": "", "status": "error",
                "title": "", "text": "", "truncated": False, "error": error}
    metadata = {"provider": "sandbox", "backend": backend, "is_mock": False,
                "attempts": 0, "requested_top_k": task.get("top_k")}
    if mode == "retrieve":
        metadata.update(candidate_limit=0, pages_attempted=0, pages_succeeded=0,
                        duplicates_removed=0, invalid_removed=0,
                        ranking="weighted_term_coverage", content_is_untrusted=True)
    return {"schema_version": "1.1" if mode == "retrieve" else "1.0",
            "task_id": task.get("task_id", ""), "query": task.get("query", ""),
            "status": "error", "results": [], "errors": [error],
            "execution_time": elapsed, "metadata": metadata}


def _safe_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _valid_errors(errors):
    return isinstance(errors, list) and len(errors) <= 100 and all(
        isinstance(e, dict) and set(e) == {"code", "message"}
        and isinstance(e["code"], str) and e["code"].isidentifier() and len(e["code"]) <= 80
        and isinstance(e["message"], str) and len(e["message"]) <= 1000 for e in errors)


def _valid_result(result, mode, task, max_chars):
    if not isinstance(result, dict):
        return False
    if mode == "fetch":
        if set(result) != {"url", "final_url", "status", "title", "text", "truncated", "error"}:
            return False
        if (result["url"] != task["url"] or result["status"] not in {"success", "error"}
                or type(result["truncated"]) is not bool
                or not isinstance(result["title"], str) or len(result["title"]) > 500
                or not isinstance(result["text"], str) or len(result["text"]) > max_chars
                or not isinstance(result["final_url"], str)):
            return False
        return (bool(result["text"]) and canonical_url(result["final_url"]) is not None
                and result["error"] is None) if result["status"] == "success" else (
                    result["text"] == "" and _valid_errors([result["error"]]))
    if set(result) != {"schema_version", "task_id", "status", "query", "results",
                       "execution_time", "errors", "metadata"}:
        return False
    if (result["schema_version"] != ("1.1" if mode == "retrieve" else "1.0")
            or result["status"] not in _STATUSES or result["task_id"] != task["task_id"]
            or result["query"] != task["query"] or not _safe_number(result["execution_time"])
            or not _valid_errors(result["errors"])):
        return False
    rows, meta = result["results"], result["metadata"]
    common_meta = {"provider", "backend", "is_mock", "attempts", "requested_top_k"}
    extra_meta = {"candidate_limit", "pages_attempted", "pages_succeeded", "duplicates_removed",
                  "invalid_removed", "ranking", "content_is_untrusted"} if mode == "retrieve" else set()
    if (not isinstance(rows, list) or len(rows) > task["top_k"]
            or not isinstance(meta, dict) or not common_meta | extra_meta <= set(meta)
            or set(meta) - common_meta - extra_meta - DIAGNOSTIC_FIELDS
            or not valid_backend_diagnostics(meta)
            or meta["is_mock"] is not False or meta["requested_top_k"] != task["top_k"]
            or not isinstance(meta["provider"], str) or not isinstance(meta["backend"], str)
            or type(meta["attempts"]) is not int or not 0 <= meta["attempts"] <= 3):
        return False
    if mode == "retrieve" and (meta["content_is_untrusted"] is not True
            or meta["ranking"] != "weighted_term_coverage"
            or any(type(meta[key]) is not int or meta[key] < 0 for key in
                   ("candidate_limit", "pages_attempted", "pages_succeeded", "duplicates_removed", "invalid_removed"))):
        return False
    keys = {"title", "url", "snippet"}
    if mode == "retrieve":
        keys |= {"final_url", "text", "truncated", "relevance_score"}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != keys
                or any(not isinstance(row[k], str) for k in ("title", "url", "snippet"))
                or not row["title"].strip() or len(row["title"]) > 500
                or len(row["snippet"]) > 4000 or len(row["url"]) > 4096
                or canonical_url(row["url"]) is None):
            return False
        if mode == "retrieve" and (not isinstance(row["text"], str) or not row["text"].strip()
                or len(row["text"]) > 4000 or canonical_url(row["final_url"]) is None
                or type(row["truncated"]) is not bool or not _safe_number(row["relevance_score"])
                or row["relevance_score"] > 1):
            return False
    return bool(rows) if result["status"] in {"success", "partial_success"} else not rows


@contextmanager
def _request_path(root, request_id, raw, public_read):
    """Create a unique IPC file without following a sibling-agent symlink."""
    root = Path(root)
    base = root / "agent2_requests"
    relative = f"agent2_requests/{request_id}/request.json"
    if os.name == "posix":
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        base_fd = job_fd = None
        try:
            try:
                os.mkdir("agent2_requests", 0o755, dir_fd=root_fd)
            except FileExistsError:
                pass
            base_fd = os.open("agent2_requests", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                              dir_fd=root_fd)
            os.mkdir(request_id, 0o755 if public_read else 0o700, dir_fd=base_fd)
            job_fd = os.open(request_id, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base_fd)
            fd = os.open("request.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o644 if public_read else 0o600, dir_fd=job_fd)
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
            yield relative
        finally:
            if job_fd is not None:
                try:
                    os.unlink("request.json", dir_fd=job_fd)
                finally:
                    os.close(job_fd)
                    os.rmdir(request_id, dir_fd=base_fd)
            if base_fd is not None:
                os.close(base_fd)
            os.close(root_fd)
    else:
        if base.is_symlink():
            raise ValueError("Linked request directory")
        base.mkdir(exist_ok=True)
        job = base / request_id
        job.mkdir()
        path = job / "request.json"
        try:
            with path.open("xb") as stream:
                stream.write(raw)
            yield relative
        finally:
            path.unlink(missing_ok=True)
            job.rmdir()


class SandboxSearchBackend:
    """Docker is the runtime default; only an explicit local backend uses host I/O.

    Each invocation uses a fixed installed worker and unique request identity.
    The worker's stdout is a bounded JSON envelope, never shell instructions.
    Docker startup/timeout failures never trigger a local or network fallback.
    """

    def __init__(self, runtime, history=None):
        self.runtime, self.history = runtime, history

    def run(self, task, *, observations=None):
        return self._call("retrieve", task, observations=observations)

    def search(self, task):
        return self._call("search", task)

    def fetch(self, url, *, max_chars=4000):
        return self._call("fetch", {"url": url}, max_chars=max_chars)

    def _call(self, mode, task, *, observations=None, max_chars=4000):
        started = perf_counter()
        backend = getattr(self.runtime, "backend", "unknown")
        safe_task = {}
        try:
            if mode == "fetch":
                if not isinstance(task.get("url"), str):
                    raise ValueError("Invalid URL")
                _validated_url(task["url"])
                safe_task = dict(task)
            else:
                request = SearchRequest.from_mapping(task)
                if mode == "retrieve" and request.top_k > 5:
                    raise ValueError("At most five research sources")
                safe_task = asdict(request)
            if type(max_chars) is not int or not 1 <= max_chars <= 100000 \
                    or observations is not None and not isinstance(observations, list):
                raise ValueError("Invalid options")
        except Exception:
            return _failure(mode, safe_task, "INVALID_REQUEST", "Invalid search worker request.", backend)
        def fail(code, message):
            return _failure(mode, safe_task, code, message, backend, perf_counter() - started)
        if not self.runtime.config.network or not self.runtime.policy.cfg.network:
            return fail("NETWORK_DISABLED", "Network access is disabled for this runtime.")
        if backend not in {"docker", "local"}:
            return fail("SANDBOX_CONFIG_ERROR", "Choose the docker or explicit local backend.")
        timeout = self.runtime.policy.cfg.timeout_s
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 300:
            return fail("SANDBOX_CONFIG_ERROR", "Sandbox timeout must be in (0, 300] seconds.")
        warning = None
        plan = dict(_EMPTY_PLAN)
        if mode == "retrieve" and self.history is not None:
            try:
                history_plan = self.history.plan(safe_task["query"])
                if not isinstance(history_plan, dict):
                    raise ValueError("Invalid history plan")
                # History also reports local metrics (episodes_considered).
                # Only domain hints cross the worker boundary.
                plan = _Plan({key: history_plan[key] for key in _EMPTY_PLAN}).value
            except Exception:
                warning = _error("HISTORY_READ_ERROR", "Search history was unavailable; using default candidate order.")
        request_id = uuid.uuid4().hex
        payload = {"protocol": PROTOCOL, "request_id": request_id, "mode": mode,
                   "task": safe_task, "history_plan": plan, "max_chars": max_chars,
                   "budget": max(0.05, timeout - min(2.0, timeout / 5))}
        try:
            raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(raw) > MAX_INPUT_BYTES:
                return fail("INVALID_REQUEST", "Search worker request exceeds its byte limit.")
            executor = self.runtime.executor
            expected = DockerExecutor if backend == "docker" else LocalExecutor
            if not isinstance(executor, expected):
                return fail("SANDBOX_CONFIG_ERROR", "Runtime backend and executor do not match.")
            with _request_path(self.runtime.workspace.root, request_id, raw, backend == "docker") as relative:
                args = [executor.python_executable, "-I"]
                if backend == "docker":
                    args += ["-m", "agent2.worker"]
                else:
                    import agent2.worker
                    args += [str(Path(agent2.worker.__file__).resolve())]
                args += ["--request", relative]
                outcome = executor.run_argv(args, timeout=timeout)
            if outcome.timed_out:
                return fail("SANDBOX_TIMEOUT", "Search worker exceeded its execution timeout.")
            if not outcome.ok:
                return fail("SANDBOX_WORKER_ERROR", "Search worker failed; check the configured worker image.")
            if not isinstance(outcome.stdout, str) or len(outcome.stdout.encode("utf-8")) > MAX_OUTPUT_BYTES:
                return fail("INVALID_WORKER_RESPONSE", "Search worker returned an invalid response.")
            envelope = json.loads(outcome.stdout)
            if (not isinstance(envelope, dict) or set(envelope) != {
                    "protocol", "request_id", "mode", "result", "observations"}
                    or envelope["protocol"] != PROTOCOL or envelope["request_id"] != request_id
                    or envelope["mode"] != mode
                    or not _valid_result(envelope["result"], mode, safe_task, max_chars)):
                raise ValueError("Invalid worker result")
            actual = envelope["observations"]
            if not isinstance(actual, list) or len(actual) > 40 or any(
                not isinstance(row, dict) or set(row) != {"url", "success", "error_code"}
                or canonical_url(row["url"]) is None or type(row["success"]) is not bool
                or not isinstance(row["error_code"], str) or len(row["error_code"]) > 80
                or row["error_code"] and not row["error_code"].isidentifier()
                for row in actual):
                raise ValueError("Invalid observations")
            if observations is not None:
                observations.extend(actual)
            result = envelope["result"]
            if mode != "fetch":
                result["execution_time"] = perf_counter() - started
            if warning is not None:
                result["errors"].append(warning)
                if result["status"] == "success":
                    result["status"] = "partial_success"
            return result
        except (ValueError, TypeError, KeyError):
            return fail("INVALID_WORKER_RESPONSE", "Search worker returned an invalid response.")
        except Exception:
            return fail("SANDBOX_UNAVAILABLE", "Search sandbox could not run; no host fallback was used.")
