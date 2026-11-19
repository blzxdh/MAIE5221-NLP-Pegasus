"""Optional hosted retrieval. The key is used only for the fixed provider URL."""
from __future__ import annotations

import math
import os
from time import perf_counter

import httpx
from agent2.ranking import canonical_url


class DeepSeekRetrieval:
    endpoint = "https://api.deepseek.com/v1/tools/search"

    def __init__(self, sandbox):
        self.sandbox = sandbox

    def run(self, task, *, observations=None):
        started = perf_counter()
        runtime = self.sandbox.runtime
        if not runtime.config.network or not runtime.policy.cfg.network:
            return self.sandbox.run(task, observations=observations)
        key = os.getenv("DEEPSEEK_API_KEY")
        if not key:
            return self.sandbox.run(task, observations=observations)
        rows = []
        code = ""
        try:
            with httpx.Client(timeout=25, follow_redirects=False) as client:
                response = client.post(self.endpoint, headers={"Authorization": f"Bearer {key}"},
                                       json={"query": task["query"].strip()[:128],
                                             "count": min(12, task["top_k"] + 4), "need_content": True})
                response.raise_for_status()
                rows = self._pages(response.json()["results"], task["top_k"])
        except httpx.HTTPStatusError as error:
            code = "RATE_LIMITED" if error.response.status_code == 429 else "HTTP_ERROR"
        except httpx.TimeoutException:
            code = "TIMEOUT"
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            code = "PROVIDER_ERROR"
        attempt = {"backend": "deepseek", "status": "error" if code else "success" if rows else "no_results",
                   "code": code, "message": "DeepSeek retrieval failed." if code else "",
                   "duration_s": perf_counter() - started}
        if rows:
            return {"status": "success", "results": rows, "errors": [],
                    "metadata": {"is_mock": False, "backend": "deepseek", "configured_backend": "deepseek",
                                 "backend_attempts": [attempt]}}
        result = self.sandbox.run(task, observations=observations)
        metadata = result["metadata"]
        metadata.update(configured_backend="deepseek",
                        backend_attempts=[attempt, *metadata.get("backend_attempts", [])][:12])
        return result

    @staticmethod
    def _pages(results, limit):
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
            if len(rows) == limit:
                break
        return rows
