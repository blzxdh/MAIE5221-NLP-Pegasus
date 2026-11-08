"""Conservative URL deduplication and deterministic lexical relevance.

Scores measure query-term coverage, not accuracy, authority, or credibility.
English words and Chinese characters/bigrams need no model or network access.
"""

from collections.abc import Iterable, Mapping
import ipaddress
import re
from typing import Any
from urllib.parse import unquote_plus, urlsplit, urlunsplit


_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_TOKENS = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[^\W_]+", re.UNICODE)
_CHINESE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+\Z")


def canonical_url(url: Any) -> str | None:
    """Return a comparison key, or None for an invalid HTTP(S) URL.

    Only fragments, known tracking parameters and default ports are removed.
    Path spelling, query order, meaningful query parameters and HTTP versus
    HTTPS remain distinct. This validates syntax, not network accessibility;
    PageFetcher separately checks public addresses before making a request.
    """
    if not isinstance(url, str) or not url or "\\" in url:
        return None
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        host = parts.hostname.encode("idna").decode("ascii").lower()
        port = parts.port
        if parts.netloc.endswith(":") or "%" in host:
            return None
        if port is not None and not 1 <= port <= 65535:
            return None
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host).compressed}]"
        else:
            labels = host.removesuffix(".").split(".")
            if len(host) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in labels):
                return None
        default_port = 80 if parts.scheme == "http" else 443
        authority = host if port is None or port == default_port else f"{host}:{port}"
        query_parts = []
        for parameter in parts.query.split("&"):
            name = unquote_plus(parameter.partition("=")[0]).casefold()
            if name.startswith("utm_") or name in {"fbclid", "gclid"}:
                continue
            query_parts.append(parameter)
        return urlunsplit((parts.scheme.lower(), authority, parts.path, "&".join(query_parts), ""))
    except (ValueError, UnicodeError):
        return None


def deduplicate_results(results: Iterable[Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Keep the first valid result for each URL; prefer final_url after fetch.

    The URL comparison key is not substituted into the returned evidence.
    Original records are never changed. Optional snippet/text must be strings.
    Empty page text is handled by the retrieval stage, not by URL filtering.
    """
    unique = []
    seen = set()
    stats = {"duplicates_removed": 0, "invalid_removed": 0}
    for row in results:
        valid = isinstance(row, Mapping)
        if valid:
            valid = isinstance(row.get("title"), str) and bool(row["title"].strip())
            valid = valid and canonical_url(row.get("url")) is not None
            valid = valid and all(isinstance(row.get(field, ""), str) for field in ("snippet", "text"))
        key = canonical_url(row.get("final_url", row.get("url"))) if valid else None
        if key is None:
            stats["invalid_removed"] += 1
        elif key in seen:
            stats["duplicates_removed"] += 1
        else:
            seen.add(key)
            unique.append(dict(row))
    return unique, stats


def _terms(text: str) -> set[str]:
    terms = set()
    # Spaces inserted around Chinese runs prevent mixing CJK and Latin words.
    text = re.sub(r"([\u3400-\u4dbf\u4e00-\u9fff]+)", r" \1 ", text.casefold())
    for token in _TOKENS.findall(text):
        if _CHINESE.fullmatch(token):
            terms.update(token)
            terms.update(token[index:index + 2] for index in range(len(token) - 1))
        else:
            terms.add(token)
    return terms


def rank_results(query: str, results: Iterable[Any], top_k: int = 5) -> list[dict[str, Any]]:
    """Rank by weighted query-term coverage, retaining input order for ties.

    title/snippet/text weights are 0.5/0.2/0.3. Missing fields contribute zero;
    repeated keywords do not inflate scores. Empty queries give all rows zero.
    This simple Day 4 baseline has no semantic or source-trust model.
    """
    if not isinstance(query, str):
        raise ValueError("query must be a string.")
    if type(top_k) is not int or not 1 <= top_k <= 20:
        raise ValueError("top_k must be an integer between 1 and 20.")
    terms = _terms(query)
    unique, _ = deduplicate_results(results)
    ranked = []
    for row in unique:
        score = 0.0
        if terms:
            for field, weight in (("title", 0.5), ("snippet", 0.2), ("text", 0.3)):
                score += weight * len(terms & _terms(row.get(field, ""))) / len(terms)
        ranked.append({**row, "relevance_score": round(score, 6)})
    ranked.sort(key=lambda row: row["relevance_score"], reverse=True)
    return ranked[:top_k]
