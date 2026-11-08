"""Reproduce a small offline history experiment without keys or network.

Run from the repository root after installing the package, or with:
    PYTHONPATH=src:agent2_day1_day2 python scripts/evaluate_searcher_memory.py

All source pages, model replies and elapsed times are fixtures. The two
attempts exercise real history persistence and retrieval ordering, not real
search quality or latency. The temporary history is removed before exit.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent2.history import HistoryStore
from agent2.research import ResearchAgent
from agent2.retrieval import RetrievalAgent


QUERY = 'agent memory papers'
FIXTURE_DATE = datetime(2026, 11, 8, tzinfo=timezone.utc)


class FixtureModel:
    name = 'offline-memory-experiment'
    # Production history ignores mock records. This isolated experiment uses
    # False solely to exercise that eligibility path; no real model is called.
    is_mock = False

    def __init__(self):
        self.calls = 0

    def complete(self, system_prompt, user_prompt):
        self.calls += 1
        if self.calls == 1:
            return json.dumps({'query': QUERY})
        return json.dumps({'evidence_summary': [
            {'statement': 'The fixture page discusses agent memory.', 'citations': ['S1']}]})


class FixtureSearch:
    name, backend, is_mock = 'offline-search-fixture', 'fixture', False

    def search(self, query, top_k, timeout):
        return [{'title': QUERY, 'url': f'https://{domain}/paper', 'snippet': QUERY}
                for domain in ('bad.example.org', 'good.example.org')]


class FixturePages:
    def __init__(self, clock):
        self.clock = clock
        self.visited = []

    def fetch(self, url):
        self.visited.append(url)
        if 'bad.example.org' in url:
            self.clock[0] += 2.0
            return {'status': 'error', 'error': {'code': 'TIMEOUT'}}
        self.clock[0] += 0.1
        return {'status': 'success', 'title': QUERY, 'final_url': url,
                'text': 'This fixture page discusses agent memory.', 'truncated': False}


def attempt(history):
    clock = [0.0]
    pages = FixturePages(clock)
    retriever = RetrievalAgent(FixtureSearch(), fetcher=pages, history=history,
                              page_retries=0, total_timeout=1.0)
    # Patch only the scheduling and research clocks; no real waiting occurs.
    with patch('agent2.retrieval.perf_counter', lambda: clock[0]), \
            patch('agent2.research.perf_counter', lambda: clock[0]):
        result = ResearchAgent(FixtureModel(), retriever, history=history).run(
            {'query': QUERY, 'top_k': 1})
    complete = result['status'] in {'success', 'partial_success'} and bool(result['evidence_summary'])
    return {'status': result['status'], 'completed': complete,
            'simulated_execution_time_seconds': result['execution_time'],
            'visited_urls': pages.visited,
            'source_urls': [source['final_url'] for source in result['sources']],
            'error_codes': [error['code'] for error in result['errors']]}


def main():
    with TemporaryDirectory(prefix='agent2-memory-fixture-') as root:
        history = HistoryStore(root, clock=lambda: FIXTURE_DATE)
        before = history.plan(QUERY)
        baseline = attempt(history)
        # A new store reads the JSON written by the first run.
        reloaded = HistoryStore(root, clock=lambda: FIXTURE_DATE)
        after_baseline = reloaded.plan(QUERY)
        learned = attempt(reloaded)
        after_learning = HistoryStore(root, clock=lambda: FIXTURE_DATE).plan(QUERY)
        metrics = HistoryStore(root, clock=lambda: FIXTURE_DATE).metrics()
        passed = (not baseline['completed'] and learned['completed']
                  and baseline['visited_urls'][0] == 'https://bad.example.org/paper'
                  and learned['visited_urls'][0] == 'https://good.example.org/paper'
                  and metrics['recorded_tasks'] == 2)
        report = {
            'schema_version': '1.0', 'is_fixture': True, 'network_calls': 0,
            'real_model_calls': 0, 'timing_type': 'simulated',
            'history_is_temporary': True, 'history_reloaded_from_disk': True,
            'notes': [
                'All search results, pages and model replies are deterministic offline fixtures.',
                'False is_mock markers exercise production history eligibility only; temporary records are deleted.',
                'A slow fixture deliberately overruns the soft scheduling deadline; it is not a measured runtime.',
                'The learned run preserves useful evidence before the bad site. This is not proof of faster or better live search.',
                'Metrics cover both retained attempts, with cited partial success counted as completion.'
            ],
            'plan_before': before, 'baseline': baseline,
            'plan_after_baseline_reload': after_baseline, 'learned': learned,
            'plan_after_learning_reload': after_learning,
            'retained_window_metrics_with_simulated_times': metrics,
            'demonstration_passed': passed,
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
