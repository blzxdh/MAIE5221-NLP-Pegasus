"""Offline page-reading checks. No test contacts the public internet."""

import json
import socket
import ssl
import unittest
from unittest.mock import Mock, patch

from agent2.pages import PageFetcher, _PinnedHTTPConnection, _PinnedHTTPSConnection, _request, fetch_page


PUBLIC_IP = "93.184.215.14"


def public_resolver(host, port, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port))]


def response(body=b"<html><title>Example</title><main>Useful text.</main></html>", status=200, **headers):
    return status, {"content-type": "text/html; charset=utf-8", **headers}, body


class PageTests(unittest.TestCase):
    def fetcher(self, *responses, **kwargs):
        self.transport = Mock(side_effect=responses)
        return PageFetcher(transport=self.transport, resolver=public_resolver, **kwargs)

    def assert_error(self, result, code):
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"]["code"], code)
        self.assertEqual(result["text"], "")
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    def test_extracts_main_content_removes_boilerplate_and_preserves_unicode(self):
        html = """<html><head><title> 搜索 &amp; 阅读 </title><style>bad style</style></head>
        <body><header>header</header><nav>navigation</nav><main><h1>智能体</h1>
        <p>记忆 &amp; 检索。</p><script>alert('secret')</script><aside>ad</aside>
        <span hidden>hidden text</span><span aria-hidden="true">also hidden</span></main>
        <footer>footer</footer></body></html>"""
        result = self.fetcher(response(html.encode())).fetch("https://example.org/article#section")
        self.assertEqual(result, {"url": "https://example.org/article#section",
            "final_url": "https://example.org/article", "status": "success",
            "title": "搜索 & 阅读", "text": "智能体\n记忆 & 检索。", "truncated": False, "error": None})
        self.assertEqual(self.transport.call_args.args[1], PUBLIC_IP)

    def test_article_then_body_fallback(self):
        for html in (b"<article>article text</article><p>outside</p>", b"<body>article text</body>"):
            with self.subTest(html=html):
                result = self.fetcher(response(html)).fetch("https://example.org")
                self.assertEqual(result["text"], "article text")

    def test_plain_text_charset_and_whitespace(self):
        body = "caf\xe9  data\n\nsecond\tline".encode("latin-1")
        result = self.fetcher(response(body, **{"content-type": "text/plain; charset=iso-8859-1"})).fetch("https://example.org")
        self.assertEqual(result["text"], "café data\nsecond line")
        self.assertEqual(result["title"], "")

    def test_html_meta_charset(self):
        body = '<meta charset="utf-8"><article>中文正文</article>'.encode()
        result = self.fetcher(response(body, **{"content-type": "text/html"})).fetch("https://example.org")
        self.assertEqual(result["text"], "中文正文")

    def test_truncates_by_characters_and_marks_it(self):
        body = "中文内容更多".encode()
        result = self.fetcher(response(body, **{"content-type": "text/plain; charset=utf-8"}), max_chars=4).fetch("https://example.org")
        self.assertEqual(result["text"], "中文内容")
        self.assertTrue(result["truncated"])

    def test_exact_limit_is_not_truncated(self):
        result = self.fetcher(response(b"1234", **{"content-type": "text/plain"}), max_chars=4).fetch("https://example.org")
        self.assertFalse(result["truncated"])

    def test_relative_redirect_is_resolved_and_final_url_recorded(self):
        result = self.fetcher(response(status=302, location="../final"), response()).fetch("https://example.org/a/start")
        self.assertEqual(result["final_url"], "https://example.org/final")
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.transport.call_count, 2)

    def test_redirect_loop_and_limit(self):
        result = self.fetcher(response(status=302, location="/start")).fetch("https://example.org/start")
        self.assert_error(result, "REDIRECT_LOOP")
        result = self.fetcher(response(status=302, location="/next"), max_redirects=0).fetch("https://example.org/start")
        self.assert_error(result, "TOO_MANY_REDIRECTS")

    def test_missing_redirect_location(self):
        self.assert_error(self.fetcher(response(status=301)).fetch("https://example.org"), "INVALID_REDIRECT")

    def test_invalid_urls_never_reach_transport(self):
        for url in (None, 3, "", "ftp://example.org/a", "file:///etc/passwd", "https://user:secret@example.org",
                    "http://example.org:8000", "http://example.org:bad", "http://example.org:0",
                    "http://example.org:", "http://example.org..", "https://example.org/a b",
                    "https://example.org/\r\nX-Injected:true", "https://example.org\\evil", "https://[bad]",
                    "https://example.org/" + "a" * 4096):
            with self.subTest(url=repr(url)[:60]):
                fetcher = self.fetcher()
                self.assert_error(fetcher.fetch(url), "INVALID_URL")
                self.transport.assert_not_called()

    def test_configuration_errors_never_reach_transport(self):
        for config in ({"timeout": True}, {"timeout": 0}, {"timeout": float("nan")}, {"timeout": 61},
                       {"max_chars": 0}, {"max_chars": 100_001}, {"max_chars": True},
                       {"max_bytes": 0}, {"max_bytes": 5_000_001}, {"max_redirects": 6}, {"max_redirects": -1}):
            with self.subTest(config=config):
                fetcher = self.fetcher(**config)
                self.assert_error(fetcher.fetch("https://example.org"), "INVALID_CONFIG")
                self.transport.assert_not_called()

    def test_local_private_reserved_and_multicast_addresses_blocked(self):
        for address in ("127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0",
                        "100.64.1.1", "224.0.0.1", "192.0.2.1", "::1", "fe80::1", "fc00::1", "ff02::1", "::ffff:127.0.0.1"):
            with self.subTest(address=address):
                transport = Mock()
                resolver = Mock(return_value=[(0, 0, 0, "", (address, 80))])
                result = PageFetcher(transport=transport, resolver=resolver).fetch("http://example.org")
                self.assert_error(result, "BLOCKED_URL")
                transport.assert_not_called()

    def test_mixed_public_and_private_dns_answers_are_blocked(self):
        transport = Mock()
        resolver = Mock(return_value=[(0, 0, 0, "", (PUBLIC_IP, 80)), (0, 0, 0, "", ("127.0.0.1", 80))])
        self.assert_error(PageFetcher(transport=transport, resolver=resolver).fetch("http://example.org"), "BLOCKED_URL")
        transport.assert_not_called()

    def test_redirect_target_is_revalidated_before_connecting(self):
        resolver = Mock(side_effect=[[(0, 0, 0, "", (PUBLIC_IP, 80))], [(0, 0, 0, "", ("127.0.0.1", 80))]])
        transport = Mock(return_value=response(status=302, location="http://localhost/private"))
        result = PageFetcher(transport=transport, resolver=resolver).fetch("https://example.org")
        self.assert_error(result, "BLOCKED_URL")
        self.assertEqual(transport.call_count, 1)

    def test_redirect_to_unsupported_scheme_is_blocked(self):
        result = self.fetcher(response(status=302, location="file:///etc/passwd")).fetch("https://example.org")
        self.assert_error(result, "INVALID_URL")
        self.assertEqual(self.transport.call_count, 1)

    def test_dns_error_is_sanitized(self):
        resolver = Mock(side_effect=socket.gaierror("credentials should not appear"))
        result = PageFetcher(resolver=resolver, transport=Mock()).fetch("https://example.org")
        self.assert_error(result, "DNS_ERROR")
        self.assertNotIn("credentials", json.dumps(result))

    def test_http_error_empty_and_non_text_pages(self):
        cases = [(response(status=404), "HTTP_ERROR"), (response(b"<html><script>only code</script></html>"), "EMPTY_PAGE"),
                 (response(b"", status=204), "EMPTY_PAGE"), (response(b"%PDF", **{"content-type": "application/pdf"}), "UNSUPPORTED_CONTENT"),
                 (response(b"binary", **{"content-encoding": "gzip"}), "UNSUPPORTED_ENCODING")]
        for raw, code in cases:
            with self.subTest(code=code):
                self.assert_error(self.fetcher(raw).fetch("https://example.org"), code)

    def test_byte_limit_rejects_oversized_response(self):
        self.assert_error(self.fetcher(response(b"abcdef"), max_bytes=5).fetch("https://example.org"), "PAGE_TOO_LARGE")

    def test_transport_exceptions_are_sanitized(self):
        for error, code in ((TimeoutError("secret"), "TIMEOUT"), (ssl.SSLError("secret"), "TLS_ERROR"), (RuntimeError("secret"), "FETCH_ERROR")):
            with self.subTest(code=code):
                result = self.fetcher(error).fetch("https://example.org")
                self.assert_error(result, code)
                self.assertNotIn("secret", json.dumps(result))

    def test_malformed_transport_response(self):
        for raw in ((True, {}, b""), (200, [], b""), (200, {}, "not bytes")):
            self.assert_error(self.fetcher(raw).fetch("https://example.org"), "INVALID_RESPONSE")

    def test_http_connection_uses_verified_ip_without_second_dns_lookup(self):
        connection = _PinnedHTTPConnection("example.org", 80, PUBLIC_IP, 3)
        with patch("agent2.pages.socket.create_connection") as connect:
            connection.connect()
        connect.assert_called_once_with((PUBLIC_IP, 80), 3)

    def test_tls_connects_to_verified_ip_but_checks_original_hostname(self):
        with patch("agent2.pages.ssl.create_default_context") as create_context, patch("agent2.pages.socket.create_connection") as connect:
            connection = _PinnedHTTPSConnection("example.org", 443, PUBLIC_IP, 3)
            connection.connect()
            connect.assert_called_once_with((PUBLIC_IP, 443), 3)
            create_context.return_value.wrap_socket.assert_called_once_with(connect.return_value, server_hostname="example.org")

    def test_transport_caps_response_read_and_closes_connection(self):
        with patch("agent2.pages._PinnedHTTPConnection") as make_connection:
            connection = make_connection.return_value
            reply = connection.getresponse.return_value
            reply.status = 200
            reply.getheaders.return_value = [("Content-Type", "text/plain")]
            reply.read.return_value = b"text"
            raw = _request("http://example.org/a?q=1", PUBLIC_IP, 3, 100)
            reply.read.assert_called_once_with(101)
            connection.close.assert_called_once()
            self.assertEqual(raw, (200, {"content-type": "text/plain"}, b"text"))

    def test_convenience_function(self):
        with patch("agent2.pages.PageFetcher") as constructor:
            result = fetch_page("https://example.org", max_chars=20, timeout=2)
            constructor.assert_called_once_with(timeout=2, max_chars=20)
            constructor.return_value.fetch.assert_called_once_with("https://example.org")
            self.assertIs(result, constructor.return_value.fetch.return_value)


if __name__ == "__main__":
    unittest.main()
