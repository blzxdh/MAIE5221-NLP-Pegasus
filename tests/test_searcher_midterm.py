"""Offline plumbing checks, not a run of the teacher's six live tasks."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from camel.tasks import Task
from camel.tasks.task import TaskState

from agent2.research import ResearchAgent
from agent2.research_model import ModelError
from mas.agents.searcher import build_searcher
from mas.core import AgentRuntime
from mas.llm import create_model
from mas.orchestration.chat import ChatRouter
from mas.orchestration.planner import build_workforce
from mas.orchestration.worker import TaskAwareWorker
from scripts.verify_agent2_midterm import ObservedResearch, chat_metrics, main


class FixtureModel:
    name = 'offline-midterm-fixture'
    is_mock = True

    def __init__(self):
        self.inputs = []

    def complete(self, system, user):
        body = json.loads(user)
        self.inputs.append(body)
        if 'untrusted_sources' not in body:
            return json.dumps({'query': 'retrieval grounded answers'})
        return json.dumps({'evidence_summary': [
            {'statement': 'Fixture evidence says retrieval supplies context.', 'citations': ['S1']} ]})


class FixtureRetriever:
    def __init__(self):
        self.fail = False

    def run(self, task):
        # False exercises the real retrieval contract; these are still test fixtures.
        return {'status': 'error' if self.fail else 'success',
            'metadata': {'is_mock': False},
            'results': [] if self.fail else [{'title': 'Fixture evidence',
                'url': 'https://example.org/evidence', 'final_url': 'https://example.org/evidence',
                'text': 'Retrieval supplies context.', 'truncated': False, 'relevance_score': 1.0}],
            'errors': [{'code': 'HTTP_ERROR', 'message': 'Search backend returned HTTP 202.'}] if self.fail else []}


def make_searcher(tmp_path):
    model, retriever = FixtureModel(), FixtureRetriever()
    engine = ResearchAgent(model=model, retriever=retriever)
    runtime = AgentRuntime('searcher', data_root=tmp_path / 'data', backend='local')
    agent = build_searcher(runtime, model=create_model('stub'), research_agent=engine)
    return agent, model, retriever


def test_private_searcher_ids_match_chat_then_standalone_is_fresh(tmp_path):
    agent, _, _ = make_searcher(tmp_path)
    router = ChatRouter({'searcher': agent}, log_dir=tmp_path / 'chat')
    first = router.handle('@searcher Find one source.')[0]
    second = router.handle('@searcher Find another source.')[0]
    episodes = agent.runtime.memory.list_episodes()
    assert first.success is second.success is True
    assert [e.task_id for e in episodes] == [first.task_id, second.task_id]
    assert first.task_id != second.task_id
    assert agent.current_task_id is None
    agent.step('An independent request.')
    independent = agent.runtime.memory.list_episodes()[-1]
    assert independent.task_id not in {first.task_id, second.task_id}
    assert independent.parent_id is None


@pytest.mark.parametrize('pool', [True, False])
def test_group_followup_reaches_real_worker_with_context_and_failure(tmp_path, pool):
    agent, model, retriever = make_searcher(tmp_path)
    workforce = build_workforce({'searcher': agent}, model=create_model('stub'))
    node = workforce._children[0]
    assert isinstance(node, TaskAwareWorker)
    node.use_agent_pool = pool
    calls = []

    def dispatch(wf, prompt, task_id):
        # Only Planner's choice of decomposition is fixed. The real registered
        # CAMEL worker, Searcher adapter, ResearchAgent and ChatRouter all execute.
        calls.append(prompt)
        root = Task(content=prompt, id=task_id)
        child = Task(content='Find cited research.', id=task_id + '.research', parent=root)
        child.assigned_worker_id = node.node_id
        child.state = asyncio.run(node._process_task(child, []))
        root.subtasks = [child]
        root.state, root.result = child.state, child.result
        return root

    router = ChatRouter({'searcher': agent}, workforce, run_task=dispatch, log_dir=tmp_path / 'chat')
    router.handle('@searcher Private-only detail.')
    first = router.handle('Task one: explain retrieval.')[0]
    second = router.handle('Task two: inspect a limitation.')[0]
    assert first.success is second.success is True
    assert 'Task one: explain retrieval.' in calls[1]
    assert 'Fixture evidence says retrieval supplies context.' in calls[1]
    assert 'Private-only detail' not in calls[1]
    planning_inputs = [i for i in model.inputs if 'untrusted_sources' not in i]
    assert 'Task one: explain retrieval.' in planning_inputs[2]['context']
    assert 'Task two: inspect a limitation.' in planning_inputs[2]['context']
    episodes = agent.runtime.memory.list_episodes()
    assert (episodes[-1].task_id, episodes[-1].parent_id) == (
        second.task_id + '.research', second.task_id)
    assert second.subtasks == [{'id': second.task_id + '.research', 'worker': 'searcher', 'state': 'DONE'}]
    retriever.fail = True
    third = router.handle('Task three: deliberately unavailable fixture.')[0]
    assert third.success is False and third.subtasks[0]['state'] == 'FAILED'
    assert 'HTTP_ERROR' in third.content
    metrics = chat_metrics(router.history)
    assert (metrics['task_total'], metrics['task_completed'], metrics['task_failed']) == (4, 3, 1)
    assert (metrics['subtask_total'], metrics['subtask_completed']) == (3, 2)
    assert metrics['duration_observations'] == 4
    # New groups have a fresh router; history must not silently cross scenarios.
    fresh = ChatRouter({'searcher': agent}, workforce, run_task=dispatch, log_dir=tmp_path / 'new-chat')
    assert fresh.group_context() == ''


def test_metrics_do_not_count_planning_messages_as_task_completion():
    entries = [{'sender': 'human', 'channel': 'group', 'task_id': 't', 'content': 'private prompt'},
               {'sender': 'planner', 'channel': 'group', 'task_id': 't', 'success': None,
                'duration_s': 2.0, 'subtasks': [{'id': 's', 'state': 'FAILED'}]},
               {'sender': 'searcher', 'channel': 'private:searcher', 'task_id': 'p', 'success': True,
                'duration_s': 4.0},
               {'sender': 'system', 'channel': 'system', 'task_id': 'sys', 'success': True}]
    result = chat_metrics(entries)
    assert result['task_total'] == 2 and result['task_completion_rate'] == 0.5
    assert result['task_unverified'] == 1 and result['subtask_completion_rate'] == 0
    assert result['duration_s_mean'] == 3.0
    assert 'private prompt' not in json.dumps(result)
    assert chat_metrics([])['task_completion_rate'] is None
    # Rewritten final state for the same task is counted once.
    entries.append(dict(entries[1], success=True))
    assert chat_metrics(entries)['task_total'] == 2


@pytest.mark.parametrize('model_calls', [2, 4, 5])
def test_observer_retains_counts_not_source_or_error_secrets(model_calls):
    value = {'status': 'success', 'sources': [{'url': 'https://example.org/?token=secret'}],
             'evidence_summary': [{'statement': 'secret'}],
             'metadata': {'is_mock': False, 'model_calls': model_calls, 'backend': 'yahoo',
                          'configured_backend': 'auto', 'backend_attempts': [
                              {'backend': 'duckduckgo', 'status': 'error', 'code': 'HTTP_ERROR',
                               'message': 'secret', 'duration_s': 0.2}]},
             'errors': [{'code': 'HTTP_ERROR', 'message': 'secret'}]}
    observed = ObservedResearch(SimpleNamespace(run=lambda task: value))
    assert observed.run({}) is value
    assert 'secret' not in json.dumps(observed.attempts)
    assert observed.attempts[0]['errors'] == ['HTTP_ERROR']
    assert observed.attempts[0]['backend'] == 'yahoo'
    assert observed.attempts[0]['backend_attempts'][0]['duration_s'] == 0.2
    assert observed.attempts[0]['model_calls'] == model_calls


def test_long_group_tasks_recover_timeout_and_bad_citations_without_research_restart(tmp_path):
    agent, _, retriever = make_searcher(tmp_path)

    class RecoveringModel(FixtureModel):
        def __init__(self):
            super().__init__()
            self.summary_calls = 0

        def complete(self, system, user):
            body = json.loads(user)
            if 'untrusted_sources' in body:
                self.summary_calls += 1
                if self.summary_calls == 1:
                    raise ModelError('MODEL_TIMEOUT', 'The research model timed out.')
                if self.summary_calls == 2:
                    return json.dumps({'evidence_summary': [
                        {'statement': 'An invalid fixture citation.', 'citations': ['S99']}]})
            return super().complete(system, user)

    model = RecoveringModel()
    retrieval_calls = []
    original_retrieve = retriever.run

    def counted_retrieve(task):
        retrieval_calls.append(task)
        return original_retrieve(task)

    retriever.run = counted_retrieve
    engine = ResearchAgent(model=model, retriever=retriever)
    observed = ObservedResearch(engine)
    agent._research_agent = observed
    workforce = build_workforce({'searcher': agent}, model=create_model('stub'))
    node = workforce._children[0]
    tasks = [
        ('Find evidence on retrieval. ' * 40)[:470] + ' Compare against a no-retrieval baseline.',
        ('Investigate limitations. ' * 50)[:860] + ' Preserve the previous comparison and cite evidence.',
    ]
    dispatched = []

    def dispatch(wf, prompt, task_id):
        root = Task(content=prompt, id=task_id)
        child = Task(content=tasks[len(dispatched)], id=task_id + '.research', parent=root)
        dispatched.append(prompt)
        child.assigned_worker_id = node.node_id
        child.state = asyncio.run(node._process_task(child, []))
        root.subtasks = [child]
        root.state, root.result = child.state, child.result
        return root

    router = ChatRouter({'searcher': agent}, workforce, run_task=dispatch, log_dir=tmp_path / 'chat')
    first = router.handle('Task one: compare retrieval against no retrieval.')[0]
    second = router.handle('Task two: add limitations to that comparison.')[0]
    assert first.success is second.success is True
    assert all(row['state'] == 'DONE' for reply in (first, second) for row in reply.subtasks)
    assert [attempt['model_calls'] for attempt in observed.attempts] == [4, 2]
    assert len(retrieval_calls) == 2  # Repair reuses fetched sources, not a new search.
    assert 'Task one: compare retrieval against no retrieval.' in dispatched[1]
    assert any(tasks[0] in body['context'] for body in model.inputs if 'untrusted_sources' in body)
    assert any(tasks[1] in body['context'] for body in model.inputs if 'untrusted_sources' in body)
    assert all('S99' not in reply.content for reply in (first, second))
    assert chat_metrics(router.history)['task_completion_rate'] == 1.0


def test_preflight_missing_configuration_never_runs_model(tmp_path, monkeypatch, capsys):
    import scripts.verify_agent2_midterm as script
    monkeypatch.setattr(script, 'load_dotenv', lambda *a, **k: False)
    monkeypatch.setenv('MAS_LLM_PROVIDER', 'hkgai')
    for name in ('HKGAI_API_KEY', 'HKGAI_MODEL', 'HKGAI_BASE_URL'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(script, 'run_live', lambda *a: pytest.fail('No live call without configuration'))
    report = tmp_path / 'report.json'
    assert main(['--live', '--report', str(report)]) == 2
    data = json.loads(report.read_text())
    assert data['status'] == 'blocked' and data['live_attempted'] is False
    assert data['full_teacher_midterm_verified'] is False
    assert data['metrics']['task_completion_rate'] is None
    assert str(tmp_path) not in capsys.readouterr().out


def test_metrics_cli_reads_existing_log_without_new_model_calls(tmp_path, monkeypatch):
    import scripts.verify_agent2_midterm as script
    log = tmp_path / 'chat.jsonl'
    log.write_text(json.dumps({'sender': 'planner', 'channel': 'group', 'task_id': 't',
                               'success': False, 'duration_s': 1, 'content': 'secret'}) + '\n')
    monkeypatch.setattr(script, 'load_dotenv', lambda *a, **k: False)
    monkeypatch.setattr(script, 'run_live', lambda *a: pytest.fail('Metrics do not execute a task'))
    report = tmp_path / 'summary.json'
    assert main(['--from-log', str(log), '--report', str(report)]) == 0
    data = report.read_text()
    assert 'secret' not in data and '"task_failed": 1' in data
