"""Bounded recovery and history decisions, using deterministic offline failures."""

import json
from pathlib import Path
import socket
from unittest.mock import patch

import pytest
from jsonschema import Draft202012Validator

from agent2.pages import PageFetcher
from agent2.providers import ProviderError
from agent2.retrieval import RetrievalAgent


class Clock:
    def __init__(self):
        self.now = 10.0

    def __call__(self):
        return self.now

    def advance(self, value):
        self.now += value


def row(host, title="Agent memory", snippet="Agent memory paper"):
    return {"title": title, "url": f"https://{host}/paper", "snippet": snippet}


def page(url, **changes):
    result = {"url": url, "final_url": url, "status": "success", "title": "Agent memory",
              "text": "Agent memory evidence", "truncated": False, "error": None}
    result.update(changes)
    return result


def failure(code):
    return {"status": "error", "error": {"code": code, "message": "private transport detail"}}


class Provider:
    name, backend, is_mock = "offline-test", "fixture", False

    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def search(self, query, top_k, timeout):
        self.calls.append((query, top_k, timeout))
        return self.rows[:top_k]


class Fetcher:
    def __init__(self, responses=None):
        self.responses, self.calls = responses or {}, []

    def fetch(self, url):
        self.calls.append(url)
        values = self.responses.get(url)
        result = values.pop(0) if values else page(url)
        if isinstance(result, Exception):
            raise result
        return result


class History:
    def __init__(self, preferred=(), deprioritized=()):
        self.preferred, self.deprioritized = preferred, deprioritized
        self.queries = []

    def plan(self, query):
        self.queries.append(query)
        return {"preferred_domains": list(self.preferred), "deprioritized_domains": list(self.deprioritized)}


def schema_check(result):
    path = Path(__file__).resolve().parents[1] / "schemas" / "retrieval_response.schema.json"
    Draft202012Validator(json.loads(path.read_text())).validate(result)


@pytest.mark.parametrize("initial", [failure("TIMEOUT"), failure("DNS_ERROR"), TimeoutError("private")])
def test_transient_failure_recovers_and_records_only_final_observation(initial):
    url = row("one.example")["url"]
    fetcher, observations = Fetcher({url: [initial, page(url)]}), []
    result = RetrievalAgent(Provider([row("one.example")]), fetcher=fetcher).run(
        {"query": "memory", "top_k": 1}, observations=observations)
    assert result["status"] == "success"
    assert fetcher.calls == [url, url]
    assert observations == [{"url": url, "success": True, "error_code": ""}]
    assert result["metadata"]["pages_attempted"] == 1
    schema_check(result)


@pytest.mark.parametrize("code", ["HTTP_ERROR", "TLS_ERROR", "BLOCKED_URL", "INVALID_URL",
                                  "PAGE_TOO_LARGE", "UNSUPPORTED_CONTENT", "FETCH_ERROR"])
def test_nontransient_errors_are_not_retried(code):
    url = row("bad.example")["url"]
    fetcher = Fetcher({url: [failure(code)]})
    result = RetrievalAgent(Provider([row("bad.example"), row("good.example")]), fetcher=fetcher,
                            page_retries=2).run({"query": "memory", "top_k": 1})
    assert fetcher.calls.count(url) == 1
    assert result["status"] == "partial_success"
    assert result["results"][0]["url"] == row("good.example")["url"]
    assert "private transport detail" not in json.dumps(result)


def test_retry_limit_exhausted_still_reads_spare_and_keeps_safe_error():
    bad = row("bad.example")["url"]
    fetcher = Fetcher({bad: [failure("DNS_ERROR")] * 3})
    observations = []
    result = RetrievalAgent(Provider([row("bad.example"), row("good.example")]), fetcher=fetcher,
                            page_retries=2).run({"query": "memory", "top_k": 1}, observations=observations)
    assert fetcher.calls.count(bad) == 3
    assert result["status"] == "partial_success"
    assert result["errors"] == [{"code": "DNS_ERROR", "message": "Could not read search candidate 1."}]
    assert observations[0] == {"url": bad, "success": False, "error_code": "DNS_ERROR"}
    assert result["metadata"]["pages_attempted"] == 2
    schema_check(result)


