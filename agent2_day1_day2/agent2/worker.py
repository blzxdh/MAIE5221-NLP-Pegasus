"""Fixed search worker. It accepts data only; it never executes model output."""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sys

# ``python -I /trusted/package/worker.py`` supports explicit local debugging.
# The inserted directory comes from this installed source, never a request field.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent2.models import SearchRequest
from agent2.pages import PageFetcher, _validated_url
from agent2.retrieval import RetrievalAgent
from agent2.search import WebSearchAgent

PROTOCOL = "agent2-worker-v1"
MAX_INPUT_BYTES = 65536
MAX_OUTPUT_BYTES = 1_000_000


def _request_file(relative):
    """Read only our generated request path; refuse links at each component."""
    if not isinstance(relative, str) or not re.fullmatch(
            r"agent2_requests/[0-9a-f]{32}/request\.json", relative):
        raise ValueError("Invalid worker request path")
    parts = Path(relative).parts
    if os.name == "posix":
        directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                raw = stream.read(MAX_INPUT_BYTES + 1)
        finally:
            os.close(directory)
    else:
        # Windows local debugging: reject existing links, then open the file.
        path = Path.cwd()
        for part in parts:
            path /= part
            if path.is_symlink():
                raise ValueError("Linked request path")
        with path.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("Worker input exceeds limit")
    return json.loads(raw)


def _domains(value):
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError("Invalid domain strategy")
    def valid(host):
        if not isinstance(host, str) or not host or len(host) > 253 or "%" in host:
            return False
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host)) and ".." not in host
    if any(not valid(host) for host in value):
        raise ValueError("Invalid domain strategy")
    return list(value)


class _Plan:
    def __init__(self, value):
        if not isinstance(value, dict) or set(value) != {"preferred_domains", "deprioritized_domains"}:
            raise ValueError("Invalid strategy fields")
        self.value = {key: _domains(hosts) for key, hosts in value.items()}

    def plan(self, query):
        return self.value


def execute(payload):
    """Validate one request and return its JSON envelope (injectable in tests)."""
    if not isinstance(payload, dict) or set(payload) != {
            "protocol", "request_id", "mode", "task", "budget", "history_plan", "max_chars"}:
        raise ValueError("Invalid worker request")
    if payload["protocol"] != PROTOCOL or not isinstance(payload["request_id"], str) \
            or not re.fullmatch(r"[0-9a-f]{32}", payload["request_id"]):
        raise ValueError("Invalid worker protocol")
    mode = payload["mode"]
    budget = payload["budget"]
    if mode not in {"retrieve", "search", "fetch"} or type(budget) not in (int, float) \
            or not math.isfinite(budget) or not 0 < budget <= 300:
        raise ValueError("Invalid mode or budget")
    max_chars = payload["max_chars"]
    if type(max_chars) is not int or not 1 <= max_chars <= 100000:
        raise ValueError("Invalid page limit")
    plan = _Plan(payload["history_plan"])
    task = payload["task"]
    observations = []
    if mode == "fetch":
        if not isinstance(task, dict) or set(task) != {"url"}:
            raise ValueError("Invalid page request")
        _validated_url(task["url"])
        result = PageFetcher(timeout=min(10, budget), max_chars=max_chars).fetch(task["url"])
    else:
        request = SearchRequest.from_mapping(task)
        if mode == "search":
            result = WebSearchAgent(timeout=min(10, budget), max_retries=1).run(task)
        else:
            if request.top_k > 5:
                raise ValueError("Retrieval worker allows at most five sources")
            result = RetrievalAgent(timeout=min(10, budget), max_chars=4000,
                                    candidate_limit=10, total_timeout=budget,
                                    history=plan).run(task, observations=observations)
        # Provider result fields do not need to be unbounded across a process boundary.
        for row in result["results"]:
            row["title"] = row["title"][:500]
            row["snippet"] = row["snippet"][:4000]
    return {"protocol": PROTOCOL, "request_id": payload["request_id"], "mode": mode,
            "result": result, "observations": observations}


def main(argv=None):
    # Keep JSON pipes UTF-8 on Windows as well as Linux.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Run one fixed Agent2 search operation")
    parser.add_argument("--request", required=True)
    args = parser.parse_args(argv)
    try:
        payload = _request_file(args.request)
        if payload.get("request_id") != Path(args.request).parent.name:
            raise ValueError("Request identity mismatch")
        encoded = json.dumps(execute(payload), ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise ValueError("Worker output exceeds limit")
        print(encoded)
        return 0
    except Exception:
        # Never echo file paths, transport exceptions, or environment secrets.
        print("Agent2 worker could not complete the request.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
