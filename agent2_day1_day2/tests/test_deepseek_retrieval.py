"""Offline checks for the local paid-search boundary and evidence handling."""

import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from agent2.deepseek_retrieval import DeepSeekRetrievalAgent, PROVENANCE, _NoRedirect


ENDPOINT = "https://api.deepseek.com/v1/tools/search"
KEY = "offline-secret-not-a-real-key"


def source(path="one", **changes):
    row = {"title": "Retrieval augmented generation", "url": f"https://example.org/{path}",
           "content": "Retrieval uses external sources to support generation."}
    row.update(changes)
    return row


class FakeResponse(io.BytesIO):
    def __init__(self, payload=None, *, body=None, status=200, url=ENDPOINT):
        super().__init__(body if body is not None else json.dumps(payload).encode("utf-8"))
        self.status = status
        self.url = url
        self.read_sizes = []

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def read1(self, size):
        self.read_sizes.append(size)
        return super().read1(size)


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class DeepSeekRetrievalTests(unittest.TestCase):
    def make_agent(self, payload=None, **options):
        remote = options.pop("remote", None)
        remote = remote if remote is not None else FakeResponse(payload or {"results": [source()]})
        opener = FakeOpener(remote)
        return DeepSeekRetrievalAgent(api_key=KEY, opener=opener, **options), opener

    def run_agent(self, payload=None, **options):
        agent, opener = self.make_agent(payload, **options)
        return agent.run({"query": "retrieval augmented generation", "top_k": 2}), opener

    def test_request_is_fixed_authenticated_bounded_and_content_based(self):
        result, opener = self.run_agent()
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(opener.calls), 1)
        request, timeout = opener.calls[0]
        self.assertEqual(request.full_url, ENDPOINT)
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + KEY)
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("Accept-encoding"), "identity")
        self.assertEqual(json.loads(request.data), {"query": "retrieval augmented generation", "count": 2, "need_content": True})
        self.assertLessEqual(timeout, 30)
        row = result["results"][0]
        self.assertEqual(row["text"], source()["content"])
        self.assertIsNone(row["final_url"])
        self.assertEqual(row["provenance"], PROVENANCE)
        self.assertEqual(result["metadata"]["provider"], "deepseek")
        self.assertFalse(result["metadata"]["is_mock"])
        self.assertNotIn(KEY, json.dumps(result))

    def test_default_opener_installs_redirect_guard(self):
        fake = FakeOpener(FakeResponse({"results": []}))
        with patch("agent2.deepseek_retrieval.build_opener", return_value=fake) as build:
            result = DeepSeekRetrievalAgent(api_key=KEY).run({"query": "RAG"})
        self.assertIsInstance(build.call_args.args[0], _NoRedirect)
        self.assertEqual(result["status"], "no_results")
        for code in (301, 302, 303, 307, 308):
            self.assertIsNone(_NoRedirect().redirect_request(
                Request(ENDPOINT, headers={"Authorization": "Bearer " + KEY}),
                None, code, "redirect", {}, "https://other.example/"))

    def test_hkgai_model_key_is_not_used_as_a_deepseek_search_credential(self):
        opener = FakeOpener(FakeResponse({"results": []}))
        with patch.dict(os.environ, {"MAS_LLM_PROVIDER": "hkgai", "HKGAI_API_KEY": KEY}, clear=True):
            result = DeepSeekRetrievalAgent(opener=opener).run({"query": "RAG"})
        self.assertEqual(result["errors"][0]["code"], "MISSING_API_KEY")
        self.assertEqual(opener.calls, [])
        self.assertNotIn(KEY, json.dumps(result))

    def test_redirect_status_does_not_trigger_second_request(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                result, opener = self.run_agent(remote=HTTPError(ENDPOINT, status, KEY, {}, io.BytesIO(KEY.encode())))
                self.assertEqual(result["errors"][0]["code"], f"HTTP_{status}")
                self.assertEqual(len(opener.calls), 1)
                self.assertNotIn(KEY, json.dumps(result))

    def test_http_failures_keep_status_without_sensitive_body_or_retry(self):
        for status in (202, 400, 401, 402, 403, 408, 429, 500, 504):
            with self.subTest(status=status):
                result, opener = self.run_agent(remote=FakeResponse(body=KEY.encode(), status=status))
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["errors"][0]["code"], f"HTTP_{status}")
                self.assertEqual(len(opener.calls), 1)
                self.assertNotIn(KEY, json.dumps(result))

    def test_timeout_and_connection_failure_are_safe(self):
        for failure, code in ((TimeoutError(KEY), "TIMEOUT"),
                              (URLError(TimeoutError(KEY)), "TIMEOUT"),
                              (URLError(KEY), "NETWORK_ERROR"),
                              (RuntimeError(KEY), "RETRIEVAL_ERROR")):
            with self.subTest(code=code):
                result, opener = self.run_agent(remote=failure)
                self.assertEqual(result["errors"][0]["code"], code)
                self.assertEqual(len(opener.calls), 1)
                self.assertNotIn(KEY, json.dumps(result))

    def test_size_limit_reads_at_most_limit_plus_one(self):
        remote = FakeResponse(body=b"x" * 1000)
        result, _ = self.run_agent(remote=remote, max_response_bytes=100)
        self.assertEqual(result["errors"][0]["code"], "RESPONSE_TOO_LARGE")
        self.assertEqual(remote.read_sizes, [101])

    def test_read_budget_is_checked_between_chunks(self):
        agent, opener = self.make_agent()
        with patch.object(opener.response, "read1", side_effect=[b'{"res', AssertionError("extra read")]) as read:
            with patch("agent2.deepseek_retrieval.perf_counter", side_effect=[0, 0, 0, 46, 46]):
                result = agent.run({"query": "RAG"})
        self.assertEqual(result["errors"][0]["code"], "TIMEOUT")
        self.assertEqual(read.call_count, 1)

    def test_response_exactly_at_size_limit_is_accepted(self):
        body = b'{"results":[]}'
        remote = FakeResponse(body=body)
        result, _ = self.run_agent(remote=remote, max_response_bytes=len(body))
        self.assertEqual(result["status"], "no_results")
        self.assertEqual(remote.read_sizes, [len(body) + 1, 1])

    def test_empty_content_never_uses_summary_or_snippet(self):
        for content in (None, "", "  "):
            with self.subTest(content=content):
                result, _ = self.run_agent({"results": [source(content=content, summary="Invented answer", snippet="Not page text")]})
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["results"], [])
                self.assertEqual(result["errors"][0]["code"], "EMPTY_CONTENT")

    def test_partial_content_retains_good_source_and_error(self):
        result, _ = self.run_agent({"results": [source("bad", content=""), source("good")]})
        self.assertEqual(result["status"], "partial_success")
        self.assertEqual(len(result["results"]), 1)
        self.assertTrue(result["results"][0]["url"].endswith("/good"))
        self.assertEqual(result["errors"][0]["code"], "EMPTY_CONTENT")

    def test_actual_empty_search_is_not_an_http_error(self):
        result, _ = self.run_agent({"results": []})
        self.assertEqual(result["status"], "no_results")
        self.assertEqual(result["results"], [])
        self.assertEqual(result["errors"], [])

    def test_duplicate_urls_keep_first_content_and_original_url(self):
        result, _ = self.run_agent({"results": [source("same?utm_source=test"), source("same", content="Second version")]})
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["text"], source()["content"])
        self.assertTrue(result["results"][0]["url"].endswith("?utm_source=test"))

    def test_text_and_title_bounds_are_explicit(self):
        result, _ = self.run_agent({"results": [source(content="x" * 175223, title="y" * 1000)]})
        row = result["results"][0]
        self.assertEqual(len(row["text"]), 4000)
        self.assertEqual(len(row["title"]), 500)
        self.assertTrue(row["truncated"])
        self.assertGreaterEqual(row["relevance_score"], 0)
        self.assertLessEqual(row["relevance_score"], 1)

    def test_invalid_shapes_and_encoding_are_reported(self):
        bodies = [b"not json", b"\xff", b"[]", b'{}', b'{"results":null}',
                  json.dumps({"results": [source(), source(), source()]}).encode()]
        for body in bodies:
            with self.subTest(body=body[:30]):
                result, _ = self.run_agent(remote=FakeResponse(body=body))
                self.assertEqual(result["errors"][0]["code"], "INVALID_RESPONSE")

    def test_invalid_sources_are_excluded(self):
        for row in (None, {}, source(url="file:///secret"), source(url="https://user:secret@example.org"),
                    source(url="https://example.org/" + "x" * 4096), source(title=" "),
                    source(content=123)):
            with self.subTest(row=row):
                result, _ = self.run_agent({"results": [row]})
                self.assertEqual(result["results"], [])
                self.assertEqual(result["errors"][0]["code"], "INVALID_SOURCE")

    def test_query_limits_do_not_silently_truncate(self):
        for query, expected in (("字" * 128, "no_results"), ("字" * 129, "error"), (" ", "error")):
            agent, opener = self.make_agent({"results": []})
            result = agent.run({"query": query, "top_k": 1})
            self.assertEqual(result["status"], expected)
            if expected == "error":
                self.assertEqual(len(opener.calls), 0)
                self.assertEqual(result["errors"][0]["code"], "INVALID_REQUEST")
            else:
                self.assertEqual(json.loads(opener.calls[0][0].data)["query"], query)

    def test_invalid_configuration_and_count_do_not_send_request(self):
        for options in ({"timeout": 31}, {"timeout": float("nan")}, {"total_timeout": 46},
                        {"max_chars": 4001}, {"max_response_bytes": 0}):
            agent, opener = self.make_agent(**options)
            result = agent.run({"query": "RAG"})
            self.assertEqual(result["errors"][0]["code"], "INVALID_CONFIG")
            self.assertEqual(opener.calls, [])
        for count in (0, True, 6):
            agent, opener = self.make_agent()
            result = agent.run({"query": "RAG", "top_k": count})
            self.assertEqual(result["errors"][0]["code"], "INVALID_REQUEST")
            self.assertEqual(opener.calls, [])

    def test_missing_key_and_invalid_header_characters_do_not_send_request(self):
        for key, code in (("", "MISSING_API_KEY"), (None, "MISSING_API_KEY"),
                          ("secret\nHeader: value", "INVALID_API_KEY")):
            opener = FakeOpener(FakeResponse({"results": []}))
            with patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""}):
                result = DeepSeekRetrievalAgent(api_key=key, opener=opener).run({"query": "RAG"})
            self.assertEqual(result["errors"][0]["code"], code)
            self.assertEqual(opener.calls, [])

    def test_environment_key_is_used_only_when_not_explicit(self):
        opener = FakeOpener(FakeResponse({"results": []}))
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": KEY}):
            result = DeepSeekRetrievalAgent(opener=opener).run({"query": "RAG"})
        self.assertEqual(result["status"], "no_results")
        self.assertEqual(opener.calls[0][0].get_header("Authorization"), "Bearer " + KEY)

    def test_unexpected_final_endpoint_is_rejected(self):
        result, _ = self.run_agent(remote=FakeResponse({"results": [source()]}, url="https://other.example/"))
        self.assertEqual(result["errors"][0]["code"], "UNEXPECTED_REDIRECT")


if __name__ == "__main__":
    unittest.main()
