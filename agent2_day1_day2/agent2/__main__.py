"""Run with: python -m agent2 --query 'agent memory' --top-k 3."""

import argparse
import json
from pathlib import Path
import sys

from .providers import DDGSProvider, MockProvider
from .search import WebSearchAgent


def main() -> int:
    # Keep JSON pipes UTF-8 on Windows as well as Linux.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Agent2 web search and page retrieval")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--query", help="Search keywords")
    source.add_argument("--task", type=Path, help="UTF-8 request JSON file")
    source.add_argument("--url", help="Read one public HTTP(S) page")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--task-id", default="")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--demo", action="store_true", help="Use fixed offline examples; never real search")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--read-pages", action="store_true", help="Fetch, deduplicate, and rank search results")
    mode.add_argument("--research", action="store_true", help="Generate a query and summarize fetched evidence with DeepSeek/HKGAI")
    parser.add_argument("--max-chars", type=int, default=4000, help="Maximum extracted characters per page")
    args = parser.parse_args()
    if args.demo and (args.read_pages or args.url or args.research):
        parser.error("--demo supports search only; demo URLs must not be fetched")
    if args.url and args.research:
        parser.error("--research requires --query or --task")
    if args.url:
        from .pages import fetch_page
        result = fetch_page(args.url, max_chars=args.max_chars, timeout=args.timeout)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['status'] == 'success' else 1
    provider = MockProvider() if args.demo else DDGSProvider()
    if args.research:
        from .research import ResearchAgent
        from .retrieval import RetrievalAgent
        agent = ResearchAgent(retriever=RetrievalAgent(provider, timeout=args.timeout,
                              max_retries=args.max_retries, max_chars=args.max_chars))
    elif args.read_pages:
        from .retrieval import RetrievalAgent
        agent = RetrievalAgent(provider, timeout=args.timeout,
                               max_retries=args.max_retries, max_chars=args.max_chars)
    else:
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
