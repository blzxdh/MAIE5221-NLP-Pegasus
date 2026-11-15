"""Explicit local retrieval using DeepSeek Search's supplied page content.

This adapter makes one authenticated request, with no retry or fetch fallback.
It does not load .env files or pass a key to the sandbox worker. The read budget
is cooperative: socket operations and OS name resolution can overrun it.
The search credential is independent of the model provider: HKGAI may generate
queries and summaries, but HKGAI_API_KEY is never sent to DeepSeek Search.
"""

import json
import math
import os
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .models import SearchRequest
from .ranking import canonical_url, rank_results


_ENDPOINT = "https://api.deepseek.com/v1/tools/search"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
PROVENANCE = {
    "provider": "deepseek",
    "content_field": "search.content",
    "url_kind": "provider_reported",
    "final_url_verified": False,
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        # Never forward the bearer credential to a redirect target.
        return None


class _RetrievalError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _error(code, message):
    return {"code": code, "message": message}


class DeepSeekRetrievalAgent:
    """Return bounded, provider-supplied evidence for local research only.

    ``final_url`` is deliberately unknown. Search reports a source URL but does
    not report or verify the final redirect destination. Only its ``content``
    field is accepted as evidence, never ``summary`` or ``snippet``.

    ``opener`` is an injection point for offline tests. Production always uses
    the fixed HTTPS endpoint, standard certificate verification and no redirects.
    """

    def __init__(self, *, api_key=None, timeout=30, total_timeout=45,
                 max_chars=4000, max_response_bytes=_MAX_RESPONSE_BYTES, opener=None):
        self._api_key = api_key
        self.timeout = timeout
        self.total_timeout = total_timeout
        self.max_chars = max_chars
        self.max_response_bytes = max_response_bytes
        self._opener = opener

    def run(self, task):
        started = perf_counter()
        response = {
            "status": "error", "results": [], "errors": [],
            "metadata": {"is_mock": False, "provider": "deepseek",
                         "content_is_untrusted": True,
                         "ranking": "weighted_term_coverage"},
            "execution_time": 0.0,
        }
        try:
            request = SearchRequest.from_mapping(task)
            if len(request.query) > 128 or request.top_k > 5:
                raise ValueError("DeepSeek requires query length <=128 and top_k <=5.")
        except ValueError:
            response["errors"].append(_error(
                "INVALID_REQUEST", "Use a non-empty query of at most 128 characters and top_k from 1 to 5."))
            return self._finish(response, started)
        if not self._valid_config():
            response["errors"].append(_error("INVALID_CONFIG", "Invalid retrieval size or timeout configuration."))
            return self._finish(response, started)
        key = self._api_key if self._api_key is not None else os.environ.get("DEEPSEEK_API_KEY", "")
        if not isinstance(key, str) or not key.strip():
            response["errors"].append(_error(
                "MISSING_API_KEY", "DEEPSEEK_API_KEY is required for DeepSeek Search; HKGAI model credentials cannot authenticate this search service."))
            return self._finish(response, started)
        key = key.strip()
        if any(char.isspace() or ord(char) < 32 or ord(char) > 126 for char in key):
            response["errors"].append(_error("INVALID_API_KEY", "The API key contains invalid characters."))
            return self._finish(response, started)
        try:
            payload = self._search(request.query, request.top_k, key, started + self.total_timeout)
            if (not isinstance(payload, dict) or not isinstance(payload.get("results"), list)
                    or len(payload["results"]) > request.top_k):
                raise _RetrievalError("INVALID_RESPONSE", "Search returned an invalid result list.")
            candidates = []
            for row in payload["results"]:
                if (not isinstance(row, dict) or not isinstance(row.get("title"), str)
                        or not row["title"].strip() or not isinstance(row.get("url"), str)
                        or len(row["url"]) > 4096 or canonical_url(row["url"]) is None):
                    response["errors"].append(_error("INVALID_SOURCE", "Skipped invalid source fields."))
                    continue
                content = row.get("content")
                if content is None or (isinstance(content, str) and not content.strip()):
                    response["errors"].append(_error("EMPTY_CONTENT", "Search returned a source without page content."))
                    continue
                if not isinstance(content, str):
                    response["errors"].append(_error("INVALID_SOURCE", "Skipped invalid source content."))
                    continue
                text = content.strip()
                candidates.append({"title": row["title"].strip()[:500], "url": row["url"],
                                   "text": text[:self.max_chars], "truncated": len(text) > self.max_chars})
            # Deduplicate/rank before adding an explicitly unknown final URL.
            for row in rank_results(request.query, candidates, request.top_k):
                response["results"].append({**row, "final_url": None, "provenance": dict(PROVENANCE)})
            response["status"] = (
                "partial_success" if response["errors"] else "success"
            ) if response["results"] else ("error" if response["errors"] else "no_results")
        except _RetrievalError as exc:
            response["errors"].append(_error(exc.code, exc.message))
        except Exception:
            # External exception strings can contain request headers or credentials.
            response["errors"].append(_error("RETRIEVAL_ERROR", "Local search failed unexpectedly."))
        return self._finish(response, started)

    def _valid_config(self):
        return (
            type(self.timeout) in (int, float) and math.isfinite(self.timeout) and 0 < self.timeout <= 30
            and type(self.total_timeout) in (int, float) and math.isfinite(self.total_timeout)
            and 0 < self.total_timeout <= 45
            and type(self.max_chars) is int and 1 <= self.max_chars <= 4000
            and type(self.max_response_bytes) is int and 1 <= self.max_response_bytes <= _MAX_RESPONSE_BYTES
        )

    def _search(self, query, count, key, deadline):
        body = json.dumps({"query": query, "count": count, "need_content": True}, ensure_ascii=False).encode("utf-8")
        request = Request(_ENDPOINT, data=body, method="POST", headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json",
            "Accept": "application/json", "Accept-Encoding": "identity",
        })
        opener = self._opener if self._opener is not None else build_opener(_NoRedirect())
        remaining = deadline - perf_counter()
        if remaining <= 0:
            raise _RetrievalError("TIMEOUT", "The search read budget was exhausted.")
        try:
            with opener.open(request, timeout=min(self.timeout, remaining)) as remote:
                status = remote.getcode()
                if status != 200:
                    raise _RetrievalError(f"HTTP_{status}", "DeepSeek search returned a non-success HTTP status.")
                if remote.geturl() != _ENDPOINT:
                    raise _RetrievalError("UNEXPECTED_REDIRECT", "Search redirects are not allowed.")
                body = self._read(remote, deadline)
        except HTTPError as exc:
            status = exc.code
            exc.close()
            raise _RetrievalError(f"HTTP_{status}", "DeepSeek search returned a non-success HTTP status.") from None
        except (TimeoutError, URLError) as exc:
            timed_out = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
            raise _RetrievalError("TIMEOUT" if timed_out else "NETWORK_ERROR",
                                  "Search timed out." if timed_out else "Could not connect to DeepSeek search.") from None
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise _RetrievalError("INVALID_RESPONSE", "Search did not return valid UTF-8 JSON.") from None

    def _read(self, remote, deadline):
        content = bytearray()
        # read1 returns available buffered data instead of waiting for a full
        # large chunk; the HTTP response still has the configured socket timeout.
        read = getattr(remote, "read1", remote.read)
        while True:
            if perf_counter() >= deadline:
                raise _RetrievalError("TIMEOUT", "The search read budget was exhausted.")
            chunk = read(min(65536, self.max_response_bytes + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > self.max_response_bytes:
                raise _RetrievalError("RESPONSE_TOO_LARGE", "Search exceeded the response size limit.")
        if perf_counter() >= deadline:
            raise _RetrievalError("TIMEOUT", "The search read budget was exhausted.")
        return content

    @staticmethod
    def _finish(response, started):
        response["execution_time"] = perf_counter() - started
        return response
