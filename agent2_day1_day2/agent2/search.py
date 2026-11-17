"""Search validation, result normalization, timing, and error handling."""

from collections.abc import Mapping
import math
from time import perf_counter, sleep
from typing import Any
from urllib.parse import urlsplit

from .models import SearchRequest
from .diagnostics import public_backend_diagnostics, safe_error_message
from .providers import DDGSProvider, ProviderError, SearchProvider, SearchResults


def _normalize(row: Any) -> dict[str, str]:
    if not isinstance(row, Mapping):
        raise ValueError("Result must be an object.")
    title = row.get("title")
    url = row.get("href", row.get("url"))
    snippet = row.get("body", row.get("snippet", ""))
    if not all(isinstance(value, str) for value in (title, url, snippet)):
        raise ValueError("Result fields must be strings.")
    title, url, snippet = title.strip(), url.strip(), snippet.strip()
    if not title or not url or any(char.isspace() for char in url):
        raise ValueError("Missing title or invalid URL.")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Result URL must use HTTP or HTTPS.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Result URL must not contain credentials.")
    return {"title": title, "url": url, "snippet": snippet}


class WebSearchAgent:
    """A thin synchronous adapter; full LLM agent behavior comes after Day 2."""

    def __init__(self, provider: SearchProvider | None = None, timeout: float = 10, max_retries: int = 1):
        self.provider = provider if provider is not None else DDGSProvider()
        self.timeout = timeout
        self.max_retries = max_retries

    def run(self, task: Mapping[str, Any]) -> dict[str, Any]:
        started = perf_counter()
        response: dict[str, Any] = {
            "schema_version": "1.0",
            "task_id": "",
            "status": "error",
            "query": "",
            "results": [],
            "execution_time": 0.0,
            "errors": [],
            "metadata": {
                "provider": self.provider.name,
                "backend": self.provider.backend,
                "is_mock": self.provider.is_mock,
                "attempts": 0,
                "requested_top_k": None,
            },
        }
        if isinstance(task, Mapping):
            for key, limit in (("task_id", 200), ("query", 500)):
                value = task.get(key)
                if isinstance(value, str) and len(value) <= limit:
                    response[key] = value.strip() if key == "query" else value
        try:
            request = SearchRequest.from_mapping(task)
        except ValueError as exc:
            response["errors"].append({"code": "INVALID_REQUEST", "message": str(exc)})
            response["execution_time"] = perf_counter() - started
            return response
        response["task_id"] = request.task_id
        response["query"] = request.query
        response["metadata"]["requested_top_k"] = request.top_k
        if (
            type(self.timeout) not in (int, float)
            or not math.isfinite(self.timeout)
            or not 0 < self.timeout <= 60
            or type(self.max_retries) is not int
            or not 0 <= self.max_retries <= 2
        ):
            response["errors"].append({"code": "INVALID_CONFIG", "message": "timeout must be in (0, 60]; max_retries must be 0, 1, or 2."})
            response["execution_time"] = perf_counter() - started
            return response
        try:
            rows = self._search(request, response)
            if not isinstance(rows, list):
                raise ProviderError("INVALID_RESPONSE", "Search provider returned an invalid response.")
            for index, row in enumerate(rows):
                try:
                    result = _normalize(row)
                except (ValueError, TypeError):
                    response["errors"].append({"code": "INVALID_RESULT", "message": f"Skipped invalid search result at index {index}."})
                    continue
                response["results"].append(result)
                if len(response["results"]) == request.top_k:
                    break
            if response["results"]:
                response["status"] = "partial_success" if response["errors"] else "success"
            else:
                response["status"] = "error" if response["errors"] else "no_results"
        except ProviderError as exc:
            code = exc.code if isinstance(exc.code, str) and exc.code.isidentifier() and len(exc.code) <= 80 else "PROVIDER_ERROR"
            response["errors"].append({"code": code, "message": safe_error_message(exc.message)})
        except Exception:
            # Keep provider details, URLs with secrets, and tracebacks out of agent messages.
            response["errors"].append({"code": "PROVIDER_ERROR", "message": "Search provider failed unexpectedly."})
        response["execution_time"] = perf_counter() - started
        return response

    def _search(self, request: SearchRequest, response: dict[str, Any]) -> list[dict[str, Any]]:
        for attempt in range(self.max_retries + 1):
            response["metadata"]["attempts"] += 1
            try:
                rows = self.provider.search(request.query, request.top_k, self.timeout)
                if isinstance(rows, SearchResults):
                    self._provider_diagnostics(response, rows.diagnostics)
                return rows
            except ProviderError as exc:
                if exc.diagnostics is not None:
                    self._provider_diagnostics(response, exc.diagnostics)
                if not exc.retryable or attempt == self.max_retries:
                    raise
                sleep(0.25 * (2 ** attempt))
        raise AssertionError("Unreachable retry state")

    @staticmethod
    def _provider_diagnostics(response, diagnostics):
        diagnostics = public_backend_diagnostics(diagnostics)
        metadata = response["metadata"]
        metadata["backend"] = diagnostics["backend"]
        metadata["configured_backend"] = diagnostics["configured_backend"]
        metadata.setdefault("backend_attempts", []).extend(diagnostics["backend_attempts"])


def web_search(query: str, top_k: int = 5, *, provider: SearchProvider | None = None,
               timeout: float = 10, max_retries: int = 1) -> dict[str, Any]:
    """Return one JSON-ready response, including failures and elapsed seconds."""
    return WebSearchAgent(provider, timeout, max_retries).run({"query": query, "top_k": top_k})
