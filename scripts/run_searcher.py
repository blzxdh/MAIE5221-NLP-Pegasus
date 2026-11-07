"""Run one delegated search task without starting the entire Workforce."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from dotenv import load_dotenv


def main(argv=None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Agent1 -> Agent2 research handoff")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--query', help='Research question or objective')
    source.add_argument('--task', type=Path, help='UTF-8 delegated task JSON')
    parser.add_argument('--top-k', type=int, default=3)
    parser.add_argument('--task-id', default='')
    args = parser.parse_args(argv)
    from mas.agents.searcher import build_searcher, failure_result
    from mas.core import AgentRuntime
    from mas.orchestration.search_handoff import dispatch_search_task
    if args.task is not None:
        try:
            task = json.loads(args.task.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            print(json.dumps(failure_result({}, 'INVALID_TASK_FILE',
                                           'Cannot read task as UTF-8 JSON.')))
            return 1
    else:
        task = {'type': 'research', 'task_id': args.task_id,
                'query': args.query, 'top_k': args.top_k}
    # This entry point runs the bounded Python search pipeline on the host.
    # It never starts a code-execution container or runs downloaded page code.
    try:
        with AgentRuntime('searcher') as runtime:
            result = dispatch_search_task(task, build_searcher(runtime))
    except Exception:
        result = failure_result(task, 'SEARCHER_SETUP_ERROR',
                                'Could not create the searcher; check DeepSeek/HKGAI configuration.')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] in {'success', 'partial_success'} else 1


if __name__ == '__main__':
    sys.exit(main())
