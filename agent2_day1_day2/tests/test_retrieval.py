"""Offline end-to-end checks for search, page reading, and ranking."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent2.__main__ import main
from agent2.providers import MockProvider, ProviderError
from agent2.retrieval import RetrievalAgent, retrieve_pages

try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None


def result(path, title="Agent memory", snippet="Research on agent memory"):
    return {"title": title, "url": f"https://example.org/{path}", "snippet": snippet}


def page(url, *, text="Agent memory research", title="Agent memory", final_url=None, **changes):
    value = {
        "url": url, "final_url": final_url or url, "status": "success",
        "title": title, "text": text, "truncated": False, "error": None,
    }
    value.update(changes)
    return value


class FakeProvider:
    name = "offline-test"
    backend = "fixture"
    is_mock = False

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def search(self, query, top_k, timeout):
        self.calls.append((query, top_k, timeout))
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows[:top_k]


class FakeFetcher:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        response = self.responses.get(url, page(url))
        if isinstance(response, Exception):
            raise response
        return response


class RetrievalTests(unittest.TestCase):
    def assert_contract(self, response):
        self.assertEqual(response["schema_version"], "1.1")
        self.assertIn(response["status"], {"success", "partial_success", "error", "no_results"})
        self.assertTrue(math.isfinite(response["execution_time"]))
        self.assertGreaterEqual(response["execution_time"], 0)
        self.assertTrue(response["metadata"]["content_is_untrusted"])
        self.assertEqual(response["metadata"]["ranking"], "weighted_term_coverage")
        for row in response["results"]:
            self.assertEqual(set(row), {
                "title", "url", "snippet", "final_url", "text", "truncated", "relevance_score"})
            self.assertTrue(row["text"].strip())
            self.assertIsInstance(row["truncated"], bool)
            self.assertGreaterEqual(row["relevance_score"], 0)
            self.assertLessEqual(row["relevance_score"], 1)
        self.assertEqual(json.loads(json.dumps(response, allow_nan=False)), response)

    def test_public_function_reads_candidates_and_keeps_source_identity(self):
        provider = FakeProvider([result("one"), result("two")])
        fetcher = FakeFetcher()
        response = retrieve_pages("agent memory", 2, provider=provider, fetcher=fetcher, timeout=3)
        self.assert_contract(response)
        self.assertEqual(response["status"], "success")
        self.assertEqual(provider.calls, [("agent memory", 4, 3)])
        self.assertEqual(fetcher.calls, ["https://example.org/one", "https://example.org/two"])
        self.assertEqual(response["metadata"]["requested_top_k"], 2)
        self.assertEqual(response["metadata"]["pages_succeeded"], 2)
        self.assertEqual(response["results"][0]["snippet"], "Research on agent memory")

    def test_url_duplicates_are_removed_before_fetch(self):
        provider = FakeProvider([result("paper?utm_source=mail#intro"), result("paper"), result("other")])
        fetcher = FakeFetcher()
        response = RetrievalAgent(provider, fetcher=fetcher).run({"query": "agent memory", "top_k": 2})
        self.assert_contract(response)
        self.assertEqual(len(fetcher.calls), 2)
        self.assertEqual(len(response["results"]), 2)
        self.assertEqual(response["metadata"]["duplicates_removed"], 1)
        self.assertEqual(response["status"], "success")

    def test_redirects_to_same_page_are_removed_after_fetch(self):
        url_a, url_b = "https://example.org/a", "https://example.org/b"
        final = "https://example.org/final"
        provider = FakeProvider([result("a"), result("b")])
        fetcher = FakeFetcher({url_a: page(url_a, final_url=final), url_b: page(url_b, final_url=final + "#body")})
        response = RetrievalAgent(provider, fetcher=fetcher).run({"query": "memory", "top_k": 2})
        self.assertEqual(response["metadata"]["pages_attempted"], 2)
        self.assertEqual(response["metadata"]["duplicates_removed"], 1)
        self.assertEqual(len(response["results"]), 1)
        self.assertEqual(response["results"][0]["url"], url_a)
        self.assertEqual(response["results"][0]["final_url"], final)

    def test_failed_page_is_replaced_by_spare_candidate(self):
        failed = "https://example.org/broken"
        provider = FakeProvider([result("broken"), result("valid"), result("spare")])
        fetcher = FakeFetcher({failed: page(failed, status="error", text="", error={"code": "HTTP_ERROR", "message": "bad"})})
        response = RetrievalAgent(provider, fetcher=fetcher).run({"query": "agent memory", "top_k": 2})
        self.assert_contract(response)
        self.assertEqual(response["status"], "partial_success")
        self.assertEqual([row["url"] for row in response["results"]], ["https://example.org/valid", "https://example.org/spare"])
        self.assertEqual(response["errors"][0]["code"], "HTTP_ERROR")

    def test_ranking_uses_fetched_text_and_page_title(self):
        low, high = "https://example.org/low", "https://example.org/high"
        provider = FakeProvider([result("low", "Other", "Cooking"), result("high", "Other", "Cooking")])
        fetcher = FakeFetcher({low: page(low, title="Cooking", text="Recipes and food"), high: page(high, title="Agent memory", text="Agent memory research")})
        response = RetrievalAgent(provider, fetcher=fetcher).run({"query": "agent memory", "top_k": 1})
        self.assertEqual(response["results"][0]["url"], high)
        self.assertGreater(response["results"][0]["relevance_score"], 0)

    def test_all_failed_pages_produce_error_without_fabricated_content(self):
        provider = FakeProvider([result("a"), result("b")])
        fetcher = FakeFetcher({f"https://example.org/{path}": TimeoutError("private network detail") for path in ("a", "b")})
        response = RetrievalAgent(provider, fetcher=fetcher).run({"query": "memory"})
        self.assert_contract(response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["results"], [])
        self.assertEqual(response["metadata"]["pages_succeeded"], 0)
        self.assertNotIn("private network detail", json.dumps(response))

    def test_empty_search_is_not_a_fetch_failure(self):
        fetcher = FakeFetcher()
        response = RetrievalAgent(FakeProvider([]), fetcher=fetcher).run({"query": "memory"})
        self.assert_contract(response)
        self.assertEqual(response["status"], "no_results")
        self.assertEqual(response["errors"], [])
        self.assertEqual(fetcher.calls, [])

    def test_provider_failure_does_not_call_fetcher(self):
        fetcher = FakeFetcher()
        response = RetrievalAgent(FakeProvider(ProviderError("RATE_LIMITED", "Try later")), fetcher=fetcher).run({"query": "memory"})
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["errors"][0]["code"], "RATE_LIMITED")
        self.assertEqual(fetcher.calls, [])

    def test_empty_page_is_filtered(self):
        url = "https://example.org/empty"
        response = RetrievalAgent(FakeProvider([result("empty")]), fetcher=FakeFetcher({url: page(url, text=" \n\t ")})).run({"query": "memory"})
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["results"], [])
        self.assertEqual(response["errors"][0]["code"], "EMPTY_PAGE")

    def test_malformed_fetch_responses_are_safe_errors(self):
        url = "https://example.org/a"
        malformed = [None, [], page(url, truncated="yes"), page(url, final_url=42), page(url, status="error", error="private detail")]
        for value in malformed:
            with self.subTest(value=value):
                response = RetrievalAgent(FakeProvider([result("a")]), fetcher=FakeFetcher({url: value})).run({"query": "memory"})
                self.assert_contract(response)
                self.assertEqual(response["status"], "error")
                self.assertEqual(response["results"], [])
                self.assertNotIn("private detail", json.dumps(response))

    def test_invalid_final_url_is_not_returned_as_evidence(self):
        url = "https://example.org/a"
        response = RetrievalAgent(FakeProvider([result("a")]), fetcher=FakeFetcher({url: page(url, final_url="javascript:alert(1)")})).run({"query": "memory"})
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["results"], [])
        self.assertEqual(response["metadata"]["invalid_removed"], 1)

    def test_error_details_and_invalid_error_codes_are_not_exposed(self):
        url = "https://example.org/a"
        fetched = page(url, status="error", text="", error={"code": "https://private/?token=secret", "message": "private message"})
        response = RetrievalAgent(FakeProvider([result("a")]), fetcher=FakeFetcher({url: fetched})).run({"query": "memory"})
        self.assertEqual(response["errors"][0]["code"], "FETCH_ERROR")
        self.assertNotIn("secret", json.dumps(response))
        self.assertNotIn("private message", json.dumps(response))

    def test_invalid_tasks_do_not_search_or_fetch(self):
        for task in (None, {}, {"query": ""}, {"query": "memory", "top_k": True}, {"query": "memory", "extra": 1}):
            with self.subTest(task=task):
                provider, fetcher = FakeProvider([]), FakeFetcher()
                response = RetrievalAgent(provider, fetcher=fetcher).run(task)
                self.assert_contract(response)
                self.assertEqual(response["errors"][0]["code"], "INVALID_REQUEST")
                self.assertEqual(provider.calls, [])
                self.assertEqual(fetcher.calls, [])

    def test_invalid_candidate_limits_do_not_search_or_fetch(self):
        for limit in (0, 2, 21, True, 4.0):
            with self.subTest(limit=limit):
                provider, fetcher = FakeProvider([]), FakeFetcher()
                response = RetrievalAgent(provider, fetcher=fetcher, candidate_limit=limit).run({"query": "memory", "top_k": 3})
                self.assert_contract(response)
                self.assertEqual(response["errors"][0]["code"], "INVALID_CONFIG")
                self.assertEqual(provider.calls, [])
                self.assertEqual(fetcher.calls, [])

    def test_invalid_search_configuration_does_not_call_provider(self):
        for options in ({"timeout": 0}, {"timeout": float("nan")}, {"max_retries": 9},
                        {"max_chars": 0}, {"max_chars": True}, {"max_chars": 100001}):
            with self.subTest(options=options):
                provider, fetcher = FakeProvider([]), FakeFetcher()
                response = RetrievalAgent(provider, fetcher=fetcher, **options).run({"query": "memory"})
                self.assert_contract(response)
                self.assertEqual(response["errors"][0]["code"], "INVALID_CONFIG")
                self.assertEqual(provider.calls, [])
                self.assertEqual(fetcher.calls, [])

    def test_mock_search_never_fetches_example_urls(self):
        fetcher = FakeFetcher()
        response = RetrievalAgent(MockProvider(), fetcher=fetcher).run({"query": "memory"})
        self.assert_contract(response)
        self.assertEqual(response["status"], "error")
        self.assertEqual(response["errors"][0]["code"], "MOCK_FETCH_DISABLED")
        self.assertEqual(fetcher.calls, [])

    def test_task_identity_unicode_truncation_and_title_fallback(self):
        url = "https://example.org/zh"
        fetched = page(url, title=" ", text="智能体记忆研究", truncated=True)
        response = RetrievalAgent(FakeProvider([result("zh", "中文来源")]), fetcher=FakeFetcher({url: fetched})).run({"task_id": "agent1-004", "query": "  智能体记忆  ", "context": "课程项目", "top_k": 1})
        self.assert_contract(response)
        self.assertEqual(response["task_id"], "agent1-004")
        self.assertEqual(response["query"], "智能体记忆")
        self.assertEqual(response["results"][0]["title"], "中文来源")
        self.assertEqual(response["results"][0]["text"], "智能体记忆研究")
        self.assertTrue(response["results"][0]["truncated"])

    def test_candidate_limit_caps_fetches_and_final_output(self):
        provider = FakeProvider([result(str(i)) for i in range(30)])
        fetcher = FakeFetcher()
        response = RetrievalAgent(provider, fetcher=fetcher, candidate_limit=3).run({"query": "memory", "top_k": 2})
        self.assertEqual(provider.calls[0][1], 3)
        self.assertEqual(len(fetcher.calls), 3)
        self.assertEqual(len(response["results"]), 2)

    def test_custom_fetcher_cannot_exceed_requested_character_limit(self):
        url = "https://example.org/long"
        fetched = page(url, text="  智能体记忆研究与实际应用  ")
        response = RetrievalAgent(FakeProvider([result("long")]), fetcher=FakeFetcher({url: fetched}), max_chars=5).run({"query": "记忆", "top_k": 1})
        self.assert_contract(response)
        self.assertEqual(response["results"][0]["text"], "智能体记忆")
        self.assertTrue(response["results"][0]["truncated"])

    @unittest.skipIf(Draft202012Validator is None, "Install requirements-test.txt for JSON Schema checks")
    def test_v11_schema_accepts_uppercase_http_scheme(self):
        url = "HTTPS://EXAMPLE.ORG/article"
        response = RetrievalAgent(FakeProvider([{"title": "Memory", "url": url, "snippet": "Research"}]), fetcher=FakeFetcher()).run({"query": "memory", "top_k": 1})
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "retrieval_response.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(response["status"], "success")
        self.assertEqual(response["results"][0]["url"], url)
        Draft202012Validator(schema).validate(response)

    @unittest.skipIf(Draft202012Validator is None, "Install requirements-test.txt for JSON Schema checks")
    def test_v11_schema_accepts_all_pipeline_statuses(self):
        schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "retrieval_response.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        bad_url = "https://example.org/bad"
        scenarios = [
            (FakeProvider([result("good")]), FakeFetcher(), {"query": "memory"}, "success"),
            (FakeProvider([result("bad"), result("good")]), FakeFetcher({bad_url: TimeoutError("private")}), {"query": "memory"}, "partial_success"),
            (FakeProvider([]), FakeFetcher(), {"query": "memory"}, "no_results"),
            (FakeProvider([]), FakeFetcher(), {}, "error"),
            (MockProvider(), FakeFetcher(), {"query": "memory"}, "error"),
        ]
        for provider, fetcher, task, status in scenarios:
            with self.subTest(status=status, task=task):
                response = RetrievalAgent(provider, fetcher=fetcher).run(task)
                self.assertEqual(response["status"], status)
                validator.validate(response)


class RetrievalCommandLineTests(unittest.TestCase):
    def test_url_mode_prints_page_json_and_reports_success_or_failure(self):
        url = "https://example.org/page"
        for status, expected_code in (("success", 0), ("error", 1)):
            with self.subTest(status=status):
                response = page(url, status=status)
                output = io.StringIO()
                with patch.object(sys, "argv", ["agent2", "--url", url, "--timeout", "3", "--max-chars", "123"]), \
                     patch("agent2.pages.fetch_page", return_value=response) as fetch, redirect_stdout(output):
                    exit_code = main()
                fetch.assert_called_once_with(url, max_chars=123, timeout=3.0)
                self.assertEqual(exit_code, expected_code)
                self.assertEqual(json.loads(output.getvalue()), response)

    def test_read_pages_mode_passes_json_task_and_options(self):
        task = {"task_id": "delegated-4", "query": "智能体记忆", "context": "课程项目", "top_k": 2}
        response = {"status": "partial_success", "results": [], "errors": [{"code": "HTTP_ERROR", "message": "Page failed"}]}
        with tempfile.TemporaryDirectory() as directory:
            task_path = Path(directory) / "task.json"
            task_path.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with patch.object(sys, "argv", ["agent2", "--task", str(task_path), "--read-pages", "--timeout", "2", "--max-retries", "0", "--max-chars", "321"]), \
                 patch("agent2.retrieval.RetrievalAgent") as agent_class, redirect_stdout(output):
                agent_class.return_value.run.return_value = response
                exit_code = main()
            self.assertEqual(agent_class.call_args.kwargs, {"timeout": 2.0, "max_retries": 0, "max_chars": 321})
            agent_class.return_value.run.assert_called_once_with(task)
            self.assertEqual(exit_code, 0)
            self.assertEqual(json.loads(output.getvalue()), response)

    def test_demo_rejects_page_modes_without_network_calls(self):
        for arguments in (["--demo", "--query", "memory", "--read-pages"],
                          ["--demo", "--url", "https://example.org/demo"]):
            with self.subTest(arguments=arguments):
                stderr = io.StringIO()
                with patch.object(sys, "argv", ["agent2", *arguments]), \
                     patch("agent2.pages.fetch_page") as fetch, \
                     patch("agent2.retrieval.RetrievalAgent") as agent_class, redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as raised:
                        main()
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("demo URLs must not be fetched", stderr.getvalue())
                fetch.assert_not_called()
                agent_class.assert_not_called()


if __name__ == "__main__":
    unittest.main()
