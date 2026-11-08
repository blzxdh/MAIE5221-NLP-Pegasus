"""Live DDGS adapter and an explicitly selected offline demo."""

from typing import Any, Protocol


class ProviderError(Exception):
    """A provider failure with a safe, caller-facing message."""

    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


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


class DDGSProvider:
    """Use one backend; no LLM, key, or automatic mock fallback."""

    name = "ddgs"
    is_mock = False

    def __init__(self, backend: str = "duckduckgo"):
        self.backend = backend

    def search(self, query: str, top_k: int, timeout: float) -> list[dict[str, Any]]:
        try:
            from ddgs import DDGS
            from ddgs.engines import ENGINES
            from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
        except ImportError:
            raise ProviderError(
                "DEPENDENCY_MISSING", "Install dependencies with: python -m pip install -r requirements.txt"
            ) from None
        if not isinstance(self.backend, str) or self.backend not in ENGINES.get("text", {}):
            raise ProviderError("INVALID_CONFIG", "Search backend must name one enabled DDGS text engine.")
        try:
            searcher = DDGS(timeout=timeout)
            # Pinned DDGS 9.16.1 caches these instances and reuses them in text().
            # Wrap only this call's transport; never patch a global DDGS class.
            engines = searcher._get_engines("text", self.backend)
            if len(engines) != 1 or engines[0].name != self.backend:
                raise ProviderError("INVALID_CONFIG", "Search backend did not select exactly one requested engine.")
            checked_client = _StatusCheckedClient(engines[0].http_client)
            engines[0].http_client = checked_client
            try:
                rows = searcher.text(
                    query, max_results=top_k, backend=self.backend, safesearch="moderate"
                )
            except Exception:
                checked_client.raise_if_failed()
                raise
            # DDGS joins late futures but can omit their exceptions/results.
            checked_client.raise_if_failed()
            return rows
        except TimeoutException:
            raise ProviderError("TIMEOUT", "Search request timed out.", retryable=True) from None
        except RatelimitException:
            raise ProviderError("RATE_LIMITED", "Search provider is rate limited. Try again later.") from None
        except DDGSException as exc:
            # A successful response with no parsed results may still be empty.
            if str(exc).strip() == "No results found.":
                return []
            raise ProviderError("PROVIDER_ERROR", "Search provider failed. Check network access or try later.") from None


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
