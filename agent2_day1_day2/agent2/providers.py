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


class DDGSProvider:
    """Use one backend; no LLM, key, or automatic mock fallback."""

    name = "ddgs"
    is_mock = False

    def __init__(self, backend: str = "duckduckgo"):
        self.backend = backend

    def search(self, query: str, top_k: int, timeout: float) -> list[dict[str, Any]]:
        try:
            from ddgs import DDGS
            from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
        except ImportError:
            raise ProviderError(
                "DEPENDENCY_MISSING", "Install dependencies with: python -m pip install -r requirements.txt"
            ) from None
        try:
            return DDGS(timeout=timeout).text(
                query, max_results=top_k, backend=self.backend, safesearch="moderate"
            )
        except TimeoutException:
            raise ProviderError("TIMEOUT", "Search request timed out.", retryable=True) from None
        except RatelimitException:
            raise ProviderError("RATE_LIMITED", "Search provider is rate limited. Try again later.") from None
        except DDGSException as exc:
            # DDGS raises this exact message for a completed search with no results.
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
