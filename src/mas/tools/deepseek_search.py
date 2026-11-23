"""Optional hosted retrieval. The key is used only for the fixed provider URL."""
from __future__ import annotations

from datetime import date, timedelta
import math
import os
from time import perf_counter, sleep

import httpx
from agent2.event_dates import event_source_key, occurrence_candidates
from agent2.ranking import canonical_url


class DeepSeekRetrieval:
    endpoint = "https://api.deepseek.com/v1/tools/search"

    def __init__(self, sandbox):
        self.sandbox = sandbox

    def run_event_fallback(self, task, *, observations=None):
        return self.sandbox.run(task, observations=observations)

    def run(self, task, *, observations=None, event_window=None):
        started = perf_counter()
        runtime = self.sandbox.runtime
        if not runtime.config.network or not runtime.policy.cfg.network:
            return self.sandbox.run(task, observations=observations)
        key = os.getenv("DEEPSEEK_API_KEY")
        if not key:
            return self.sandbox.run(task, observations=observations)
        rows, attempts = [], []
        query = task["query"].strip()
        if event_window:
            earliest = date.fromisoformat(event_window[0]) - timedelta(days=1)
            date_filter = f" after:{earliest.isoformat()}"
            query = query[:128 - len(date_filter)] + date_filter
        with httpx.Client(follow_redirects=False) as client:
            for delay in (0, 0.25, 0.75):
                remaining = started + 28 - perf_counter() - delay
                if remaining <= 0:
                    break
                if delay:
                    sleep(delay)
                attempt_started = perf_counter()
                code, retry = "", False
                try:
                    response = client.post(self.endpoint, headers={"Authorization": f"Bearer {key}"},
                                           json={"query": query[:128], "count": min(12, task["top_k"] + 4),
                                                 "need_content": True}, timeout=min(10, remaining))
                    response.raise_for_status()
                    rows = self._pages(response.json()["results"], task["top_k"], event_window=event_window)
                except httpx.HTTPStatusError as error:
                    status = error.response.status_code
                    code = "RATE_LIMITED" if status == 429 else "HTTP_ERROR"
                    retry = status == 429 or 500 <= status < 600
                except httpx.TimeoutException:
                    code, retry = "TIMEOUT", True
                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                    code = "PROVIDER_ERROR"
                attempts.append({"backend": "deepseek", "status": "error" if code else "success" if rows else "no_results",
                                 "code": code, "message": "DeepSeek retrieval failed." if code else "",
                                 "duration_s": perf_counter() - attempt_started})
                if not retry:
                    break
        if rows:
            return {"status": "success", "results": rows, "errors": [],
                    "metadata": {"is_mock": False, "backend": "deepseek", "configured_backend": "deepseek",
                                 "backend_attempts": attempts}}
        result = self.sandbox.run(task, observations=observations)
        metadata = result["metadata"]
        metadata.update(configured_backend="deepseek",
                        backend_attempts=[*attempts, *metadata.get("backend_attempts", [])][:12])
        return result

    @staticmethod
    def _pages(results, limit, *, event_window=None):
        rows, seen = [], set()
        for row in results:
            if not isinstance(row, dict):
                continue
            title, url, content = (row.get(k) for k in ("title", "url", "content"))
            if not all(isinstance(x, str) and x.strip() for x in (title, url, content)) or len(url) > 4096:
                continue
            canonical = canonical_url(url)
            if canonical is None or canonical in seen:
                continue
            seen.add(canonical)
            score = row.get("rerank_score")
            relevance = max(0.0, min(1.0, score / 3)) if type(score) in (float, int) and math.isfinite(score) else 0.0
            rows.append({"title": title[:500], "url": url, "final_url": url,
                         "text": content[:4000], "truncated": len(content) > 4000,
                         "relevance_score": relevance})
            if not event_window and len(rows) == limit:
                break
        if event_window:
            rows.sort(key=lambda row: not occurrence_candidates([dict(row, source_id="S1")], event_window))
            unique = {}
            for row in rows:
                unique.setdefault(event_source_key(row['final_url']), row)
            rows = list(unique.values())
        return rows[:limit]