def test_zero_page_retries_makes_one_attempt():
    url = row("one.example")["url"]
    fetcher = Fetcher({url: [failure("TIMEOUT")]})
    result = RetrievalAgent(Provider([row("one.example")]), fetcher=fetcher, page_retries=0).run({"query": "memory"})
    assert len(fetcher.calls) == 1
    assert result["status"] == "error"


@pytest.mark.parametrize("status,expected", [(500, 2), (502, 2), (503, 2), (504, 2),
                                             (403, 1), (429, 1), (501, 1)])
def test_real_page_fetcher_retries_only_selected_temporary_http_errors(status, expected):
    calls = []

    def transport(*args):
        calls.append(args)
        return (status, {}, b"") if len(calls) == 1 else (200, {"content-type": "text/plain"}, b"Evidence")

    resolver = lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))]
    result = RetrievalAgent(Provider([row("one.example")]), fetcher=PageFetcher(
        transport=transport, resolver=resolver)).run({"query": "memory"})
    assert len(calls) == expected
    assert result["status"] == ("success" if expected == 2 else "error")


def test_budget_preserves_completed_page_and_stops_next_candidate():
    clock = Clock()

    class SlowFetcher(Fetcher):
        def fetch(self, url):
            result = super().fetch(url)
            clock.advance(2)
            return result

    fetcher, observations = SlowFetcher(), []
    with patch("agent2.retrieval.perf_counter", clock):
        result = RetrievalAgent(Provider([row("one.example"), row("two.example")]), fetcher=fetcher,
                                total_timeout=1).run({"query": "memory"}, observations=observations)
    assert result["status"] == "partial_success"
    assert len(result["results"]) == len(fetcher.calls) == len(observations) == 1
    assert [e["code"] for e in result["errors"]] == ["BUDGET_EXHAUSTED"]
    # This intentionally demonstrates the documented soft scheduling limit:
    # a custom blocking call is not falsely reported as killed at one second.
    assert result["execution_time"] == 2
    schema_check(result)


def test_search_retry_uses_remaining_budget():
    clock = Clock()

    class RetryProvider(Provider):
        def search(self, query, top_k, timeout):
            self.calls.append(timeout)
            if len(self.calls) == 1:
                clock.advance(0.75)
                raise ProviderError("TIMEOUT", "Safe timeout", retryable=True)
            return []

    provider = RetryProvider([])
    with patch("agent2.retrieval.perf_counter", clock), patch("agent2.search.sleep"):
        result = RetrievalAgent(provider, total_timeout=1).run({"query": "memory"})
    assert provider.calls == [1, 0.25]
    assert result["status"] == "no_results"


def test_search_overrun_does_not_start_pages_even_with_empty_results():
    clock = Clock()

    class SlowProvider(Provider):
        def search(self, *args):
            clock.advance(3)
            return []

    fetcher = Fetcher()
    with patch("agent2.retrieval.perf_counter", clock):
        result = RetrievalAgent(SlowProvider([]), fetcher=fetcher, total_timeout=2).run({"query": "memory"})
    assert result["status"] == "error"
    assert result["errors"][0]["code"] == "BUDGET_EXHAUSTED"
    assert fetcher.calls == []


def test_retry_is_not_started_after_budget_expires():
    clock = Clock()

    class SlowFailure(Fetcher):
        def fetch(self, url):
            self.calls.append(url)
            clock.advance(2)
            return failure("TIMEOUT")

    fetcher = SlowFailure()
    with patch("agent2.retrieval.perf_counter", clock):
        result = RetrievalAgent(Provider([row("one.example")]), fetcher=fetcher, total_timeout=1).run({"query": "memory"})
    assert len(fetcher.calls) == 1
    assert result["status"] == "error"
    assert any(e["code"] == "BUDGET_EXHAUSTED" for e in result["errors"])


def test_page_deadline_rechecks_dns_time_before_transport():
    clock, calls = Clock(), []

    def resolver(host, port, **kwargs):
        clock.advance(2)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))]

    fetcher = PageFetcher(resolver=resolver, transport=lambda *args: calls.append(args))
    with patch("agent2.pages.perf_counter", clock):
        result = fetcher.fetch("https://one.example", deadline=11)
    assert calls == []
    assert result["error"]["code"] == "BUDGET_EXHAUSTED"


