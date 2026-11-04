"""CLI 入口。

负责人：B（chat / run / eval）、A（stats）    类别：[自研]
用法：
    mas stats                         查看各 agent 记忆统计
    mas chat                          交互模式（@agent 私聊，不带 @ 为群聊）
    mas run "高层任务"                 执行一个任务
    mas eval eval_tasks/sample_tasks.jsonl
"""
from __future__ import annotations

import argparse
import json
import uuid

from dotenv import load_dotenv


def _build_system(approval_fn=None):
    from .agents import BUILDERS
    from .core import AgentRuntime
    from .llm import create_model
    from .orchestration.planner import build_workforce

    model = create_model()
    workers = {aid: build(AgentRuntime(aid, approval_fn=approval_fn), model=model)
               for aid, build in BUILDERS.items()}
    return workers, build_workforce(workers, model=model)


def cmd_stats(_args) -> None:
    from .eval.metrics import summarize, to_markdown

    s = summarize()
    print(to_markdown(s))


def cmd_run(args) -> None:
    from .orchestration.hitl import console_approval
    from .orchestration.planner import run_task

    _, wf = _build_system(console_approval)
    task = run_task(wf, args.task, task_id=f"t-{uuid.uuid4().hex[:8]}")
    print(f"\n[state] {task.state}\n[result]\n{task.result}")


def cmd_chat(_args) -> None:
    # TODO(B, 第 2 周)：用 orchestration.chat.ChatRouter 实现交互循环
    raise SystemExit("chat 模式尚未实现（B 负责）")


def cmd_eval(args) -> None:
    from .eval.harness import load_tasks, run_eval
    from .orchestration.hitl import console_approval
    from .orchestration.planner import run_task

    _, wf = _build_system(console_approval)

    def run_fn(task_id: str, text: str):
        t = run_task(wf, text, task_id)
        return str(t.state).endswith("DONE"), t.result

    print(json.dumps(run_eval(load_tasks(args.tasks), run_fn), ensure_ascii=False, indent=2))


def cmd_coder(args) -> None:
    """Agent 3 独立入口，不创建 Planner / 其他 worker。"""
    from .agents.coder import build_coder
    from .agents.coder_models import CoderTask
    from .core import AgentRuntime
    from .orchestration.hitl import console_approval

    with AgentRuntime("coder", approval_fn=console_approval) as runtime:
        agent = build_coder(runtime)
        task = CoderTask(args.task, required_tools=tuple(args.require), test_path=args.test_path)
        result = agent.execute_task(task, max_rounds=args.max_rounds)
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        if not result.success:
            raise SystemExit(1)


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser(prog="mas")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats").set_defaults(fn=cmd_stats)
    sub.add_parser("chat").set_defaults(fn=cmd_chat)
    r = sub.add_parser("run"); r.add_argument("task"); r.set_defaults(fn=cmd_run)
    e = sub.add_parser("eval"); e.add_argument("tasks"); e.set_defaults(fn=cmd_eval)
    c = sub.add_parser("coder", help="独立运行 Agent 3（无需其他 agent）")
    c.add_argument("task")
    c.add_argument("--require", nargs="+", default=["run_tests"])
    c.add_argument("--test-path", default="tests")
    c.add_argument("--max-rounds", type=int, default=3)
    c.set_defaults(fn=cmd_coder)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
