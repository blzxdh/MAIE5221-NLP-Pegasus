from __future__ import annotations

import pytest

from mas.core import AgentRuntime
from mas.tools.search_tools import MAX_PAGE_CHARS, MAX_SNIPPET_CHARS, SearchTools


@pytest.fixture
def tools(tmp_path):
    with AgentRuntime("searcher", data_root=tmp_path) as rt:
        yield rt, SearchTools(rt)


class _FakeSearchToolkit:
    def __init__(self, results=None, exc=None):
        self.results = results or []
        self.exc = exc
        self.calls = []

    def search_duckduckgo(self, query, number_of_result_pages=10):
        self.calls.append((query, number_of_result_pages))
        if self.exc:
            raise self.exc
        return self.results


class _FakeResponse:
    def __init__(self, text, content_type="text/html; charset=utf-8", status=200, encoding=None):
        self._text = text
        self.content = text.encode("utf-8")
        self.encoding = encoding
        self.apparent_encoding = "utf-8"
        self.status_code = status
        self.headers = {"Content-Type": content_type}

    @property
    def text(self):
        return self.content.decode("utf-8")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_web_search_normalizes_dedupes_and_caps(tools, monkeypatch):
    _, t = tools
    fake = _FakeSearchToolkit(
        [
            {"result_id": 1, "title": " A ", "description": "aa  bb", "url": "https://a"},
            {"result_id": 2, "title": "A again", "description": "dup", "url": "https://a"},
            {"result_id": 3, "title": "B", "description": "cc", "url": "https://b"},
            {"result_id": 4, "title": "C", "description": "dd", "url": "https://c"},
        ]
    )
    monkeypatch.setattr("camel.toolkits.SearchToolkit", lambda *a, **k: fake)
    assert t.web_search("python", k=2) == [
        {"title": "A", "url": "https://a", "snippet": "aa bb"},
        {"title": "B", "url": "https://b", "snippet": "cc"},
    ]
    assert fake.calls == [("python", 2)]


def test_web_search_accepts_ddgs_style_keys(tools, monkeypatch):
    _, t = tools
    fake = _FakeSearchToolkit([{"title": "T", "body": "snippet text", "href": "https://x"}])
    monkeypatch.setattr("camel.toolkits.SearchToolkit", lambda *a, **k: fake)
    assert t.web_search("q") == [{"title": "T", "url": "https://x", "snippet": "snippet text"}]


def test_web_search_clamps_k(tools, monkeypatch):
    _, t = tools
    fake = _FakeSearchToolkit([])
    monkeypatch.setattr("camel.toolkits.SearchToolkit", lambda *a, **k: fake)
    assert t.web_search("q", k=99) == []
    assert fake.calls == [("q", 10)]


def test_web_search_rejects_empty_query(tools):
    _, t = tools
    assert "error" in t.web_search("   ")[0]


def test_web_search_reports_failure(tools, monkeypatch):
    _, t = tools
    fake = _FakeSearchToolkit(exc=RuntimeError("network down"))
    monkeypatch.setattr("camel.toolkits.SearchToolkit", lambda *a, **k: fake)
    out = t.web_search("q")
    assert len(out) == 1 and "network down" in out[0]["error"]


def test_fetch_page_extracts_article_text(tools, monkeypatch):
    _, t = tools
    html = (
        "<html><head><title>t</title><script>bad()</script></head><body>"
        "<nav>menu</nav><article><h1>标题</h1><p>正文内容一</p><p>正文内容二</p></article>"
        "<footer>版权</footer></body></html>"
    )
    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeResponse(html))
    out = t.fetch_page("https://example.com/a")
    assert "正文内容一" in out and "正文内容二" in out
    assert "bad()" not in out and "menu" not in out and "版权" not in out


def test_fetch_page_keeps_utf8_when_requests_guesses_latin1(tools, monkeypatch):
    """回归：docs.python.org 的响应没有 charset，requests 会猜成 ISO-8859-1。"""
    _, t = tools
    html = (
        '<html><head><meta charset="utf-8"></head>'
        "<body><article><p>Python 3.13 的新特性</p></article></body></html>"
    )
    monkeypatch.setattr(
        "requests.get", lambda *a, **k: _FakeResponse(html, encoding="ISO-8859-1")
    )
    out = t.fetch_page("https://docs.python.org/zh-cn/3.13/whatsnew/3.13.html")
    assert "新特性" in out and "Â" not in out


def test_fetch_page_keeps_utf8_without_meta_charset(tools, monkeypatch):
    _, t = tools
    html = "<html><body><p>中文正文没有 meta</p></body></html>"
    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeResponse(html))
    assert "中文正文没有 meta" in t.fetch_page("https://example.com/a")


def test_fetch_page_truncates(tools, monkeypatch):
    _, t = tools
    html = "<html><body><p>" + ("字" * 900) + "</p></body></html>"
    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeResponse(html))
    out = t.fetch_page("https://example.com/a", max_chars=100)
    assert out.startswith("字")
    assert "已截断" in out
    assert len(out) < 900


def test_fetch_page_caps_max_chars(tools, monkeypatch):
    _, t = tools
    html = "<html><body><p>x</p></body></html>"
    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeResponse(html))
    assert t.fetch_page("https://example.com/a", max_chars=10**9) == "x"
    assert MAX_PAGE_CHARS >= 4000
    assert MAX_SNIPPET_CHARS >= 100


def test_fetch_page_plain_text(tools, monkeypatch):
    _, t = tools
    monkeypatch.setattr(
        "requests.get", lambda *a, **k: _FakeResponse("plain   text", content_type="text/plain")
    )
    assert t.fetch_page("https://example.com/a") == "plain text"


def test_fetch_page_rejects_non_http(tools):
    _, t = tools
    assert t.fetch_page("file:///C:/Windows/win.ini").startswith("ERROR:")
    assert t.fetch_page("javascript:alert(1)").startswith("ERROR:")
    assert t.fetch_page("").startswith("ERROR:")


def test_fetch_page_reports_http_error(tools, monkeypatch):
    _, t = tools
    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeResponse("", status=404))
    assert t.fetch_page("https://example.com/missing").startswith("ERROR:")


def test_fetch_page_reports_network_error(tools, monkeypatch):
    _, t = tools

    def boom(*a, **k):
        raise ConnectionError("no route")

    monkeypatch.setattr("requests.get", boom)
    assert "no route" in t.fetch_page("https://example.com/a")


def test_fetch_page_reports_empty_body(tools, monkeypatch):
    _, t = tools
    monkeypatch.setattr("requests.get", lambda *a, **k: _FakeResponse("<html><body></body></html>"))
    assert "没有可提取的正文" in t.fetch_page("https://example.com/a")
