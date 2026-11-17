"""Exercise pinned DDGS parsing and exception handling without HTTP requests."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent2.providers import DDGSProvider, ProviderError
from agent2.search import web_search


RESULT_HTML = (
    '<html><body><div class="body"><h2>Agent memory</h2>'
    '<a href="https://example.org/agent-memory">Agent memory study</a>'
    '</div></body></html>'
)
EMPTY_HTML = '<html><head><title>No matching pages</title></head><body></body></html>'
PRIVATE_HTML = '<html><title>token=do-not-print-this</title><body>Private proxy details</body></html>'


def http_response(status, text=PRIVATE_HTML):
    return SimpleNamespace(status_code=status, text=text, content=text.encode("utf-8"))


def transport(response):
    return SimpleNamespace(client=Mock(), request=Mock(return_value=response))


class DDGSHTTPTests(unittest.TestCase):
    def test_non_200_is_an_error_before_ddgs_discards_the_response(self):
        for status, code in ((202, "HTTP_ERROR"), (204, "HTTP_ERROR"),
                             (301, "HTTP_ERROR"), (403, "HTTP_FORBIDDEN"),
                             (429, "RATE_LIMITED"), (500, "HTTP_ERROR"),
                             (503, "HTTP_ERROR")):
            with self.subTest(status=status):
                client = transport(http_response(status))
                with patch("ddgs.base.HttpClient", return_value=client):
                    result = web_search("agent memory", provider=DDGSProvider("duckduckgo"), max_retries=2)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["results"], [])
                self.assertEqual(result["errors"][0]["code"], code)
                self.assertIn(str(status), result["errors"][0]["message"])
                self.assertEqual(result["metadata"]["attempts"], 1)
                self.assertEqual(client.request.call_count, 1)
                self.assertNotIn("do-not-print-this", json.dumps(result))
                self.assertNotIn("captcha", result["errors"][0]["message"].lower())

    def test_rate_limit_remains_non_retryable_after_ddgs_wraps_it(self):
        client = transport(http_response(429))
        with patch("ddgs.base.HttpClient", return_value=client):
            with self.assertRaises(ProviderError) as caught:
                DDGSProvider("duckduckgo").search("agent memory", 3, 10)
        self.assertEqual(caught.exception.code, "RATE_LIMITED")
        self.assertFalse(caught.exception.retryable)

    def test_late_http_failure_is_not_lost_when_ddgs_stops_collecting_futures(self):
        client = transport(http_response(429))
        # Simulate both DDGS waits expiring; executor shutdown still joins work.
        pending = lambda futures, **kwargs: (set(), set(futures))
        with patch("ddgs.base.HttpClient", return_value=client), \
                patch("ddgs.ddgs.wait", side_effect=pending):
            result = web_search("agent memory", provider=DDGSProvider("duckduckgo"), timeout=0.01, max_retries=2)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["errors"][0]["code"], "RATE_LIMITED")
        self.assertEqual(result["metadata"]["attempts"], 1)
        self.assertEqual(client.request.call_count, 1)

    def test_200_empty_page_can_still_be_no_results(self):
        client = transport(http_response(200, EMPTY_HTML))
        with patch("ddgs.base.HttpClient", return_value=client):
            result = web_search("agent memory", provider=DDGSProvider("duckduckgo"))
        self.assertEqual(result["status"], "no_results")
        self.assertEqual(result["errors"], [])
        self.assertEqual(client.request.call_count, 1)

    def test_200_results_still_pass_through_real_ddgs_parser(self):
        client = transport(http_response(200, RESULT_HTML))
        with patch("ddgs.base.HttpClient", return_value=client):
            result = web_search("agent memory", provider=DDGSProvider("duckduckgo"))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["results"][0]["url"], "https://example.org/agent-memory")
        self.assertEqual(result["metadata"]["backend"], "duckduckgo")

    def test_disabled_or_multiple_backends_do_not_fall_back_to_auto(self):
        for backend in ("bing", "duckduckgo,brave", "missing", "", None):
            with self.subTest(backend=backend), patch("ddgs.DDGS") as factory:
                with self.assertRaises(ProviderError) as caught:
                    DDGSProvider(backend).search("agent memory", 3, 10)
                self.assertEqual(caught.exception.code, "INVALID_CONFIG")
                self.assertFalse(caught.exception.retryable)
                factory.assert_not_called()

    def test_brave_cookie_setup_keeps_checked_transport(self):
        client = transport(http_response(429))
        with patch("ddgs.base.HttpClient", return_value=client):
            result = web_search("agent memory", provider=DDGSProvider("brave"))
        self.assertEqual(result["errors"][0]["code"], "RATE_LIMITED")
        client.client.set_cookies.assert_called_once()
        self.assertEqual(client.request.call_count, 1)

    def test_proxy_timeout_and_certificate_verification_are_preserved(self):
        client = transport(http_response(200, EMPTY_HTML))
        with patch.dict("os.environ", {"DDGS_PROXY": "http://example.invalid:8080"}), \
                patch("ddgs.base.HttpClient", return_value=client) as factory:
            DDGSProvider("duckduckgo").search("agent memory", 3, 2.5)
        factory.assert_called_once_with(proxy="http://example.invalid:8080", timeout=2.5, verify=True)

    def test_concurrent_calls_on_one_provider_keep_http_outcomes_separate(self):
        barrier = Barrier(2, timeout=5)

        def make_client(*args, **kwargs):
            def request(method, url, **options):
                barrier.wait()
                query = options["data"]["q"]
                return http_response(429) if query == "limited" else http_response(200, RESULT_HTML)
            return SimpleNamespace(client=Mock(), request=Mock(side_effect=request))

        provider = DDGSProvider("duckduckgo")
        with patch("ddgs.base.HttpClient", side_effect=make_client) as factory:
            with ThreadPoolExecutor(max_workers=2) as executor:
                good, limited = list(executor.map(
                    lambda query: web_search(query, provider=provider), ("agent memory", "limited")
                ))
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(good["status"], "success")
        self.assertEqual(limited["errors"][0]["code"], "RATE_LIMITED")


if __name__ == "__main__":
    unittest.main()
