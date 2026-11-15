"""History persistence, conservative learning and failure isolation checks."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import errno
import json
import multiprocessing
import os
from pathlib import Path
import tempfile

import pytest

from agent2.history import HistoryError, HistoryStore
from agent2.research import ResearchAgent


NOW = datetime(2026, 11, 8, tzinfo=timezone.utc)


def response(query='agent memory papers', status='success', **updates):
    result = {'query': query, 'generated_query': query, 'status': status,
              'execution_time': 2.0, 'errors': [], 'metadata': {'is_mock': False},
              'sources': [{'source_id': 'S1', 'url': 'https://good.example.org/article?token=private',
                           'final_url': 'https://good.example.org/private-path?key=private',
                           'text': 'Private fetched body is not stored.'}],
              'evidence_summary': [{'statement': 'A supported finding.', 'citations': ['S1']}]}
    if status not in {'success', 'partial_success'}:
        result.update(sources=[], evidence_summary=[])
    result.update(updates)
    return result


def process_record(root, number):
    HistoryStore(root, max_entries=100).record(response(query=f'agent memory {number}'))


def process_record_batch(root, number, start):
    start.wait(timeout=20)
    for offset in range(3):
        process_record(root, number + offset)


def test_persists_sanitized_metadata_and_window_metrics(tmp_path):
    store = HistoryStore(tmp_path, max_entries=2, clock=lambda: NOW)
    store.record(response(), [{'url': 'https://bad.example.org/fail?secret=private',
                               'success': False, 'error_code': 'TIMEOUT'}])
    store.record(response(status='error', execution_time=4))
    current = store.snapshot()
    assert current['metrics'] == {'recorded_tasks': 2, 'completed_tasks': 1,
                                  'task_completion_rate': 0.5, 'mean_execution_time': 3.0,
                                  'mock_tasks': 0}
    assert current['records'][0]['outcomes'] == [
        {'domain': 'bad.example.org', 'origin': 'https://bad.example.org/',
         'success': False, 'error_code': 'TIMEOUT'},
        {'domain': 'good.example.org', 'origin': 'https://good.example.org/',
         'success': True, 'error_code': None}]
    text = store.path.read_text()
    assert 'private' not in text.lower()
    assert 'fetched body' not in text
    store.record(response(status='no_results', execution_time=6))
    assert len(store.snapshot()['records']) == 2
    assert store.metrics()['mean_execution_time'] == 5
    assert store.metrics()['task_completion_rate'] == 0
    assert HistoryStore(tmp_path).metrics() == store.metrics()


def test_query_credential_patterns_and_url_paths_are_redacted(tmp_path):
    store = HistoryStore(tmp_path)
    store.record(response(query='agent token=abc123 Bearer abc123 sk-1234567890 https://good.example.org/private?key=123'))
    value = store.snapshot()['records'][0]['query']
    assert 'abc123' not in value and '1234567890' not in value
    assert 'private' not in value and 'key=123' not in value
    assert 'https://good.example.org/' in value
    store.record(response(query='agent HTTPS://good.example.org/private?access_token=private-token'))
    value = store.snapshot()['records'][-1]['query']
    assert 'private' not in value and 'access_token' not in value
    assert 'https://good.example.org/' in value


def test_related_recent_history_produces_domain_hints(tmp_path):
    store = HistoryStore(tmp_path, clock=lambda: NOW)
    store.record(response(), [{'url': 'https://bad.example.org/article',
                               'success': False, 'error_code': 'TIMEOUT'}])
    plan = HistoryStore(tmp_path, clock=lambda: NOW).plan('agent memory papers')
    assert plan == {'preferred_domains': ['good.example.org'],
                    'deprioritized_domains': ['bad.example.org'], 'episodes_considered': 1}
    assert store.plan('volcano ash chemistry')['preferred_domains'] == []


def test_old_mock_and_future_history_cannot_steer_real_search(tmp_path):
    for date, is_mock in ((NOW - timedelta(days=31), False), (NOW, True),
                          (NOW + timedelta(days=2), False)):
        HistoryStore(tmp_path, clock=lambda: date).record(response(metadata={'is_mock': is_mock}))
    assert HistoryStore(tmp_path, clock=lambda: NOW).plan('agent memory papers') == {
        'preferred_domains': [], 'deprioritized_domains': [], 'episodes_considered': 0}


def test_failed_domain_can_recover_and_no_domain_is_blacklisted(tmp_path):
    store = HistoryStore(tmp_path, clock=lambda: NOW)
    bad = {'url': 'https://recovered.example.org/', 'success': False, 'error_code': 'TIMEOUT'}
    store.record(response(status='error'), [bad])
    assert store.plan('agent memory papers')['deprioritized_domains'] == ['recovered.example.org']
    good = {**bad, 'success': True, 'error_code': None}
    store.record(response(), [good])
    assert 'recovered.example.org' not in store.plan('agent memory papers')['deprioritized_domains']
    store.record(response(), [good])
    assert 'recovered.example.org' in store.plan('agent memory papers')['preferred_domains']


def test_mock_records_are_counted_but_not_used_for_learning(tmp_path):
    store = HistoryStore(tmp_path)
    store.record(response(metadata={'is_mock': True}))
    assert store.metrics()['mock_tasks'] == 1
    assert store.plan('agent memory papers')['episodes_considered'] == 0


def test_citationless_claim_is_not_a_completed_task(tmp_path):
    store = HistoryStore(tmp_path)
    store.record(response(evidence_summary=[{'statement': 'unsupported', 'citations': ['S99']}]))
    assert store.metrics()['completed_tasks'] == 0


def test_concurrent_instances_do_not_drop_records(tmp_path):
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda n: process_record(str(tmp_path), n), range(32)))
    assert HistoryStore(tmp_path).metrics()['recorded_tasks'] == 32
    assert len({row['query'] for row in HistoryStore(tmp_path).snapshot()['records']}) == 32
    assert not list(tmp_path.glob('*.tmp'))


def test_concurrent_processes_do_not_drop_records(tmp_path):
    context = multiprocessing.get_context('spawn')
    start = context.Barrier(3)
    processes = [context.Process(target=process_record_batch, args=(str(tmp_path), n, start))
                 for n in (0, 3, 6)]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=30)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
    snapshot = HistoryStore(tmp_path).snapshot()
    assert snapshot['metrics']['recorded_tasks'] == 9
    assert {row['query'] for row in snapshot['records']} == {
        f'agent memory {n}' for n in range(9)}
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.skipif(os.name != 'posix', reason='POSIX openat creation race')
def test_lock_creation_survives_concurrent_creator_without_unsafe_open(tmp_path, monkeypatch):
    """Inject the macOS openat(O_CREAT) first-creation race on any POSIX host."""
    original_open = os.open
    raced = False

    def racing_open(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal raced
        if path == '.agent2_history.lock' and flags & os.O_CREAT and not raced:
            raced = True
            # Another process wins creation immediately before this open.
            winner = original_open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR,
                                   mode, dir_fd=dir_fd)
            os.close(winner)
            if not flags & os.O_EXCL:
                # The affected macOS create-or-open path returns this error
                # instead of opening the file that the winner just created.
                raise FileNotFoundError(errno.ENOENT, 'Simulated macOS openat race')
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'open', racing_open)
    store = HistoryStore(tmp_path)
    store.record(response())
    assert raced
    assert store.metrics()['recorded_tasks'] == 1


@pytest.mark.skipif(os.name != 'posix', reason='POSIX anchored lock safety')
def test_racing_lock_symlink_is_rejected(tmp_path, monkeypatch):
    original_open = os.open
    target = tmp_path / 'external'
    target.write_text('DO NOT MODIFY')
    raced = False

    def racing_open(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal raced
        if path == '.agent2_history.lock' and flags & os.O_CREAT and not raced:
            raced = True
            os.symlink(str(target), path, dir_fd=dir_fd)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'open', racing_open)
    with pytest.raises(HistoryError):
        HistoryStore(tmp_path).record(response())
    assert raced
    assert target.read_text() == 'DO NOT MODIFY'
    assert not (tmp_path / 'agent2_history.json').exists()


@pytest.mark.parametrize('payload', ['not JSON', '{"schema_version":"9","records":[]}',
                                     '{"schema_version":"1.0","records":[{}]}'])
def test_corrupt_history_is_not_silently_overwritten(tmp_path, payload):
    store = HistoryStore(tmp_path)
    store.path.write_text(payload)
    with pytest.raises(HistoryError):
        store.plan('agent memory papers')
    with pytest.raises(HistoryError):
        store.record(response())
    assert store.path.read_text() == payload


def test_oversized_history_is_rejected(tmp_path):
    store = HistoryStore(tmp_path)
    store.path.write_text(' ' * 2_000_001)
    with pytest.raises(HistoryError):
        store.snapshot()


@pytest.mark.skipif(os.name != 'posix', reason='POSIX symlink/descriptor checks')
@pytest.mark.parametrize('target', ['root', 'history', 'lock'])
def test_symlinks_cannot_read_or_modify_another_workspace(tmp_path, target):
    outside = tmp_path / 'other_agent'
    outside.mkdir()
    secret = outside / 'secret.json'
    secret.write_text('DO NOT READ OR MODIFY')
    own = tmp_path / 'searcher'
    if target == 'root':
        own.symlink_to(outside, target_is_directory=True)
    else:
        own.mkdir()
        (own / ('agent2_history.json' if target == 'history' else '.agent2_history.lock')).symlink_to(secret)
    store = HistoryStore(own)
    with pytest.raises(HistoryError):
        store.snapshot()
    with pytest.raises(HistoryError):
        store.record(response())
    assert secret.read_text() == 'DO NOT READ OR MODIFY'
    assert not (outside / 'agent2_history.json').exists()


@pytest.mark.skipif(os.name != 'posix', reason='POSIX inode checks')
def test_hardlinked_history_and_fifo_are_rejected_without_opening_payload(tmp_path):
    external = tmp_path / 'external'
    external.write_text('external')
    own = tmp_path / 'searcher'
    own.mkdir()
    store = HistoryStore(own)
    os.link(external, store.path)
    with pytest.raises(HistoryError):
        store.snapshot()
    store.path.unlink()
    os.mkfifo(store.path)
    with pytest.raises(HistoryError):
        store.snapshot()
    assert external.read_text() == 'external'


class Model:
    name = 'scripted-offline-fixture'
    is_mock = True

    def __init__(self, bad_query=False):
        self.bad_query = bad_query
        self.calls = 0

    def complete(self, system, prompt):
        self.calls += 1
        if self.calls == 1:
            return 'invalid' if self.bad_query else '{"query":"agent memory papers"}'
        return '{"evidence_summary":[{"statement":"A fixture finding.","citations":["S1"]}]}'


class Retriever:
    def run(self, task, *, observations=None):
        if observations is not None:
            observations.append({'url': 'https://bad.example.org/page', 'success': False,
                                 'error_code': 'TIMEOUT'})
        return {'status': 'success', 'metadata': {'is_mock': False}, 'errors': [], 'results': [
            {'title': 'Fixture', 'url': 'https://good.example.org/page',
             'final_url': 'https://good.example.org/page', 'text': 'A fixture body.',
             'truncated': False, 'relevance_score': 1.0}]}


def test_research_records_success_failure_and_call_local_observations(tmp_path):
    store = HistoryStore(tmp_path)
    result = ResearchAgent(Model(), Retriever(), history=store).run({'query': 'agent memory papers'})
    assert result['status'] == 'success'
    assert store.snapshot()['records'][0]['outcomes'][0]['error_code'] == 'TIMEOUT'
    result = ResearchAgent(Model(bad_query=True), Retriever(), history=store).run({'query': 'agent memory papers'})
    assert result['status'] == 'error'
    invalid = ResearchAgent(Model(), Retriever(), history=store).run({})
    assert invalid['errors'][0]['code'] == 'INVALID_REQUEST'
    assert store.metrics()['recorded_tasks'] == 3
    assert store.metrics()['completed_tasks'] == 1


def test_broken_history_preserves_useful_evidence(tmp_path):
    store = HistoryStore(tmp_path)
    store.path.write_text('corrupt')
    result = ResearchAgent(Model(), Retriever(), history=store).run({'query': 'agent memory papers'})
    assert result['status'] == 'partial_success'
    assert result['sources'] and result['evidence_summary']
    assert result['errors'][-1] == {'code': 'HISTORY_WRITE_ERROR', 'message': 'Research history could not be saved.'}
    assert store.path.read_text() == 'corrupt'


def test_persisted_failures_improve_next_budget_limited_research(tmp_path, monkeypatch):
    """First attempt spends its budget on a bad site; next tries the tied good site.

    Every network and model operation here is a deterministic offline fixture.
    False mock markers deliberately exercise the production history eligibility
    check; these fixtures are not proof of a real provider or LLM run.
    """
    from agent2.retrieval import RetrievalAgent
    import agent2.retrieval as retrieval_module

    clock = [0.0]
    monkeypatch.setattr(retrieval_module, 'perf_counter', lambda: clock[0])

    class Provider:
        name, backend, is_mock = 'offline-fixture', 'fixture', False

        def search(self, query, top_k, timeout):
            return [{'title': 'Agent memory papers', 'url': f'https://{domain}/paper',
                     'snippet': 'agent memory papers'}
                    for domain in ('bad.example.org', 'good.example.org')]

    class Pages:
        def __init__(self):
            self.visited = []

        def fetch(self, url):
            self.visited.append(url)
            if 'bad.' in url:
                clock[0] += 2
                return {'status': 'error', 'error': {'code': 'TIMEOUT'}}
            clock[0] += 0.1
            return {'status': 'success', 'title': 'Agent memory papers', 'final_url': url,
                    'text': 'Agent memory papers.', 'truncated': False}

    class EligibleFixtureModel(Model):
        is_mock = False

    store = HistoryStore(tmp_path, clock=lambda: NOW)
    first_pages = Pages()
    first = ResearchAgent(EligibleFixtureModel(), RetrievalAgent(Provider(), fetcher=first_pages,
        history=store, page_retries=0, total_timeout=1), history=store).run({'query': 'agent memory papers', 'top_k': 1})
    assert first['status'] == 'error'
    assert first_pages.visited == ['https://bad.example.org/paper']
    assert store.plan('agent memory papers')['deprioritized_domains'] == ['bad.example.org']

    clock[0] = 0
    reloaded = HistoryStore(tmp_path, clock=lambda: NOW)
    second_pages = Pages()
    second = ResearchAgent(EligibleFixtureModel(), RetrievalAgent(Provider(), fetcher=second_pages,
        history=reloaded, page_retries=0, total_timeout=1), history=reloaded).run({'query': 'agent memory papers', 'top_k': 1})
    assert second_pages.visited[0] == 'https://good.example.org/paper'
    assert second['status'] == 'partial_success'
    assert second['sources'][0]['final_url'] == 'https://good.example.org/paper'
    assert second['evidence_summary'][0]['citations'] == ['S1']
    assert reloaded.metrics()['task_completion_rate'] == 0.5
    assert reloaded.snapshot()['records'][1]['outcomes'][0]['domain'] == 'good.example.org'
