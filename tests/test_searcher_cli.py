"""CLI wiring and missing-configuration failures require no external calls."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_cli():
    spec = importlib.util.spec_from_file_location('searcher_cli', ROOT / 'scripts/run_searcher.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('backend', ['docker', 'local'])
def test_typed_cli_delegates_and_cleans_runtime(monkeypatch, capsys, tmp_path, backend):
    import mas.agents.searcher as searcher
    import mas.core as core
    from mas.agents.searcher import failure_result
    task = {'type': 'find', 'task_id': 'cli-01', 'query': '中文问题', 'top_k': 2}
    path = tmp_path / 'task.json'
    path.write_text(json.dumps(task), encoding='utf-8')
    expected = failure_result(task, 'NO_READABLE_SOURCES', 'No usable evidence.')
    worker = Mock()
    worker.execute_task.return_value = expected
    runtime = Mock()
    manager = Mock()
    manager.__enter__ = Mock(return_value=runtime)
    manager.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(core, 'AgentRuntime', Mock(return_value=manager))
    monkeypatch.setattr(searcher, 'build_searcher', Mock(return_value=worker))
    arguments = ['--task', str(path), '--data-root', str(tmp_path / 'runtime')]
    if backend == 'local':
        arguments += ['--backend', 'local']
    assert load_cli().main(arguments) == 1
    core.AgentRuntime.assert_called_once_with('searcher', backend=backend,
                                              data_root=tmp_path / 'runtime')
    worker.execute_task.assert_called_once_with({k:v for k,v in task.items() if k != 'type'})
    manager.__exit__.assert_called_once()
    assert json.loads(capsys.readouterr().out) == expected


def test_worker_setup_failure_is_safe_and_still_closes_runtime(monkeypatch, capsys):
    import mas.agents.searcher as searcher
    import mas.core as core
    manager = Mock()
    manager.__enter__ = Mock(return_value=Mock())
    manager.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(core, 'AgentRuntime', Mock(return_value=manager))
    monkeypatch.setattr(searcher, 'build_searcher', Mock(side_effect=RuntimeError('private-api-token')))
    assert load_cli().main(['--query', 'memory']) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['errors'][0]['code'] == 'SEARCHER_SETUP_ERROR'
    assert 'private-api-token' not in json.dumps(result)
    manager.__exit__.assert_called_once()
    assert manager.__exit__.call_args.args[0] is RuntimeError


def test_invalid_task_file_does_not_construct_worker(monkeypatch, capsys, tmp_path):
    import mas.agents.searcher as searcher
    build = Mock()
    monkeypatch.setattr(searcher, 'build_searcher', build)
    assert load_cli().main(['--task', str(tmp_path / 'absent.json')]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['schema_version'] == '1.2'
    assert result['errors'][0]['code'] == 'INVALID_TASK_FILE'
    build.assert_not_called()


def test_research_cli_missing_key_is_explicit(monkeypatch):
    monkeypatch.setenv('MAS_LLM_PROVIDER', 'deepseek')
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    result = subprocess.run([sys.executable, '-m', 'agent2', '--query', 'agent memory',
                             '--research'], cwd=ROOT, capture_output=True, text=True, timeout=15)
    payload = json.loads(result.stdout)
    assert result.returncode == 1
    assert payload['schema_version'] == '1.2'
    assert payload['errors'][0]['code'] == 'MODEL_CONFIG_ERROR'
    assert payload['metadata']['retrieval_status'] == 'not_started'
    assert payload['sources'] == []


def test_research_cli_rejects_mock_and_single_page_modes():
    for args in (['--demo', '--query', 'x'], ['--url', 'https://example.org']):
        result = subprocess.run([sys.executable, '-m', 'agent2', '--research', *args],
                                cwd=ROOT, capture_output=True, text=True, timeout=15)
        assert result.returncode == 2
