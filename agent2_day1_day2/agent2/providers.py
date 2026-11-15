"""Live DDGS adapter and an explicitly selected offline demo."""

import math
from time import perf_counter
from typing import Any, Protocol


class ProviderError(Exception):
    """A provider failure with a safe, caller-facing message."""

    def __init__(self, code: str, message: str, retryable: bool = False, *, diagnostics=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.diagnostics = diagnostics


class SearchProvider(Protocol):
    name: str
    backend: str
    is_mock: bool

    def search(self, query: str, top_k: int, timeout: float) -> list[dict[str, Any]]:
        ...


class _StatusCheckedClient:
    """Keep HTTP failures visible before DDGS turns them into empty results."""

    def __init__(self, wrapped):
        self._wrapped = wrapped
        self._failure = None

    @property
    def client(self):
        return self._wrapped.client

    def request(self, *args, **kwargs):
        response = self._wrapped.request(*args, **kwargs)
        status = response.status_code
        if type(status) is not int:
            failure = ProviderError("INVALID_RESPONSE", "Search provider returned an invalid HTTP status.")
        elif status == 429:
            failure = ProviderError("RATE_LIMITED", "Search provider returned HTTP 429. Try again later.")
        elif status == 403:
            failure = ProviderError("HTTP_FORBIDDEN", "Search provider refused the request (HTTP 403).")
        elif status != 200:
            failure = ProviderError("HTTP_ERROR", f"Search provider returned HTTP {status}.")
        else:
            return response
        # This transport belongs to one search, never to a shared provider.
        if self._failure is None:
            self._failure = failure
        raise failure

    def raise_if_failed(self):
        if self._failure is not None:
            raise self._failure from None

    def get(self, url, *args, **kwargs):
        return self.request("GET", url, *args, **kwargs)

    def post(self, url, *args, **kwargs):
        return self.request("POST", url, *args, **kwargs)


class SearchResults(list):
    """List-compatible results with diagnostics owned by this call, not the provider."""

    def __init__(self, rows, diagnostics):
        super().__init__(rows)
        self.diagnostics = diagnostics


class DDGSProvider:
    """Try independent search services once each within one soft time budget.

    Explicit backend names still select exactly one service. The default auto
    policy never changes proxy settings, solves challenges, or retries a blocked
    service. A Docker worker supplies the hard process timeout around DDGS.
    """

    name = "ddgs"
    is_mock = False
    DEFAULT_BACKENDS = ("duckduckgo", "brave", "yahoo", "startpage")

    def __init__(self, backend: str = "auto"):
        self.backend = backend

    def search(self, query: str, top_k: int, timeout: float) -> list[dict[str, Any]]:
        try:
            from ddgs.engines import ENGINES
        except ImportError:
            raise ProviderError(
                "DEPENDENCY_MISSING", "Install dependencies with: python -m pip install -r requirements.txt"
            ) from None
        enabled = ENGINES.get("text", {})
        if self.backend == "auto":
            backends = [name for name in self.DEFAULT_BACKENDS if name in enabled]
        elif isinstance(self.backend, str) and self.backend in enabled:
            backends = [self.backend]
        else:
            backends = []
        if not backends:
            raise ProviderError("INVALID_CONFIG", "Search backend must be auto or one enabled DDGS text engine.")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise ProviderError("INVALID_CONFIG", "Search timeout must be in (0, 60].")
        started = perf_counter()
        deadline = started + timeout
        attempts = []
        last_error = None
        for index, backend in enumerate(backends):
            attempt_started = perf_counter()
            remaining = deadline - attempt_started
            if remaining <= 0:
                # Never erase a real HTTP error just because its call consumed
                # the budget. Its diagnostics explain why the task failed.
                if last_error is None:
                    last_error = ProviderError("BUDGET_EXHAUSTED", "The search time budget was exhausted.")
                break
            # Reserve time for remaining services, rather than allowing the
            # first timeout to consume every fallback opportunity.
            budget = (remaining / (len(backends) - index) if self.backend == "auto" else timeout)
            try:
                rows = self._search_one(query, top_k, budget, backend)
                if not isinstance(rows, list):
                    raise ProviderError("INVALID_RESPONSE", "Search provider returned an invalid response.")
                attempts.append({"backend": backend, "status": "success" if rows else "no_results",
                                 "code": "", "message": "",
                                 "duration_s": max(0.0, perf_counter() - attempt_started)})
                if rows:
                    return SearchResults(rows, self._diagnostics(backend, attempts))
            except ProviderError as exc:
                attempts.append({"backend": backend, "status": "error", "code": exc.code,
                                 "message": exc.message,
                                 "duration_s": max(0.0, perf_counter() - attempt_started)})
                last_error = exc
                if exc.code in {"INVALID_CONFIG", "DEPENDENCY_MISSING"}:
                    break
        selected = attempts[-1]["backend"] if attempts else self.backend
        diagnostics = self._diagnostics(selected, attempts)
        if last_error is not None:
            # The auto policy already exhausted each service once. In particular,
            # do not let the outer retry loop revisit a rate-limited service.
            raise ProviderError(last_error.code, last_error.message,
                                retryable=last_error.retryable and self.backend != "auto",
                                diagnostics=diagnostics) from None
        return SearchResults([], diagnostics)

    def _diagnostics(self, backend, attempts):
        return {"backend": backend, "configured_backend": self.backend,
                "backend_attempts": attempts}

    @staticmethod
    def _search_one(query, top_k, timeout, backend):
        try:
            from ddgs import DDGS
            from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
        except ImportError:
            raise ProviderError(
                "DEPENDENCY_MISSING", "Install dependencies with: python -m pip install -r requirements.txt"
            ) from None
        try:
            searcher = DDGS(timeout=timeout)
            # Pinned DDGS 9.16.1 caches these instances and reuses them in text().
            # Wrap only this call's transport; never patch a global DDGS class.
            engines = searcher._get_engines("text", backend)
            if len(engines) != 1 or engines[0].name != backend:
                raise ProviderError("INVALID_CONFIG", "Search backend did not select exactly one requested engine.")
            checked_client = _StatusCheckedClient(engines[0].http_client)
            engines[0].http_client = checked_client
            try:
                rows = searcher.text(query, max_results=top_k, backend=backend, safesearch="moderate")
            except Exception:
                checked_client.raise_if_failed()
                raise
            # DDGS joins late futures but can omit their exceptions/results.
            checked_client.raise_if_failed()
            return rows
        except ProviderError:
            raise
        except TimeoutException:
            raise ProviderError("TIMEOUT", "Search request timed out.", retryable=True) from None
        except RatelimitException:
            raise ProviderError("RATE_LIMITED", "Search provider is rate limited. Try again later.") from None
        except DDGSException as exc:
            if str(exc).strip() == "No results found.":
                return []
            raise ProviderError("PROVIDER_ERROR", "Search provider failed. Check network access or try later.") from None
        except Exception:
            raise ProviderError("PROVIDER_ERROR", "Search provider failed unexpectedly.") from None


class MockProvider:
    """Fixed example rows for interface checks, not real search evidence."""

    name = "mock"
    backend = "fixture"
    is_mock = True

    def search(self, query: str, top_k: int, timeout: float) -> list[dict[str, str]]:
        return [
            {
                "title": "DEMO ONLY: Agent memory example",
                "href": "https://example.com/agent-memory",
                "body": "Fixed offline fixture. This is not a retrieved article or a real search result.",
            },
            {
                "title": "DEMO ONLY: Multi-agent collaboration example",
                "href": "https://example.com/multi-agent",
                "body": "Used only to check the Agent1-to-Agent2 JSON interface.",
            },
        ][:top_k]
