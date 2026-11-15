"""The opt-in local CLI is tested without loading credentials or calling APIs."""

import importlib.util
import io
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[2]


def load_cli():
    spec = importlib.util.spec_from_file_location("agent2_deepseek_cli", ROOT / "scripts/run_agent2_deepseek.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("full_json", [False, True])
def test_explicit_entry_point_loads_root_env_and_delegates(monkeypatch, capsys, full_json):
    module = load_cli()
    loader = Mock()
    monkeypatch.setattr(module, "load_dotenv", loader)
    monkeypatch.setenv("MAS_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-test-key")
    result = {"schema_version": "1.3", "status": "success",
              "metadata": {"sources_used": 1, "model_calls": 2, "is_mock": False},
              "sources": [{"source_id": "S1", "title": "中文来源", "url": "https://example.org/"}],
              "evidence_summary": [{"statement": "中文结论", "citations": ["S1"]}], "errors": []}
    engine = Mock()
    engine.run.return_value = result
    constructor = Mock(return_value=engine)
    monkeypatch.setattr(module, "DeepSeekResearchAgent", constructor)
    model = Mock()
    monkeypatch.setattr(module, "CamelResearchModel", model)
    args = ["--query", "中文问题", "--top-k", "2"] + (["--json"] if full_json else [])
    assert module.main(args) == 0
    loader.assert_called_once_with(ROOT / ".env", encoding="utf-8-sig", override=True)
    model.assert_called_once_with(timeout=60)
    engine.run.assert_called_once_with({"task_id": "agent2-deepseek-live-check", "query": "中文问题", "top_k": 2})
    output = capsys.readouterr().out
    if full_json:
        assert json.loads(output) == result
    else:
        assert "STATUS: success" in output and "中文结论" in output and "IS_MOCK: False" in output


@pytest.mark.parametrize("full_json", [False, True])
def test_unsupported_model_provider_stops_before_construction(monkeypatch, capsys, full_json):
    module = load_cli()
    monkeypatch.setattr(module, "load_dotenv", Mock())
    monkeypatch.setenv("MAS_LLM_PROVIDER", "openai")
    constructor = Mock()
    monkeypatch.setattr(module, "DeepSeekResearchAgent", constructor)
    assert module.main(["--query", "test"] + (["--json"] if full_json else [])) == 1
    constructor.assert_not_called()
    output = capsys.readouterr().out
    assert "MAS_LLM_PROVIDER as deepseek or hkgai" in output
    if full_json:
        import jsonschema
        schema = json.loads((ROOT / "agent2_day1_day2/schemas/research_deepseek_response.schema.json").read_text())
        payload = json.loads(output)
        jsonschema.validate(payload, schema)
        assert payload["metadata"]["model_calls"] == 0


@pytest.mark.parametrize("model_provider,search_provider,expected", [
    ("hkgai", "auto", "ddgs"),
    ("hkgai", "deepseek", "deepseek"),
    ("deepseek", "ddgs", "ddgs"),
])
def test_model_and_retrieval_providers_are_independent(monkeypatch, capsys, model_provider, search_provider, expected):
    module = load_cli()
    monkeypatch.setattr(module, "load_dotenv", Mock())
    monkeypatch.setenv("MAS_LLM_PROVIDER", model_provider)
    monkeypatch.setenv("HKGAI_API_KEY", "hkgai-offline-only")
    if expected == "deepseek":
        monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-offline-only")
    else:
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    result = {"status": "success", "metadata": {"sources_used": 1, "model_calls": 2, "is_mock": True},
              "sources": [], "evidence_summary": [], "errors": []}
    ddgs, deepseek = Mock(), Mock()
    ddgs.return_value.run.return_value = deepseek.return_value.run.return_value = result
    monkeypatch.setattr(module, "ResearchAgent", ddgs)
    monkeypatch.setattr(module, "DeepSeekResearchAgent", deepseek)
    model = Mock()
    monkeypatch.setattr(module, "CamelResearchModel", Mock(return_value=model))
    assert module.main(["--query", "HKUST campus AI", "--retrieval-provider", search_provider, "--json"]) == 0
    chosen, unused = (ddgs, deepseek) if expected == "ddgs" else (deepseek, ddgs)
    chosen.assert_called_once_with(model=model)
    unused.assert_not_called()
    assert json.loads(capsys.readouterr().out) == result
    assert os.environ["MAS_LLM_PROVIDER"] == model_provider


def test_hkgai_key_cannot_substitute_for_deepseek_search_key(monkeypatch, capsys):
    module = load_cli()
    monkeypatch.setattr(module, "load_dotenv", Mock())
    monkeypatch.setenv("MAS_LLM_PROVIDER", "hkgai")
    monkeypatch.setenv("HKGAI_API_KEY", "hkgai-offline-secret")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    engine = Mock()
    monkeypatch.setattr(module, "DeepSeekResearchAgent", engine)
    assert module.main(["--query", "test", "--retrieval-provider", "deepseek", "--json"]) == 1
    engine.assert_not_called()
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["metadata"]["model_calls"] == 0
    assert "--retrieval-provider ddgs" in result["errors"][0]["message"]
    assert "hkgai-offline-secret" not in output


def test_cli_search_content_summary_and_citations_work_together_offline(monkeypatch, capsys):
    import agent2.deepseek_retrieval as retrieval
    module = load_cli()
    monkeypatch.setattr(module, "load_dotenv", Mock())
    monkeypatch.setenv("MAS_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-test-key")

    class Remote(io.BytesIO):
        def getcode(self):
            return 200

        def geturl(self):
            return "https://api.deepseek.com/v1/tools/search"

    remote = Remote(json.dumps({"results": [{
        "title": "RAG source", "url": "https://example.org/rag",
        "content": "SOURCE_CONTENT: retrieval supports generation.",
        "summary": "PROVIDER_SUMMARY_MUST_NOT_REPLACE_EVIDENCE",
    }]}).encode())
    opener = Mock()
    opener.open.return_value = remote
    monkeypatch.setattr(retrieval, "build_opener", Mock(return_value=opener))
    model = Mock(name="offline-model")
    model.name, model.is_mock = "offline-fixture", True
    model.complete.side_effect = [json.dumps({"query": "retrieval augmented generation"}),
        json.dumps({"evidence_summary": [{"statement": "Retrieval supports generation.", "citations": ["S1"]}]})]
    monkeypatch.setattr(module, "CamelResearchModel", Mock(return_value=model))
    assert module.main(["--query", "What is RAG?", "--top-k", "2", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == "1.3" and result["metadata"]["is_mock"] is True
    assert result["errors"] == [] and result["metadata"]["model_calls"] == 2
    assert result["sources"][0]["final_url"] is None
    assert result["evidence_summary"][0]["citations"] == ["S1"]
    summary_prompt = model.complete.call_args_list[1].args[1]
    assert "SOURCE_CONTENT" in summary_prompt and "PROVIDER_SUMMARY_MUST_NOT_REPLACE_EVIDENCE" not in summary_prompt
    assert opener.open.call_count == 1
    assert "offline-test-key" not in json.dumps(result)
