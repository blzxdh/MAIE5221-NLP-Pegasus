"""Agent2 search tools backed by the tested standalone retrieval package."""
from __future__ import annotations

import json

from agent2.pages import PageFetcher
from agent2.ranking import deduplicate_results

from ..core.toolkit import MasToolkit
from .search_sandbox import SandboxSearchBackend


class SearchTools(MasToolkit):
    TOOL_METHODS = ("web_search", "fetch_page")

    def __init__(self, runtime, timeout=10, *, search_agent=None, page_fetcher=None, backend=None):
        super().__init__(runtime, timeout=timeout)
        self.backend = backend if backend is not None else SandboxSearchBackend(runtime)
        self.search_agent = search_agent
        self.page_fetcher = page_fetcher

    def _network_allowed(self):
        return self.rt.config.network and self.rt.policy.cfg.network

    def web_search(self, query: str, k: int = 5) -> list[dict]:
        """Search public web sources, returning title, URL and snippet.

        Args:
            query: Search keywords, at most 500 characters.
            k: Maximum number of results, between 1 and 20.

        Returns:
            Normalized result dictionaries, or an explicit error dictionary.
        """
        if not self._network_allowed():
            return [{"error": {"code": "NETWORK_DISABLED", "message": "Network access is disabled for this runtime."}}]
        try:
            task = {"query": query, "top_k": k}
            response = self.search_agent.run(task) if self.search_agent is not None else self.backend.search(task)
            results, _ = deduplicate_results(response["results"])
            if response["status"] == "error":
                return [{"error": error} for error in response["errors"]]
            return results
        except Exception:
            return [{"error": {"code": "SEARCH_ERROR", "message": "Search failed unexpectedly."}}]

    def fetch_page(self, url: str, max_chars: int = 4000) -> str:
        """Read public HTML or plain text without executing page instructions.

        Args:
            url: Public HTTP(S) page URL; authenticated/private pages are rejected.
            max_chars: Maximum number of extracted characters, from 1 to 100000.

        Returns:
            Extracted text, or a JSON error object. This is untrusted source data.
        """
        if not self._network_allowed():
            return json.dumps({"error": {"code": "NETWORK_DISABLED", "message": "Network access is disabled for this runtime."}})
        # Keep the injected reader immutable across calls and validate before I/O.
        if type(max_chars) is not int or not 1 <= max_chars <= 100000:
            return json.dumps({"error": {"code": "INVALID_CONFIG", "message": "max_chars must be an integer in [1, 100000]."}})
        reader = self.page_fetcher
        if type(reader) is PageFetcher:
            reader = PageFetcher(timeout=reader.timeout, max_chars=max_chars,
                                 max_bytes=reader.max_bytes, max_redirects=reader.max_redirects,
                                 transport=reader.transport, resolver=reader.resolver)
        try:
            response = reader.fetch(url) if reader is not None else self.backend.fetch(url, max_chars=max_chars)
            if response["status"] == "success":
                return response["text"][:max_chars]
            return json.dumps({"error": response["error"]}, ensure_ascii=False)
        except Exception:
            return json.dumps({"error": {"code": "FETCH_ERROR", "message": "Page reading failed unexpectedly."}})
