"""Bounded cross-service fallback; these fixtures make no live network calls."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Barrier

import jsonschema
import pytest

from agent2.providers import DDGSProvider, ProviderError
from agent2.retrieval import RetrievalAgent
from agent2.search import WebSearchAgent


ROW = {"title": "Agent memory study", "href": "https://example.org/memory",
       "body": "Agent memory evidence."}
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def backends(monkeypatch):
    from ddgs.engines import ENGINES
    monkeypatch.setitem(ENGINES, "text", {name: object() for name in DDGSProvider.DEFAULT_BACKENDS})


def queued(monkeypatch, outcomes):
    calls = []

    def execute(query, top_k, timeout, backend):
        calls.append((query, top_k, timeout, backend))
        outcome = outcomes[backend]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(DDGSProvider, "_search_one", staticmethod(execute))
    return calls


def validate_schema(response, filename="search_response.schema.json"):
    schema = json.loads((ROOT / "schemas" / filename).read_text())
    jsonschema.validate(response, schema)


def test_default_falls_through_two_blocked_services_and_records_actual_backend(monkeypatch, backends):
    calls = queued(monkeypatch, {
        "duckduckgo": ProviderError("HTTP_ERROR", "Search provider returned HTTP 202."),
        "brave": ProviderError("RATE_LIMITED", "Search provider returned HTTP 429. Try again later."),
        "yahoo": [ROW],
    })
    result = WebSearchAgent(max_retries=2).run({"query": "agent memory", "top_k": 2})
    assert result["status"] == "success"
    assert result["errors"] == []
    assert result["metadata"]["backend"] == "yahoo"
    assert result["metadata"]["configured_backend"] == "auto"
    assert [call[-1] for call in calls] == ["duckduckgo", "brave", "yahoo"]
    assert [item["code"] for item in result["metadata"]["backend_attempts"]] == [
        "HTTP_ERROR", "RATE_LIMITED", ""]
    assert result["metadata"]["attempts"] == 1
    assert result["results"][0]["url"] == ROW["href"]
    validate_schema(result)


def test_all_services_failed_is_error_and_does_not_restart_chain(monkeypatch, backends):
    calls = queued(monkeypatch, {name: ProviderError("RATE_LIMITED", "Search provider returned HTTP 429.")
                                 for name in DDGSProvider.DEFAULT_BACKENDS})
    result = WebSearchAgent(max_retries=2).run({"query": "agent memory"})
    assert result["status"] == "error"
    assert result["results"] == []
    assert result["errors"][0]["code"] == "RATE_LIMITED"
    assert len(calls) == len(result["metadata"]["backend_attempts"]) == 4
    assert result["metadata"]["attempts"] == 1
    assert result["metadata"]["backend"] == "startpage"
    validate_schema(result)


def test_empty_service_falls_back_but_all_clean_empty_responses_are_no_results(monkeypatch, backends):
    calls = queued(monkeypatch, {name: [] for name in DDGSProvider.DEFAULT_BACKENDS})
    result = WebSearchAgent().run({"query": "uncommon query"})
    assert result["status"] == "no_results" and not result["errors"]
    assert len(calls) == 4
    assert {item["status"] for item in result["metadata"]["backend_attempts"]} == {"no_results"}


def test_one_failed_service_is_not_hidden_by_later_empty_services(monkeypatch, backends):
    outcomes = {name: [] for name in DDGSProvider.DEFAULT_BACKENDS}
    outcomes["duckduckgo"] = ProviderError("HTTP_ERROR", "Search provider returned HTTP 202.")
    queued(monkeypatch, outcomes)
    result = WebSearchAgent().run({"query": "agent memory"})
    assert result["status"] == "error"
    assert result["errors"][0]["code"] == "HTTP_ERROR"
    assert result["metadata"]["backend"] == "startpage"


def test_explicit_backend_never_switches_service(monkeypatch, backends):
    calls = queued(monkeypatch, {"brave": ProviderError("HTTP_FORBIDDEN", "Search provider returned HTTP 403.")})
    result = WebSearchAgent(DDGSProvider("brave"), max_retries=2).run({"query": "agent memory"})
    assert result["status"] == "error"
    assert [call[-1] for call in calls] == ["brave"]
    assert result["metadata"]["configured_backend"] == "brave"


def test_invalid_engine_selection_stops_fallback(monkeypatch, backends):
    calls = queued(monkeypatch, {"duckduckgo": ProviderError("INVALID_CONFIG", "Engine selection mismatch.")})
    result = WebSearchAgent().run({"query": "agent memory"})
    assert result["errors"][0]["code"] == "INVALID_CONFIG"
    assert len(calls) == 1


def test_default_budget_is_shared_across_four_timeouts_without_outer_retry(monkeypatch, backends):
    now = [0.0]
    calls = []
    monkeypatch.setattr("agent2.providers.perf_counter", lambda: now[0])

    def timeout(query, top_k, budget, backend):
        calls.append((backend, budget))
        now[0] += budget
        raise ProviderError("TIMEOUT", "Search request timed out.", retryable=True)

    monkeypatch.setattr(DDGSProvider, "_search_one", staticmethod(timeout))
    result = WebSearchAgent(timeout=12, max_retries=2).run({"query": "agent memory"})
    assert calls == [(name, 3.0) for name in DDGSProvider.DEFAULT_BACKENDS]
    assert now[0] == 12.0
    assert result["metadata"]["attempts"] == 1
    assert result["errors"][0]["code"] == "TIMEOUT"


def test_overrunning_transport_starts_no_extra_service(monkeypatch, backends):
    now = [0.0]
    calls = []
    monkeypatch.setattr("agent2.providers.perf_counter", lambda: now[0])

    def timeout(query, top_k, budget, backend):
        calls.append(backend)
        now[0] += 30
        raise ProviderError("TIMEOUT", "Search request timed out.", retryable=True)

    monkeypatch.setattr(DDGSProvider, "_search_one", staticmethod(timeout))
    result = WebSearchAgent(timeout=10).run({"query": "agent memory"})
    assert calls == ["duckduckgo"]
    assert result["status"] == "error"
    assert result["metadata"]["backend_attempts"][0]["duration_s"] == 30


def test_concurrent_calls_do_not_share_selected_backend_or_attempts(monkeypatch, backends):
    barrier = Barrier(2, timeout=5)

    def execute(query, top_k, timeout, backend):
        if backend == "duckduckgo":
            barrier.wait()
            if query == "fallback":
                raise ProviderError("RATE_LIMITED", "Search provider returned HTTP 429.")
        return [ROW]

    monkeypatch.setattr(DDGSProvider, "_search_one", staticmethod(execute))
    provider = DDGSProvider()
    with ThreadPoolExecutor(max_workers=2) as executor:
        direct, fallback = list(executor.map(
            lambda query: WebSearchAgent(provider).run({"query": query}), ("direct", "fallback")))
    assert direct["metadata"]["backend"] == "duckduckgo"
    assert fallback["metadata"]["backend"] == "brave"
    assert len(direct["metadata"]["backend_attempts"]) == 1
    assert len(fallback["metadata"]["backend_attempts"]) == 2
    assert provider.backend == "auto"


def test_retrieval_budget_wrapper_preserves_fallback_provenance(monkeypatch, backends):
    queued(monkeypatch, {"duckduckgo": ProviderError("HTTP_ERROR", "Search provider returned HTTP 202."),
                         "brave": [ROW]})

    class Fetcher:
        def fetch(self, url):
            return {"status": "success", "title": "Agent memory study", "final_url": url,
                    "text": "Agent memory evidence.", "truncated": False}

    result = RetrievalAgent(fetcher=Fetcher()).run({"query": "agent memory", "top_k": 1})
    assert result["status"] == "success"
    assert result["metadata"]["backend"] == "brave"
    assert len(result["metadata"]["backend_attempts"]) == 2
    validate_schema(result, "retrieval_response.schema.json")


def test_real_ddgs_parsers_move_past_http_202_and_429(monkeypatch):
    """Exercise the pinned engines, not just the fake per-service interface."""
    from types import SimpleNamespace
    from unittest.mock import Mock
    urls = []
    yahoo_html = ('<html><body><div class="relsrch"><div class="Title">'
                  '<a href="https://example.org/memory"><h3>Agent memory study</h3></a>'
                  '</div><div class="Text">Agent memory evidence.</div></div></body></html>')

    def request(method, url, **options):
        urls.append(url)
        if "duckduckgo.com" in url:
            status, body = 202, "private token=never-report-this"
        elif "brave.com" in url:
            status, body = 429, "private token=never-report-this"
        else:
            assert "yahoo.com" in url
            status, body = 200, yahoo_html
        return SimpleNamespace(status_code=status, text=body, content=body.encode())

    monkeypatch.setattr("ddgs.base.HttpClient", lambda **kwargs: SimpleNamespace(
        client=Mock(), request=Mock(side_effect=request)))
    result = WebSearchAgent().run({"query": "agent memory", "top_k": 1})
    assert result["status"] == "success"
    assert len(urls) == 3
    assert result["metadata"]["backend"] == "yahoo"
    assert result["results"][0]["url"] == "https://example.org/memory"
    assert "never-report-this" not in json.dumps(result)
    assert [item["code"] for item in result["metadata"]["backend_attempts"]] == [
        "HTTP_ERROR", "RATE_LIMITED", ""]
