"""Offline checks for the Day 1–2 search contract.

Run from the project root with ``python -m unittest discover -s tests -v``.
"""

import json
import math
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent2 import WebSearchAgent, web_search
from agent2.providers import DDGSProvider, MockProvider, ProviderError


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class FakeProvider:
    """Return queued responses, including exceptions, without making requests."""

    name = "test-provider"
    backend = "test-backend"
    is_mock = False

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def search(self, query, top_k, timeout):
        self.calls.append((query, top_k, timeout))
        if not self.responses:
            raise AssertionError("Search was called more often than expected")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def raw_result(number=1):
    return {
        "title": f"Result {number}",
        "href": f"https://example.org/result-{number}",
        "body": f"Snippet {number}",
    }


class SearchContractTests(unittest.TestCase):
    def assert_response(self, response):
        self.assertEqual(response["schema_version"], "1.0")
        self.assertIsInstance(response["task_id"], str)
        self.assertIsInstance(response["query"], str)
        self.assertIn(
            response["status"],
            {"success", "partial_success", "no_results", "error"},
        )
        self.assertIsInstance(response["results"], list)
        self.assertIsInstance(response["execution_time"], (int, float))
        self.assertTrue(math.isfinite(response["execution_time"]))
        self.assertGreaterEqual(response["execution_time"], 0)
        for result in response["results"]:
            self.assertEqual(set(result), {"title", "url", "snippet"})
            self.assertTrue(all(isinstance(value, str) for value in result.values()))
        for error in response["errors"]:
            self.assertIsInstance(error["code"], str)
            self.assertIsInstance(error["message"], str)
        for key in ("provider", "backend", "is_mock", "attempts", "requested_top_k"):
            self.assertIn(key, response["metadata"])
        # Contract values must be ordinary JSON, including for failures.
        self.assertEqual(json.loads(json.dumps(response, allow_nan=False)), response)

    def test_maps_provider_fields_limits_results_and_keeps_task_identity(self):
        provider = FakeProvider([raw_result(1), raw_result(2), raw_result(3)])
        response = WebSearchAgent(provider=provider, timeout=3).run(
            {"task_id": "search-001", "query": "  agent memory  ", "top_k": 2}
        )
        self.assert_response(response)
        self.assertEqual(response["status"], "success")
        self.assertEqual(response["task_id"], "search-001")
        self.assertEqual(response["query"], "agent memory")
        self.assertEqual(provider.calls, [("agent memory", 2, 3)])
        self.assertEqual(
            response["results"],
            [
                {"title": "Result 1", "url": "https://example.org/result-1", "snippet": "Snippet 1"},
                {"title": "Result 2", "url": "https://example.org/result-2", "snippet": "Snippet 2"},
            ],
        )
        self.assertEqual(response["errors"], [])
        self.assertEqual(
            response["metadata"],
            {
                "provider": "test-provider",
                "backend": "test-backend",
                "is_mock": False,
                "attempts": 1,
                "requested_top_k": 2,
            },
        )

    def test_accepts_normalized_fields_and_preserves_chinese_text(self):
        result = {
            "title": "智能体记忆研究",
            "url": "https://example.org/research",
            "snippet": "一个中文搜索结果。",
            "provider_extra": "This field should not enter the public contract",
        }
        provider = FakeProvider([result])
        response = WebSearchAgent(provider=provider).run(
            {"query": "  多智能体记忆  ", "context": "课程研究", "top_k": 5}
        )
        self.assert_response(response)
        self.assertEqual(response["query"], "多智能体记忆")
        self.assertEqual(response["status"], "success")
        self.assertEqual(response["results"][0]["snippet"], "一个中文搜索结果。")
        self.assertEqual(len(response["results"]), 1)

    def test_default_top_k_and_public_function(self):
        provider = FakeProvider([raw_result()])
        response = web_search("agent memory", provider=provider)
        self.assert_response(response)
        self.assertEqual(response["status"], "success")
        self.assertEqual(provider.calls[0][1], 5)
        self.assertEqual(response["metadata"]["requested_top_k"], 5)

    def test_request_limits_are_inclusive(self):
        for top_k in (1, 20):
            with self.subTest(top_k=top_k):
                provider = FakeProvider([raw_result()])
                response = WebSearchAgent(provider=provider).run(
                    {"query": "q" * 500, "context": "c" * 10000, "top_k": top_k}
                )
                self.assert_response(response)
                self.assertEqual(response["status"], "success")
                self.assertEqual(provider.calls[0][1], top_k)

    def test_invalid_requests_do_not_call_the_provider(self):
        invalid_tasks = [
            None,
            [],
            "search something",
            {},
            {"query": ""},
            {"query": " \n\t "},
            {"query": 123},
            {"query": "q" * 501},
            {"query": "valid", "top_k": 0},
            {"query": "valid", "top_k": 21},
            {"query": "valid", "top_k": True},
            {"query": "valid", "top_k": 2.0},
            {"query": "valid", "top_k": "2"},
            {"query": "valid", "context": 123},
            {"query": "valid", "context": "c" * 10001},
            {"query": "valid", "task_id": 123},
            {"query": "valid", "unknown_option": True},
        ]
        for task in invalid_tasks:
            with self.subTest(task=repr(task)[:100]):
                provider = FakeProvider()
                response = WebSearchAgent(provider=provider).run(task)
                self.assert_response(response)
                self.assertEqual(response["status"], "error")
                self.assertEqual(response["results"], [])
                self.assertIn("INVALID_REQUEST", [error["code"] for error in response["errors"]])
                self.assertEqual(response["metadata"]["attempts"], 0)
                self.assertEqual(provider.calls, [])

    def test_empty_results_are_distinct_from_failure(self):
        response = web_search("uncommon query", provider=FakeProvider([]))
        self.assert_response(response)
        self.assertEqual(response["status"], "no_results")
        self.assertEqual(response["results"], [])
        self.assertEqual(response["errors"], [])

    def test_bad_result_does_not_discard_good_results(self):
        provider = FakeProvider(
            [raw_result(), {"title": "Missing URL", "body": "Invalid row"}, None]
        )
        response = web_search("agent memory", provider=provider)
        self.assert_response(response)
        self.assertEqual(response["status"], "partial_success")
        self.assertEqual(len(response["results"]), 1)
        self.assertIn("INVALID_RESULT", [error["code"] for error in response["errors"]])

    def test_only_bad_results_produce_error(self):
        response = web_search("agent memory", provider=FakeProvider([None, {"title": "No URL"}]))
        self.assert_response(response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["results"], [])
        self.assertIn("INVALID_RESULT", [error["code"] for error in response["errors"]])

    def test_retryable_failure_can_recover(self):
        provider = FakeProvider(
            ProviderError("TIMEOUT", "The provider timed out", retryable=True),
            [raw_result()],
        )
        response = web_search("agent memory", provider=provider, max_retries=1)
        self.assert_response(response)
        self.assertEqual(response["status"], "success")
        self.assertEqual(len(response["results"]), 1)
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(response["metadata"]["attempts"], 2)

    def test_retry_limit_and_failure_do_not_fall_back_to_demo_data(self):
        provider = FakeProvider(
            *[ProviderError("TIMEOUT", "The provider timed out", retryable=True) for _ in range(3)]
        )
        response = web_search("agent memory", provider=provider, max_retries=2)
        self.assert_response(response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["results"], [])
        self.assertEqual(len(provider.calls), 3)
        self.assertEqual(response["metadata"]["attempts"], 3)
        self.assertIs(response["metadata"]["is_mock"], False)
        self.assertIn("TIMEOUT", [error["code"] for error in response["errors"]])

    def test_non_retryable_failure_is_not_retried(self):
        provider = FakeProvider(ProviderError("AUTH_ERROR", "Credentials rejected"))
        response = web_search("agent memory", provider=provider, max_retries=2)
        self.assert_response(response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(response["metadata"]["attempts"], 1)
        self.assertIn("AUTH_ERROR", [error["code"] for error in response["errors"]])

    def test_zero_retries_means_one_attempt(self):
        provider = FakeProvider(ProviderError("TIMEOUT", "Timed out", retryable=True))
        response = web_search("agent memory", provider=provider, max_retries=0)
        self.assert_response(response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(len(provider.calls), 1)

    def test_unexpected_provider_error_is_structured(self):
        provider = FakeProvider(RuntimeError("Request failed at https://example.org/?token=do-not-print-this"))
        response = web_search("agent memory", provider=provider)
        self.assert_response(response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["results"], [])
        self.assertIn("PROVIDER_ERROR", [error["code"] for error in response["errors"]])
        self.assertEqual(len(provider.calls), 1)
        self.assertNotIn("do-not-print-this", json.dumps(response))

    def test_invalid_config_does_not_call_provider(self):
        invalid_configs = [
            {"timeout": float("nan")},
            {"timeout": float("inf")},
            {"timeout": True},
            {"timeout": 0},
            {"timeout": 61},
            {"max_retries": True},
            {"max_retries": -1},
            {"max_retries": 3},
        ]
        for config in invalid_configs:
            with self.subTest(config=config):
                provider = FakeProvider()
                response = web_search("agent memory", provider=provider, **config)
                self.assert_response(response)
                self.assertEqual(response["status"], "error")
                self.assertEqual(response["results"], [])
                self.assertIn("INVALID_CONFIG", [error["code"] for error in response["errors"]])
                self.assertEqual(response["metadata"]["attempts"], 0)
                self.assertEqual(provider.calls, [])

    def test_non_list_provider_response_is_invalid(self):
        for value in (None, "not a result list", {"results": [raw_result()]}, (raw_result(),)):
            with self.subTest(value=value):
                response = web_search("agent memory", provider=FakeProvider(value))
                self.assert_response(response)
                self.assertEqual(response["status"], "error")
                self.assertEqual(response["results"], [])
                self.assertIn("INVALID_RESPONSE", [error["code"] for error in response["errors"]])

    def test_invalid_urls_are_filtered(self):
        invalid_urls = [
            "javascript:alert(1)",
            "file:///etc/passwd",
            "ftp://example.org/file",
            "/relative/path",
            "https://",
            "https://exam ple.org/",
            "https://user:do-not-print-this@example.org/",
            "https://[invalid-ipv6/",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                provider = FakeProvider([{"title": "Invalid URL", "url": url, "snippet": "Text"}])
                response = web_search("agent memory", provider=provider)
                self.assert_response(response)
                self.assertEqual(response["status"], "error")
                self.assertEqual(response["results"], [])
                self.assertIn("INVALID_RESULT", [error["code"] for error in response["errors"]])
                self.assertNotIn("do-not-print-this", json.dumps(response))

    def test_demo_is_explicitly_marked_as_mock(self):
        response = web_search("agent memory", top_k=2, provider=MockProvider())
        self.assert_response(response)
        self.assertEqual(response["status"], "success")
        self.assertTrue(response["results"])
        self.assertLessEqual(len(response["results"]), 2)
        self.assertIs(response["metadata"]["is_mock"], True)


class FakeDDGSException(Exception):
    pass


class FakeTimeoutException(FakeDDGSException):
    pass


class FakeRatelimitException(FakeDDGSException):
    pass


@contextmanager
def fake_ddgs(response):
    """Install the pinned DDGS surface used by the adapter."""
    package = ModuleType("ddgs")
    engines = ModuleType("ddgs.engines")
    engines.ENGINES = {"text": {"duckduckgo": object()}}
    exceptions = ModuleType("ddgs.exceptions")
    exceptions.DDGSException = FakeDDGSException
    exceptions.TimeoutException = FakeTimeoutException
    exceptions.RatelimitException = FakeRatelimitException
    factory = Mock(name="DDGS")
    if isinstance(response, Exception):
        factory.return_value.text.side_effect = response
    else:
        factory.return_value.text.return_value = response
    factory.return_value._get_engines.return_value = [
        SimpleNamespace(name="duckduckgo", http_client=Mock())
    ]
    package.DDGS = factory
    package.engines = engines
    package.exceptions = exceptions
    with patch.dict(sys.modules, {"ddgs": package, "ddgs.engines": engines,
                                 "ddgs.exceptions": exceptions}):
        yield factory


class DDGSAdapterTests(unittest.TestCase):
    def test_passes_query_limits_backend_safesearch_and_timeout(self):
        rows = [raw_result()]
        with fake_ddgs(rows) as factory:
            response = DDGSProvider("duckduckgo").search("多智能体记忆", 4, 2.5)
        factory.assert_called_once_with(timeout=2.5)
        factory.return_value.text.assert_called_once_with(
            "多智能体记忆", max_results=4, backend="duckduckgo", safesearch="moderate"
        )
        self.assertEqual(response, rows)

    def test_missing_dependency_has_an_actionable_safe_error(self):
        with patch.dict(sys.modules, {"ddgs": None, "ddgs.exceptions": None}):
            with self.assertRaises(ProviderError) as raised:
                DDGSProvider("duckduckgo").search("agent memory", 5, 10)
        self.assertEqual(raised.exception.code, "DEPENDENCY_MISSING")
        self.assertFalse(raised.exception.retryable)
        self.assertIn("requirements.txt", raised.exception.message)

    def test_maps_ddgs_exceptions_without_leaking_provider_details(self):
        cases = [
            (FakeTimeoutException, "TIMEOUT", True),
            (FakeRatelimitException, "RATE_LIMITED", False),
            (FakeDDGSException, "PROVIDER_ERROR", False),
        ]
        for exception_class, code, retryable in cases:
            with self.subTest(exception_class=exception_class.__name__):
                error = exception_class("https://example.org/?token=do-not-print-this")
                with fake_ddgs(error):
                    with self.assertRaises(ProviderError) as raised:
                        DDGSProvider("duckduckgo").search("agent memory", 5, 10)
                self.assertEqual(raised.exception.code, code)
                self.assertIs(raised.exception.retryable, retryable)
                self.assertNotIn("do-not-print-this", raised.exception.message)

    def test_exact_no_results_exception_becomes_empty_list(self):
        with fake_ddgs(FakeDDGSException("No results found.")):
            response = DDGSProvider("duckduckgo").search("uncommon query", 5, 10)
        self.assertEqual(response, [])

    def test_other_no_results_messages_are_not_silently_treated_as_empty(self):
        messages = [
            "No results found",
            "No results found. token=do-not-print-this",
            "Provider failed: No results found.",
        ]
        for message in messages:
            with self.subTest(message=message):
                with fake_ddgs(FakeDDGSException(message)):
                    with self.assertRaises(ProviderError) as raised:
                        DDGSProvider("duckduckgo").search("agent memory", 5, 10)
                self.assertEqual(raised.exception.code, "PROVIDER_ERROR")
                self.assertNotIn("do-not-print-this", raised.exception.message)

    def test_unexpected_ddgs_error_is_safely_handled_by_agent(self):
        with fake_ddgs(RuntimeError("https://example.org/?token=do-not-print-this")):
            response = web_search("agent memory", provider=DDGSProvider("duckduckgo"))
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["results"], [])
        self.assertEqual(response["errors"][0]["code"], "PROVIDER_ERROR")
        self.assertNotIn("do-not-print-this", json.dumps(response))
        self.assertIs(response["metadata"]["is_mock"], False)


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "agent2", *args],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )

    def test_demo_outputs_json(self):
        process = self.run_cli("--demo", "--query", "多智能体记忆", "--top-k", "2")
        self.assertEqual(process.returncode, 0, process.stderr)
        response = json.loads(process.stdout)
        self.assertEqual(response["status"], "success")
        self.assertEqual(response["query"], "多智能体记忆")
        self.assertIs(response["metadata"]["is_mock"], True)
        self.assertLessEqual(len(response["results"]), 2)

    def test_invalid_request_returns_nonzero(self):
        process = self.run_cli("--demo", "--query", "agent memory", "--top-k", "0")
        self.assertNotEqual(process.returncode, 0)

    def test_demo_outputs_utf8_with_legacy_pipe_encoding(self):
        query = "多智能体记忆 🦄"
        for encoding in ("gbk", "ascii"):
            with self.subTest(encoding=encoding), patch.dict(
                "os.environ", {"PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"}
            ):
                process = self.run_cli("--demo", "--query", query, "--top-k", "2")
                self.assertEqual(process.returncode, 0, process.stderr)
                response = json.loads(process.stdout)
                self.assertEqual(response["status"], "success")
                self.assertEqual(response["query"], query)


if __name__ == "__main__":
    unittest.main()