def test_transport_receives_remaining_budget_instead_of_default_timeout():
    clock, timeouts = Clock(), []

    def resolver(host, port, **kwargs):
        clock.advance(0.5)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))]

    def transport(url, address, timeout, limit):
        timeouts.append(timeout)
        return 200, {"content-type": "text/plain"}, b"Evidence"

    with patch("agent2.pages.perf_counter", clock):
        result = PageFetcher(resolver=resolver, transport=transport).fetch("https://one.example", deadline=11)
    assert timeouts == [0.5]
    assert result["status"] == "success"


def test_history_prioritizes_readable_domains_only_for_equal_relevance():
    history, fetcher = History(preferred=["preferred.example"], deprioritized=["bad.example"]), Fetcher()
    provider = Provider([row("bad.example"), row("preferred.example"), row("unknown.example")])
    result = RetrievalAgent(provider, fetcher=fetcher, history=history).run({"query": "agent memory", "top_k": 2})
    assert fetcher.calls == [row("preferred.example")["url"], row("unknown.example")["url"], row("bad.example")["url"]]
    assert history.queries == ["agent memory"]
    assert result["results"][0]["url"] == row("preferred.example")["url"]


def test_history_does_not_promote_irrelevant_pages_over_relevant_pages():
    history, fetcher = History(preferred=["preferred.example"]), Fetcher()
    irrelevant = row("preferred.example", "Cooking", "Recipes")
    RetrievalAgent(Provider([irrelevant, row("relevant.example")]), fetcher=fetcher,
                   history=history).run({"query": "agent memory", "top_k": 1})
    assert fetcher.calls[0] == row("relevant.example")["url"]


def test_broken_history_returns_evidence_and_observable_safe_warning():
    class BrokenHistory:
        def plan(self, query):
            raise ValueError("private file path")

    result = RetrievalAgent(Provider([row("one.example")]), fetcher=Fetcher(), history=BrokenHistory()).run({"query": "memory"})
    assert result["status"] == "partial_success"
    assert result["errors"][0]["code"] == "HISTORY_READ_ERROR"
    assert "private file path" not in json.dumps(result)
    assert result["results"]


def test_observations_are_owned_by_each_caller_and_no_state_leaks_between_tasks():
    agent = RetrievalAgent(Provider([row("one.example")]), fetcher=Fetcher())
    first, second = [], []
    agent.run({"query": "memory"}, observations=first)
    first_snapshot = list(first)
    agent.run({"query": "other"}, observations=second)
    assert first == first_snapshot
    assert first == second
    assert first is not second


def test_duplicates_invalid_urls_empty_pages_and_bad_site_leave_good_result():
    good, empty, bad = row("good.example"), row("empty.example"), row("bad.example")
    provider = Provider([good, {**good, "url": good["url"] + "#section"}, empty, bad,
                         {"title": "Bad URL", "url": "file:///etc/passwd", "snippet": ""}])
    fetcher = Fetcher({empty["url"]: [page(empty["url"], text=" ")], bad["url"]: [failure("BLOCKED_URL")]})
    result = RetrievalAgent(provider, fetcher=fetcher).run({"query": "memory", "top_k": 3})
    assert result["status"] == "partial_success"
    assert [source["url"] for source in result["results"]] == [good["url"]]
    assert len(fetcher.calls) == 3
    assert result["metadata"]["duplicates_removed"] == 1
    schema_check(result)


@pytest.mark.parametrize("options", [{"page_retries": -1}, {"page_retries": 3}, {"page_retries": True},
                                      {"total_timeout": 0}, {"total_timeout": 301}, {"total_timeout": float("nan")},
                                      {"total_timeout": True}])
def test_invalid_new_configuration_has_no_network_side_effects(options):
    provider, fetcher = Provider([]), Fetcher()
    result = RetrievalAgent(provider, fetcher=fetcher, **options).run({"query": "memory"})
    assert result["errors"][0]["code"] == "INVALID_CONFIG"
    assert not provider.calls and not fetcher.calls
