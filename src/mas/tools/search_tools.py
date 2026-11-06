"""Agent2 网页检索工具。

负责人：C    类别：[直接用] + [改CAMEL]
参考：
    - CAMEL camel/toolkits/search_toolkit.py 的 SearchToolkit
      （search_duckduckgo / search_wiki / search_baidu / search_bing）
    - CAMEL camel/toolkits/web_fetch_toolkit.py 的 WebFetchToolkit

我们的改动：搜索结果的原始字段（result_id / description）统一成 {title, url, snippet}，
            按 URL 去重并按 k 截断；抓取网页时只允许 http(s)，去掉脚本 / 导航等噪音，
            正文截断到 max_chars；所有失败都返回字符串 / 错误字典，不抛异常给 agent。
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from ..core.toolkit import MasToolkit

USER_AGENT = (
    "Mozilla/5.0 (compatible; MAIE5221-MAS/0.1; +https://example.invalid/mas) "
    "Python-requests"
)

#: fetch_page 最多返回 / 最多请求的字符数
MAX_PAGE_CHARS = 20_000

#: 搜索结果 snippet 的最大长度
MAX_SNIPPET_CHARS = 300

_NOISE_TAGS = ("script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg")

_WHITESPACE = re.compile(r"\s+")

_HTML_TYPES = ("html", "xml")


def _clean(text: str) -> str:
    return _WHITESPACE.sub(" ", text or "").strip()


def normalize_results(raw: list | None, k: int) -> list[dict]:
    """把 CAMEL / ddgs 的原始结果统一成 {title, url, snippet}，按 URL 去重。"""
    results: list[dict] = []
    seen: set[str] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or item.get("href") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        snippet = (
            item.get("snippet")
            or item.get("description")
            or item.get("body")
            or ""
        )
        results.append(
            {
                "title": _clean(str(item.get("title") or "")),
                "url": url,
                "snippet": _clean(str(snippet))[:MAX_SNIPPET_CHARS],
            }
        )
        if len(results) >= k:
            break
    return results


def extract_text(html: str | bytes) -> str:
    """从 HTML 里提取正文文本，去掉脚本、样式和页面框架。

    直接接收原始字节：requests 在没有 charset 的 text/* 响应上会猜成 ISO-8859-1，
    所以先按 UTF-8 严格解码（绝大多数页面），失败了再交给 BeautifulSoup 按
    <meta charset> 自行判断，避免中文页面变成乱码。
    """
    from bs4 import BeautifulSoup

    if isinstance(html, bytes):
        try:
            html = html.decode("utf-8")
        except UnicodeDecodeError:
            pass
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(list(_NOISE_TAGS)):
        tag.decompose()
    main = soup.find("article") or soup.find("main") or soup.body or soup
    return _clean(main.get_text(" ", strip=True))


def _decode_body(resp) -> str:
    """非 HTML 响应：按声明编码 / 探测编码解码，最后兜底 UTF-8。"""
    for encoding in (getattr(resp, "apparent_encoding", None), resp.encoding, "utf-8"):
        if not encoding:
            continue
        try:
            return resp.content.decode(encoding, errors="replace")
        except (LookupError, AttributeError):
            continue
    return resp.content.decode("utf-8", errors="replace")


class SearchTools(MasToolkit):
    TOOL_METHODS = ("web_search", "fetch_page")

    def web_search(self, query: str, k: int = 5) -> list[dict]:
        """联网搜索，返回 [{title, url, snippet}]；失败时返回 [{"error": ...}]。

        Args:
            query: 搜索关键词。
            k: 返回结果数量，1 到 10 之间。
        """
        query = (query or "").strip()
        if not query:
            return [{"error": "query 不能为空"}]
        k = max(1, min(int(k), 10))
        try:
            from camel.toolkits import SearchToolkit

            raw = SearchToolkit().search_duckduckgo(query, number_of_result_pages=k)
        except Exception as e:
            return [{"error": f"搜索失败：{type(e).__name__}: {e}"}]
        return normalize_results(raw, k)

    def fetch_page(self, url: str, max_chars: int = 4000) -> str:
        """抓取网页并提取正文，截断到 max_chars；失败时返回以 ERROR: 开头的说明。

        Args:
            url: 网页地址，只支持 http / https。
            max_chars: 返回正文的最大字符数。
        """
        parsed = urlparse((url or "").strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return f"ERROR: 只支持 http / https URL：{url}"
        max_chars = max(1, min(int(max_chars), MAX_PAGE_CHARS))
        try:
            import requests
        except ImportError as e:  # 依赖缺失也要给出可读的错误
            return f"ERROR: 缺少依赖 requests：{e}"

        try:
            resp = requests.get(url, timeout=(5, 20), headers={"User-Agent": USER_AGENT})
            resp.raise_for_status()
        except Exception as e:
            return f"ERROR: 抓取失败：{type(e).__name__}: {e}"

        content_type = (resp.headers.get("Content-Type") or "").lower()
        try:
            if any(t in content_type for t in _HTML_TYPES) or not content_type:
                text = extract_text(resp.content)
            else:
                text = _clean(_decode_body(resp))
        except Exception as e:
            return f"ERROR: 解析正文失败：{type(e).__name__}: {e}"

        if not text:
            return "ERROR: 页面没有可提取的正文"
        if len(text) <= max_chars:
            return text
        return f"{text[:max_chars]}\n…（已截断，全文 {len(text)} 字符）"
