"""Regressions from the live search and Workforce handoff failures."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from camel.societies.workforce import Workforce
from camel.tasks import Task

from agent2.research import MAX_MODEL_CALLS, ResearchAgent
from agent2.research_model import ModelError
from mas.orchestration.planner import build_workforce
from scripts.verify_agent2_midterm import final_research_attempts
from test_searcher_midterm import make_searcher


class Model:
    name = 'controlled-recovery'
    is_mock = True

    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = []

    def complete(self, system, user):
        self.calls.append((system, json.loads(user)))
        value = next(self.outputs)
        if isinstance(value, Exception):
            raise value
        return json.dumps(value)


def fetched():
    return {'status': 'success', 'metadata': {'is_mock': False}, 'errors': [], 'results': [
        {'title': 'RAG source', 'url': 'https://example.org/rag', 'final_url': 'https://example.org/rag',
         'text': 'Retrieved evidence supplies context.', 'truncated': False, 'relevance_score': 1.0}]}


def no_evidence():
    return {'status': 'error', 'metadata': {'is_mock': False}, 'results': [],
            'errors': [{'code': 'RATE_LIMITED', 'message': 'Search provider returned HTTP 429.'}]}


def summary():
    return {'evidence_summary': [{'statement': 'Retrieved evidence supplies context.', 'citations': ['S1']}]}


def test_failed_search_reforms_query_once_keeps_full_constraints_and_counters():
    model = Model([{'query': 'retrieval explained with readable sources'}, {'query': 'RAG retrieval'},
                   ModelError('MODEL_TIMEOUT', 'timeout'), {}, summary()])
    reader = Mock()
    reader.run.side_effect = [no_evidence(), fetched()]
    result = ResearchAgent(model, reader).run({'query': 'Explain RAG', 'context': 'Only sources after 2020'})
    assert result['status'] == 'partial_success'
    assert result['metadata']['model_calls'] == len(model.calls) == MAX_MODEL_CALLS
    assert reader.run.call_count == 2
    assert [c.args[0]['query'] for c in reader.run.call_args_list] == [
        'retrieval explained with readable sources', 'RAG retrieval']
    assert model.calls[1][1]['context'] == 'Only sources after 2020'
    assert result['evidence_summary'][0]['citations'] == ['S1']
    assert result['errors'][0]['code'] == 'RATE_LIMITED'


def test_repeated_query_does_not_repeat_retrieval_or_fake_evidence():
    model = Model([{'query': 'RAG'}, {'query': 'rag'}])
    reader = Mock(return_value=None)
    reader.run.return_value = no_evidence()
    result = ResearchAgent(model, reader).run({'query': 'Explain RAG'})
    assert result['status'] == 'error' and not result['sources']
    assert result['metadata']['model_calls'] == 2
    reader.run.assert_called_once()


def test_query_budget_spent_on_format_repair_prevents_another_retrieval():
    model = Model([{}, {'query': 'RAG'}])
    reader = Mock()
    reader.run.return_value = no_evidence()
    result = ResearchAgent(model, reader).run({'query': 'Explain RAG'})
    assert result['status'] == 'error' and result['metadata']['model_calls'] == 2
    reader.run.assert_called_once()


@pytest.mark.parametrize('code', ['NETWORK_DISABLED', 'MOCK_EVIDENCE_REJECTED', 'INVALID_SOURCE'])
def test_query_recovery_does_not_retry_policy_or_invalid_evidence(code):
    model = Model([{'query': 'RAG'}])
    reader = Mock()
    blocked = no_evidence()
    blocked['errors'] = [{'code': code, 'message': 'blocked'}]
    reader.run.return_value = blocked
    result = ResearchAgent(model, reader).run({'query': 'Explain RAG'})
    assert result['status'] == 'error' and result['metadata']['model_calls'] == 1
    reader.run.assert_called_once()


def test_quality_review_formats_valid_evidence_without_changing_task_or_score(tmp_path, monkeypatch):
    agent, _, _ = make_searcher(tmp_path)
    result = agent.run({'task_id': 'evidence', 'query': 'RAG'})
    task = Task(id='evidence', content='Explain RAG', result=json.dumps(result))
    original = task.result
    seen = []
    marker = object()

    def analyze(self, actual, **kwargs):
        seen.append(actual)
        assert 'https://example.org/' in actual.result
        assert 'Fixture evidence says retrieval supplies context.' in actual.result
        assert '"text"' not in actual.result
        return marker

    monkeypatch.setattr(Workforce, '_analyze_task', analyze)
    workforce = build_workforce({'searcher': agent}, model=agent._model_choice)
    assert workforce._analyze_task(task, for_failure=False) is marker
    assert seen[0] is not task and seen[0].id == task.id
    assert task.result == original


def test_failure_review_preserves_original_error_payload(tmp_path, monkeypatch):
    agent, _, _ = make_searcher(tmp_path)
    task = Task(id='failed', content='research', result='actual failure')
    seen = []
    monkeypatch.setattr(Workforce, '_analyze_task', lambda self, t, **kw: seen.append(t) or kw)
    workforce = build_workforce({'searcher': agent}, model=agent._model_choice)
    assert workforce._analyze_task(task, for_failure=True, error_message='429')['error_message'] == '429'
    assert seen == [task]


def test_smoke_uses_final_attempt_per_task_and_exposes_missing_evidence():
    private = SimpleNamespace(channel='private:searcher', task_id='p', subtasks=[])
    group = SimpleNamespace(channel='group', task_id='g', subtasks=[{'id': 'child', 'worker': 'searcher', 'state': 'DONE'}])
    failure = {'task_id': 'child', 'status': 'error'}
    recovered = {'task_id': 'child', 'status': 'partial_success'}
    private_result = {'task_id': 'p', 'status': 'success'}
    assert final_research_attempts([private, group], [failure, recovered, private_result]) == [recovered, private_result]
    assert final_research_attempts([private], []) == [None]


def test_refinement_keeps_both_backend_attempts_and_respects_diagnostic_window():
    model = Model([{'query': 'long query'}, {'query': 'RAG'}, summary()])
    first, second = no_evidence(), fetched()
    row = {'backend': 'brave', 'status': 'error', 'code': 'RATE_LIMITED',
           'message': 'HTTP 429', 'duration_s': .1}
    first['metadata'].update(backend='brave', configured_backend='auto', backend_attempts=[row] * 12)
    final = {'backend': 'yahoo', 'status': 'success', 'code': '', 'message': '', 'duration_s': .2}
    second['metadata'].update(backend='yahoo', configured_backend='auto', backend_attempts=[final])
    reader = Mock()
    reader.run.side_effect = [first, second]
    result = ResearchAgent(model, reader).run({'query': 'Explain RAG'})
    from agent2.diagnostics import valid_backend_diagnostics
    assert valid_backend_diagnostics(result['metadata'])
    assert len(result['metadata']['backend_attempts']) == 12
    assert result['metadata']['backend_attempts'][0]['backend'] == 'brave'
    assert result['metadata']['backend_attempts'][-1]['backend'] == 'yahoo'
    assert result['errors'][0]['code'] == 'RATE_LIMITED'
