"""Errors remain useful across research boundaries without copying secrets."""

import copy
import json
from unittest.mock import Mock

import pytest

from agent2.diagnostics import safe_error_message, valid_backend_diagnostics
from agent2.research import ResearchAgent
from agent2.retrieval import RetrievalAgent
from agent2.providers import ProviderError, SearchResults
from agent2.search import WebSearchAgent


@pytest.mark.parametrize("private", [
    "Bearer fixture-token", "Basic ZmFrZTpmYWtl", "api_key=fixture-key",
    '"password": "fixture-password"', "access_token='fixture-token'",
    "sk-1234567890abcdef", "https://user:pass@example.org/a?token=fixture-token",
    r"C:\Users\someone\.env", "/home/someone/.env",
    "api\x1b[31m_key=fixture-key", "api\x00_key=fixture-key",
    "Authorization: Token fixture-token", "ghp_fixturetoken", "github_pat_fixturetoken",
])
def test_preserve_status_and_backend_while_redacting_private_detail(private):
    original = f"yahoo HTTP 429: retry later; detail={private}"
    message = safe_error_message(original)
    assert "yahoo HTTP 429: retry later" in message
    assert private not in message
    assert "fixture-" not in message
    assert "someone" not in message


def test_controls_and_size_are_bounded_without_printing_tracebacks():
    message = safe_error_message("HTTP 202\x1b[31m\n" + "x" * 20000)
    assert message.startswith("HTTP 202")
    assert len(message) <= 500
    assert "\x1b" not in message and "\n" not in message
    assert safe_error_message(None) == "A search candidate could not be retrieved."


def test_error_survives_research_and_metadata_does_not_mutate_input():
    returned = {
        "status": "error", "results": [],
        "errors": [{"code": "RATE_LIMITED", "message": "brave HTTP 429 api_key=fixture-key"}],
        "metadata": {"is_mock": False, "backend": "brave", "configured_backend": "auto",
                     "backend_attempts": [{"backend": "brave", "status": "error",
                     "code": "RATE_LIMITED", "message": "HTTP 429 Bearer fixture-token", "duration_s": 0.2}]},
    }
    before = copy.deepcopy(returned)
    model = Mock(name="test-model", is_mock=False)
    model.complete.return_value = '{"query":"RAG"}'
    retriever = Mock()
    retriever.run.return_value = returned
    result = ResearchAgent(model=model, retriever=retriever).run({"query": "RAG"})
    assert result["status"] == "error"
    assert result["errors"][0]["code"] == "RATE_LIMITED"
    assert "brave HTTP 429" in result["errors"][0]["message"]
    assert result["metadata"]["backend"] == "brave"
    assert "fixture-" not in json.dumps(result)
    assert returned == before
    assert model.complete.call_count == 2


def test_normalized_page_error_reaches_research_without_raw_transport_detail():
    provider = Mock(name="fixture", backend="fixture", is_mock=False)
    provider.search.return_value = [{"title": "RAG", "href": "https://example.org/rag", "body": "RAG"}]
    fetcher = Mock()
    fetcher.fetch.return_value = {"status": "error", "error": {
        "code": "HTTP_ERROR", "message": "Page returned HTTP 503 from https://example.org/private?token=fixture-key"}}
    retriever = RetrievalAgent(provider, fetcher=fetcher, page_retries=0)
    model = Mock(is_mock=False)
    model.complete.return_value = '{"query":"RAG"}'
    result = ResearchAgent(model=model, retriever=retriever).run({"query": "RAG"})
    assert result["status"] == "error"
    assert result["errors"][0] == {
        "code": "HTTP_ERROR", "message": "Could not read search candidate 1."}
    assert "fixture-key" not in json.dumps(result)


@pytest.mark.parametrize("change", [
    {"backend": "bad backend"}, {"duration_s": float("nan")},
    {"duration_s": True}, {"status": "made_up"}, {"message": "x" * 1001},
    {"code": "BAD CODE"}, {"extra": "field"}, {"status": []}, {"status": {}},
])
def test_reject_invalid_worker_diagnostics(change):
    row = {"backend": "yahoo", "status": "success", "duration_s": 0.1,
           "code": "", "message": ""}
    row.update(change)
    assert not valid_backend_diagnostics({"backend_attempts": [row]})


@pytest.mark.parametrize("failed", [False, True])
def test_direct_search_also_redacts_custom_provider_diagnostics(failed):
    diagnostics = {"backend": "yahoo", "configured_backend": "auto", "backend_attempts": [
        {"backend": "yahoo", "status": "error", "code": "HTTP_ERROR",
         "message": "HTTP 403 api_key=fixture-key", "duration_s": 0.1}]}
    provider = Mock(name="fixture", backend="auto", is_mock=False)
    provider.name = "fixture"
    if failed:
        provider.search.side_effect = ProviderError("HTTP_ERROR", "HTTP 403 Bearer fixture-token",
                                                   diagnostics=diagnostics)
    else:
        provider.search.return_value = SearchResults([], diagnostics)
    result = WebSearchAgent(provider).run({"query": "RAG"})
    assert "HTTP 403" in result["metadata"]["backend_attempts"][0]["message"]
    assert "fixture-" not in json.dumps(result)
    assert diagnostics["backend_attempts"][0]["message"].endswith("fixture-key")
