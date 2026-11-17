"""Measure the real team Searcher route; never label this as the full midterm."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import uuid

from dotenv import load_dotenv
from agent2.research import MAX_MODEL_CALLS


QUERY = 'Explain retrieval-augmented generation using two readable sources and cite them.'
FOLLOWUP = ('Continue the previous group research: explain one limitation of retrieval-augmented '
            'generation, find supporting evidence, and cite the source. Delegate retrieval to searcher.')


def _rate(done, total):
    return round(done / total, 4) if total else None


def chat_metrics(entries):
    """Count final replies, not human prompts or planning schema validations."""
    tasks = {}
    for row in entries:
        if (row.get('sender') not in {'human', 'system'} and row.get('task_id')
                and (row.get('channel') == 'group' or str(row.get('channel', '')).startswith('private:'))):
            tasks[(row.get('run_id'), row['channel'], row['task_id'])] = row
    rows = list(tasks.values())
    subtasks = [sub for row in rows for sub in row.get('subtasks', []) if isinstance(sub, dict)]
    durations = [row['duration_s'] for row in rows
                 if type(row.get('duration_s')) in (int, float)
                 and math.isfinite(row['duration_s']) and row['duration_s'] >= 0]
    completed = sum(row.get('success') is True for row in rows)
    sub_completed = sum(str(sub.get('state', '')).split('.')[-1] == 'DONE' for sub in subtasks)
    return {
        'task_total': len(rows), 'task_completed': completed,
        'task_failed': sum(row.get('success') is False for row in rows),
        'task_unverified': sum(row.get('success') is not True and row.get('success') is not False for row in rows),
        'task_completion_rate': _rate(completed, len(rows)),
        'subtask_total': len(subtasks), 'subtask_completed': sub_completed,
        'subtask_completion_rate': _rate(sub_completed, len(subtasks)),
        'duration_s_total': round(sum(durations), 3),
        'duration_s_mean': round(sum(durations) / len(durations), 3) if durations else None,
        'duration_observations': len(durations),
    }


def _backend(value):
    return value if isinstance(value, str) and value in {'auto', 'duckduckgo', 'brave', 'yahoo', 'startpage',
                             'mojeek', 'wikipedia', 'grokipedia', 'bing', 'deepseek'} else None


def _backend_attempts(rows):
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        duration = row.get('duration_s')
        code = row.get('code')
        result.append({'backend': _backend(row.get('backend')),
            'status': row.get('status') if row.get('status') in {'success', 'no_results', 'error'} else 'unknown',
            'code': code if isinstance(code, str) and re.fullmatch(r'[A-Z_]{1,80}', code) else None,
            'duration_s': duration if type(duration) in (int, float) and math.isfinite(duration) and duration >= 0 else None})
    return result


class ObservedResearch:
    """Delegate unchanged to the production engine and retain counts, not content."""
    def __init__(self, engine):
        self.engine = engine
        self.attempts = []

    def run(self, task):
        result = self.engine.run(task)
        meta = result.get('metadata', {})
        task_id = result.get('task_id', '')
        codes = [e.get('code', '') for e in result.get('errors', []) if isinstance(e, dict)]
        self.attempts.append({
            'task_id': task_id[:200] if isinstance(task_id, str) else '',
            'status': result.get('status') if result.get('status') in
                      {'success', 'partial_success', 'error', 'no_results'} else 'invalid',
            'is_mock': meta.get('is_mock') is not False,
            'backend': _backend(meta.get('backend')),
            'configured_backend': _backend(meta.get('configured_backend')),
            'backend_attempts': _backend_attempts(meta.get('backend_attempts')),
            'sources': len(result.get('sources', [])),
            'findings': len(result.get('evidence_summary', [])),
            'model_calls': meta.get('model_calls') if type(meta.get('model_calls')) is int
                           and 0 <= meta['model_calls'] <= MAX_MODEL_CALLS else None,
            'errors': [c for c in codes if isinstance(c, str) and re.fullmatch(r'[A-Z_]{1,80}', c)],
        })
        return result


def final_research_attempts(replies, attempts):
    """Match final evidence to the actual private or delegated task IDs."""
    latest = {a['task_id']: a for a in attempts if a.get('task_id')}
    required = set()
    for reply in replies:
        if reply.channel.startswith('private:'):
            required.add(reply.task_id)
        elif reply.channel == 'group':
            required.update(s['id'] for s in reply.subtasks
                            if s.get('worker') == 'searcher' and s.get('state') == 'DONE')
    return [latest.get(task_id) for task_id in sorted(required)]


def configuration(provider):
    required = ['DEEPSEEK_API_KEY'] if provider == 'deepseek' else [
        'HKGAI_API_KEY', 'HKGAI_MODEL', 'HKGAI_BASE_URL']
    return {'model_provider': provider,
            'missing_settings': [name for name in required if not os.environ.get(name, '').strip()]}


def run_live(args, report):
    from mas.agents.searcher import build_searcher
    from mas.core import AgentRuntime
    from mas.llm import create_model
    from mas.orchestration.chat import ChatRouter
    from mas.orchestration.planner import build_workforce

    run_id = 'agent2-midterm-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:6]
    base = args.data_root / run_id
    with ExitStack() as stack:
        runtime = stack.enter_context(AgentRuntime('searcher', data_root=base, backend=args.backend))
        # Fail before spending model tokens if the actual retrieval container cannot start.
        try:
            runtime.executor
        except Exception as exc:
            report.update(status='blocked', blockers=['RETRIEVAL_RUNTIME_UNAVAILABLE'],
                          exception_type=type(exc).__name__)
            return
        searcher = build_searcher(runtime)
        observed = ObservedResearch(searcher._research_agent)
        searcher._research_agent = observed  # Clones share this transparent observer.
        workforce = None
        if args.mode in {'both', 'group'}:
            planner_runtime = stack.enter_context(AgentRuntime('planner', data_root=base, backend=args.backend))
            workforce = build_workforce({'searcher': searcher},
                model=create_model(timeout=45, max_retries=0), planner_runtime=planner_runtime,
                task_timeout_seconds=180)
        router = ChatRouter({'searcher': searcher}, workforce, run_id=run_id, log_dir=base / 'chat')
        replies = []
        report['live_attempted'] = True
        if args.mode in {'both', 'private'}:
            replies.extend(router.handle('@searcher ' + args.query))
        if args.mode in {'both', 'group'}:
            replies.extend(router.handle('Delegate the following research to searcher: ' + args.query))
            replies.extend(router.handle(FOLLOWUP))
        attempts = observed.attempts
        final_attempts = final_research_attempts(replies, attempts)
        all_cited = bool(final_attempts) and all(a is not None
                       and a['status'] in {'success', 'partial_success'} and not a['is_mock']
                       and a['sources'] > 0 and a['findings'] > 0 for a in final_attempts)
        # A fluent Planner answer with no searcher assignment is not a passing smoke.
        grouped = [r for r in replies if r.channel == 'group']
        group_delegated = all(any(s.get('worker') == 'searcher' and s.get('state') == 'DONE'
                                  for s in r.subtasks) for r in grouped)
        report.update(status='passed' if all_cited and group_delegated
                      and all(r.success is True for r in replies) else 'failed',
                      metrics=chat_metrics(router.history), research_attempts=attempts,
                      completed_with_warnings=sum(a is not None and a['status'] == 'partial_success'
                                                  for a in final_attempts),
                      group_searcher_assignment_verified=group_delegated,
                      run_id=run_id, live_attempted=True)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--live', action='store_true', help='Call the configured model and real retrieval worker')
    mode.add_argument('--from-log', type=Path, help='Summarize an existing chat.jsonl; makes no network calls')
    parser.add_argument('--mode', choices=('both', 'private', 'group'), default='both')
    parser.add_argument('--backend', choices=('docker', 'local'), default='docker')
    parser.add_argument('--query', default=QUERY)
    parser.add_argument('--data-root', type=Path, default=Path('data/agent2_midterm'))
    parser.add_argument('--report', type=Path, default=Path('data/agent2_midterm/report.json'))
    args = parser.parse_args(argv)
    load_dotenv(Path(__file__).resolve().parents[1] / '.env', encoding='utf-8-sig')
    report = {'schema_version': 1, 'scope': 'agent2_team_route_smoke',
              'full_teacher_midterm_verified': False, 'live_attempted': False,
              'backend': args.backend, 'status': 'not_run', 'metrics': chat_metrics([])}
    try:
        if args.from_log:
            rows = [json.loads(line) for line in args.from_log.read_text(encoding='utf-8-sig').splitlines() if line.strip()]
            if not all(isinstance(row, dict) for row in rows):
                raise ValueError('Expected log objects')
            report.update(scope='recorded_chat_metrics', status='summarized', metrics=chat_metrics(rows))
        else:
            provider = os.getenv('MAS_LLM_PROVIDER', 'deepseek').lower()
            if provider not in {'deepseek', 'hkgai'}:
                report.update(status='blocked', blockers=['UNSUPPORTED_MODEL_PROVIDER'])
            else:
                report['configuration'] = configuration(provider)
                if report['configuration']['missing_settings']:
                    report.update(status='blocked', blockers=['MISSING_MODEL_CONFIGURATION'])
                elif args.live:
                    run_live(args, report)
                else:
                    report['blockers'] = ['LIVE_FLAG_REQUIRED']
    except Exception as exc:
        # Exception text may include a URL, credential, prompt, or private path.
        report.update(status='failed', exception_type=type(exc).__name__)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] in {'passed', 'summarized'} else 2 if report['status'] in {'blocked', 'not_run'} else 1


if __name__ == '__main__':
    sys.exit(main())
