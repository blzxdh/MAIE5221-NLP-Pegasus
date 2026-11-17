"""Run local Agent2 research with independently selected model and search providers.

This opt-in entry point loads this checkout's .env. It does not configure the
team's Docker worker. MAS_LLM_PROVIDER selects DeepSeek or HKGAI for the model.
Auto retrieval uses DeepSeek Search for DeepSeek and DDGS for HKGAI. Explicit
DeepSeek Search always needs its own DEEPSEEK_API_KEY, including with HKGAI.
"""

import argparse
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

from agent2.deepseek_research import DeepSeekResearchAgent
from agent2.research import ResearchAgent
from agent2.research_model import CamelResearchModel


def _configuration_error(args, message, retrieval_provider):
    result = {
        "schema_version": "1.3" if retrieval_provider == "deepseek" else "1.2",
        "task_id": "agent2-deepseek-live-check",
        "query": args.query.strip() if len(args.query) <= 500 else "",
        "generated_query": "", "status": "error", "sources": [],
        "evidence_summary": [], "execution_time": 0.0,
        "errors": [{"code": "MODEL_CONFIG_ERROR", "message": message}],
        "metadata": {"model": "camel", "model_calls": 0, "is_mock": False,
                     "requested_top_k": args.top_k, "sources_used": 0,
                     "retrieval_status": "not_started", "content_is_untrusted": True},
    }
    if retrieval_provider == "deepseek":
        result["metadata"].update(retrieval_provider="deepseek", execution_mode="local")
    return result


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True)
    parser.add_argument("--top-k", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--retrieval-provider", choices=("auto", "ddgs", "deepseek"), default="auto",
                        help="Search service, separate from MAS_LLM_PROVIDER (default: auto).")
    parser.add_argument("--json", action="store_true", help="Print the complete research response (DDGS v1.2 / DeepSeek v1.3).")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", encoding="utf-8-sig", override=True)
    model_provider = os.getenv("MAS_LLM_PROVIDER", "deepseek").strip().lower()
    retrieval_provider = args.retrieval_provider
    if retrieval_provider == "auto":
        retrieval_provider = "ddgs" if model_provider == "hkgai" else "deepseek"
    if model_provider not in {"deepseek", "hkgai"}:
        result = _configuration_error(args, "Configure MAS_LLM_PROVIDER as deepseek or hkgai.", retrieval_provider)
    elif retrieval_provider == "deepseek" and not os.getenv("DEEPSEEK_API_KEY", "").strip():
        result = _configuration_error(
            args, "DeepSeek Search requires DEEPSEEK_API_KEY; HKGAI_API_KEY is only used for the HKGAI model. Use --retrieval-provider ddgs without a DeepSeek search key.",
            retrieval_provider)
    else:
        # A larger per-model-call allowance helps on the user's live connection.
        agent_type = DeepSeekResearchAgent if retrieval_provider == "deepseek" else ResearchAgent
        agent = agent_type(model=CamelResearchModel(timeout=60))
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
