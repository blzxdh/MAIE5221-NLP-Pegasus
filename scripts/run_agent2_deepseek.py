"""Run Agent2 locally with DeepSeek search content and cited model findings.

This opt-in entry point loads this checkout's .env. It does not configure the
team's Docker worker or change the default DDGS research path.
"""

import argparse
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

from agent2.deepseek_research import DeepSeekResearchAgent
from agent2.research_model import CamelResearchModel


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True)
    parser.add_argument("--top-k", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--json", action="store_true", help="Print the complete v1.3 local response.")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", encoding="utf-8-sig", override=True)
    if os.getenv("MAS_LLM_PROVIDER", "deepseek").lower() != "deepseek":
        result = {
            "schema_version": "1.3", "task_id": "agent2-deepseek-live-check",
            "query": args.query.strip() if len(args.query) <= 500 else "",
            "generated_query": "", "status": "error", "sources": [],
            "evidence_summary": [], "execution_time": 0.0,
            "errors": [{"code": "MODEL_CONFIG_ERROR",
                        "message": "Configure MAS_LLM_PROVIDER=deepseek for this entry point."}],
            "metadata": {"model": "camel", "model_calls": 0, "is_mock": False,
                         "requested_top_k": args.top_k, "sources_used": 0,
                         "retrieval_status": "not_started", "content_is_untrusted": True,
                         "retrieval_provider": "deepseek", "execution_mode": "local"},
        }
    else:
        # A larger per-model-call allowance helps on the user's live connection.
        agent = DeepSeekResearchAgent(model=CamelResearchModel(timeout=60))
        result = agent.run({"task_id": "agent2-deepseek-live-check",
                            "query": args.query, "top_k": args.top_k})
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("STATUS:", result["status"])
        print("SOURCES:", result["metadata"]["sources_used"])
        print("MODEL_CALLS:", result["metadata"]["model_calls"])
        print("IS_MOCK:", result["metadata"]["is_mock"])
        for source in result["sources"]:
            print("SOURCE:", source["source_id"], source["title"])
            print("URL:", source["url"])
        print("SUMMARY:", json.dumps(result["evidence_summary"], ensure_ascii=False))
        print("ERRORS:", json.dumps(result["errors"], ensure_ascii=False))
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
