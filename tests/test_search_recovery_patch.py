"""Regressions from the live search and Workforce handoff failures."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from camel.societies.workforce import Workforce
from camel.societies.workforce.single_agent_worker import SingleAgentWorker
from camel.societies.workforce.utils import RecoveryStrategy
from camel.tasks import Task
from camel.tasks.task import TaskState, is_task_result_insufficient

from agent2.research import MAX_MODEL_CALLS, ResearchAgent
from agent2.research_model import ModelError
from mas.agents.searcher import failure_result
from mas.orchestration.planner import build_workforce
from mas.orchestration.worker import TaskAwareWorker, dependency_notes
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


@pytest.mark.parametrize("scoped_review", [False, True])
def test_quality_review_formats_valid_evidence_without_changing_task_or_score(tmp_path, monkeypatch, scoped_review):
    agent, _, _ = make_searcher(tmp_path)
    result = agent.run({'task_id': 'evidence', 'query': 'RAG'})
    parent = Task(id='research', content='[群聊上下文]\nPrevious, unrelated task.\n\n[当前请求]\nExplain RAG.')
    task = Task(id='evidence', content='Find cited evidence.\nMandatory invented metric list.',
                result=json.dumps(result), parent=parent)
    original = task.result
    seen = []
    marker = object()

    def analyze(self, actual, **kwargs):
        seen.append(actual)
        assert 'https://example.org/' in actual.result
        assert 'Fixture evidence says retrieval supplies context.' in actual.result
        assert 'Original request:\nExplain RAG.' in actual.content
        assert 'Previous, unrelated task.' not in actual.content
        assert ('Mandatory invented metric list.' not in actual.content) is scoped_review
        assert '"text"' not in actual.result
        return marker

    monkeypatch.setattr(Workforce, '_analyze_task', analyze)
    if scoped_review:
        agent.runtime.config.workflow_stage = 'research'
    workforce = build_workforce({'searcher': agent}, model=agent._model_choice)
    task.assigned_worker_id = workforce._children[0].node_id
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


def test_unverified_date_retries_without_turning_rejected_lead_into_requirement(tmp_path, monkeypatch):
    agent, _, _ = make_searcher(tmp_path)
    result = failure_result({'task_id': 'dated', 'query': 'Find one recent event.'},
                            'UNVERIFIED_EVENT_DATE', 'Only a future course was found.')
    task = Task(id='dated', content='Find one recent event.', result=json.dumps(result))
    analyze = Mock()
    monkeypatch.setattr(Workforce, '_analyze_task', analyze)
    workforce = build_workforce({'searcher': agent}, model=agent._model_choice)
    decision = workforce._analyze_task(task, for_failure=True, error_message='Unverified date')
    assert decision.recovery_strategy == RecoveryStrategy.RETRY
    assert decision.modified_task_content is None
    analyze.assert_not_called()


def test_validated_web_quotes_do_not_trigger_workforce_failure_words(tmp_path, monkeypatch):
    agent, _, _ = make_searcher(tmp_path)
    result = agent.run({'task_id': 'quotation', 'query': 'RAG'})
    result['sources'][0]['text'] += ' Without retrieval, some tasks were impossible to resolve.'

    async def process(self, task, dependencies, callback):
        task.result = json.dumps(result)
        assert is_task_result_insufficient(task)
        return TaskState.FAILED

    monkeypatch.setattr(SingleAgentWorker, '_process_task', process)
    worker = TaskAwareWorker('researcher', agent)
    task = Task(id='quotation', content='Find cited facts.')
    assert asyncio.run(worker._process_task(task, [])) == TaskState.DONE
    assert not is_task_result_insufficient(task)
    assert task.additional_info['research_result'] == result
    task.state = TaskState.DONE
    assert 'Fixture evidence' in dependency_notes([task])[0]


@pytest.mark.parametrize('failures,needs_primary', [(0, False), (1, True)])
def test_staged_research_retry_requests_primary_evidence(tmp_path, monkeypatch, failures, needs_primary):
    from mas.core.task_context import worker_task

    agent, _, _ = make_searcher(tmp_path)
    agent.runtime.config.workflow_stage = 'research'

    async def process(self, task, dependencies, callback):
        assert worker_task.get().fact_check is needs_primary
        return TaskState.FAILED

    monkeypatch.setattr(SingleAgentWorker, '_process_task', process)
    worker = TaskAwareWorker('researcher', agent)
    task = Task(id='topic', content='[research] Find cited facts.', failure_count=failures)
    assert asyncio.run(worker._process_task(task, [])) == TaskState.FAILED


def test_fact_check_replaces_index_pages_with_verifiable_primary_evidence():
    quote = 'Across 40 student essays, four were falsely flagged by the tested tool.'
    index = fetched()
    index['results'][0].update(title='Author profile', url='https://example.org/authors/writer',
                              final_url='https://example.org/authors/writer', text=quote)
    original = fetched()
    original['results'][0].update(title='Original detector study', text=quote)
    profile_claim = {'statement': 'Four sample essays were falsely flagged.', 'source_id': 'S1',
                     'quote': quote, 'kind': 'study'}
    model = Model([{'query': 'detector studies'}, {'findings': [profile_claim]},
                   {'query': 'original detector study DOI'},
                   {'findings': [profile_claim, dict(profile_claim, statement='The false-positive rate was 61%.')]}])
    retriever = Mock()
    retriever.run.side_effect = [index, original]
    result = ResearchAgent(model, retriever).run({'query': 'Fact-check the AI detector claim.'}, fact_check=True)

    assert result['status'] == 'success'
    assert result['metadata']['model_calls'] == 4 and retriever.run.call_count == 2
    assert 'Author profile' in str(model.calls[2][1]['source_leads'])
    [finding] = result['evidence_summary']
    assert quote in finding['statement'] and '61%' not in finding['statement']
    [citation] = finding['citations']
    assert next(s for s in result['sources'] if s['source_id'] == citation)['final_url'] == 'https://example.org/rag'


def test_reviewing_worker_publishes_which_research_it_checked(tmp_path):
    agent, _, _ = make_searcher(tmp_path)
    original = agent.run({'task_id': 'reporter', 'query': 'RAG'})
    quote = original['sources'][0]['text']
    model = Model([{'query': 'original study'}, {'query': 'original study'}, {'findings': [{
        'statement': 'The source describes a limitation in its own experiment.',
        'source_id': 'S1', 'quote': quote, 'kind': 'study'}]}])
    retriever = Mock()
    retriever.run.return_value = no_evidence()
    # A failed fresh lookup may still use the original page snapshot.
    agent._research_agent = ResearchAgent(model, retriever)
    worker = TaskAwareWorker('Fact-Checker', agent, use_agent_pool=False)
    parent = Task(id='fact-check', content='Fact-check the claim in the previous report.')
    report = Task(id='reporter', content='Find evidence.', result=json.dumps(original), state=TaskState.DONE)
    review = Task(id='checker', content='Verify the cited source.', parent=parent)
    review.state = asyncio.run(worker._process_task(review, [report]))
    assert review.state == TaskState.DONE
    assert review.additional_info['reviewed_research'] == ['reporter']
    assert review.additional_info['reviewed_claims'] == {'reporter': []}
    pending, note = dependency_notes([report, review])
    assert 'not independently confirmed' in pending
    assert '[checker:S1]' in note and quote in note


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
