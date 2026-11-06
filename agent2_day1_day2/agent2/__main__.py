"""Run with: python -m agent2 --query 'agent memory' --top-k 3."""

import argparse
import json
from pathlib import Path

from .providers import DDGSProvider, MockProvider
from .search import WebSearchAgent


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent2 Day 1–2 web search")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--query", help="Search keywords")
    source.add_argument("--task", type=Path, help="UTF-8 request JSON file")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--task-id", default="")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--demo", action="store_true", help="Use fixed offline examples; never real search")
    args = parser.parse_args()
    provider = MockProvider() if args.demo else DDGSProvider()
    agent = WebSearchAgent(provider, args.timeout, args.max_retries)
    if args.task is not None:
        try:
            task = json.loads(args.task.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = agent.run({})
            result["errors"] = [{"code": "INVALID_TASK_FILE", "message": "Cannot read task as UTF-8 JSON."}]
        else:
            result = agent.run(task)
    else:
        result = agent.run({"task_id": args.task_id, "query": args.query, "top_k": args.top_k})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"success", "partial_success"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
