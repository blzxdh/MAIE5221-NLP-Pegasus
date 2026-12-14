"""CLI 入口。

负责人：B（chat / run / eval）、A（stats）    类别：[自研]
用法：
    mas stats                         查看各 agent 记忆统计
    mas chat                          交互模式（@agent 私聊，不带 @ 为群聊）
    mas run "高层任务"                 执行一个任务
    mas filer "文件任务"               独立运行 Agent 4（不经过 Planner）
    mas eval eval_tasks/sample_tasks.jsonl
"""
from __future__ import annotations

import argparse
import json
import uuid
from contextlib import ExitStack, contextmanager

from dotenv import load_dotenv


def _build_system(approval_fn=None, *, backend: str = "docker", settings=None, data_root=None,
                  model=None, callbacks=None, provider=None):
    from .agents import BUILDERS
    from .config import load_settings
    from .core import AgentRuntime
    from .llm import create_model
    from .orchestration.planner import build_workforce

    # 构建中途失败时也清理已经创建的容器；先确认执行环境，再调用模型。
    with ExitStack() as cleanup:
        runtimes = {}
        options = {}
        planners = []
        worker_kinds = dict.fromkeys(BUILDERS)
        if settings is not None:
            planners = [aid for aid, cfg in settings.agents.items() if cfg.kind == "planner"]
            worker_kinds = {aid: cfg.kind for aid, cfg in settings.agents.items() if cfg.kind != "planner"}
            if len(planners) != 1 or not worker_kinds:
                raise ValueError("团队需要一个协调者和至少一个执行角色")
            options["settings"] = settings
        if data_root is not None:
            options["data_root"] = data_root
            if not planners:
                planners = ["planner"]
                options["settings"] = settings or load_settings()
        for aid in [*worker_kinds, *planners]:
            runtime = AgentRuntime(aid, approval_fn=approval_fn, backend=backend, **options)
            cleanup.callback(runtime.close)
            runtimes[aid] = runtime
            if runtime.config.needs_sandbox:
                _ = runtime.executor
        model = model or (create_model(provider=provider) if provider else create_model())
        workers = {aid: BUILDERS[kind or aid](runtimes[aid], model=model) for aid, kind in worker_kinds.items()}
        wf_options = {"planner_runtime": runtimes[planners[0]]} if planners else {}
        if callbacks is not None:
            wf_options["callbacks"] = callbacks
        workforce = build_workforce(workers, model=model, **wf_options)
        # 成功后由 _managed_system 接管生命周期。
        cleanup.pop_all()
        return workers, workforce


@contextmanager
def _managed_system(approval_fn=None, *, backend: str = "docker", **options):
    workers, workforce = _build_system(approval_fn, backend=backend, **options)
    with ExitStack() as cleanup:
        for worker in workers.values():
            cleanup.callback(worker.runtime.close)
        yield workers, workforce


def cmd_stats(_args) -> None:
    from .eval.metrics import summarize, to_markdown

    s = summarize()
    print(to_markdown(s))


def cmd_run(args) -> None:
    from .orchestration.hitl import console_approval
    from .orchestration.planner import run_task

    with _managed_system(console_approval, backend=args.backend) as (_, wf):
        task = run_task(wf, args.task, task_id=f"t-{uuid.uuid4().hex[:8]}")
        print(f"\n[state] {task.state}\n[result]\n{task.result}")


def cmd_chat(args) -> None:
    from .config import load_settings
    from .orchestration.chat import ChatRouter, chat_loop
    from .orchestration.hitl import console_approval

    options = {"settings": load_settings(args.team)} if args.team else {}
    with _managed_system(console_approval, backend=args.backend, **options) as (workers, wf):
        chat_loop(ChatRouter(workers, wf))


def cmd_eval(args) -> None:
    from .eval.harness import check_expectation, load_tasks, run_eval
    from .orchestration.hitl import console_approval
    from .orchestration.planner import run_task

    with _managed_system(console_approval, backend=args.backend) as (_, wf):
        latest = None

        def run_fn(task_id: str, text: str):
            nonlocal latest
            latest = run_task(wf, text, task_id)
            return str(latest.state).endswith("DONE"), latest.result

        def verify(expect):
            return check_expectation(expect, latest, getattr(wf, 'artifact_workers', {}))

        print(json.dumps(run_eval(load_tasks(args.tasks), run_fn, verify=verify), ensure_ascii=False, indent=2))


def cmd_filer(args) -> None:
    """Agent 4 独立入口，不创建 Planner / 其他 worker。"""
    from .agents.filer import build_filer
    from .core import AgentRuntime
    from .orchestration.hitl import console_approval

    with AgentRuntime("filer", approval_fn=console_approval, backend=args.backend) as runtime:
        _ = runtime.executor
        agent = build_filer(runtime)
        response = agent.step(args.task)
        outcome = (response.info or {}).get("task_outcome") or {}
        payload = {
            "success": outcome.get("success"),
            "status": outcome.get("status"),
            "error": outcome.get("error"),
            "content": response.msgs[0].content if response.msgs else "",
            "tools": [
                {"tool": item["tool"], "ok": item["ok"]}
                for item in agent.tool_results(response)
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if outcome.get("success") is not True:
            raise SystemExit(1)


def cmd_coder(args) -> None:
    """Agent 3 独立入口，不创建 Planner / 其他 worker。"""
    from .agents.coder import build_coder
    from .agents.coder_models import CoderTask
    from .core import AgentRuntime
    from .orchestration.hitl import console_approval

    with AgentRuntime("coder", approval_fn=console_approval, backend=args.backend) as runtime:
        _ = runtime.executor
        agent = build_coder(runtime)
        task = CoderTask(args.task, required_tools=tuple(args.require), test_path=args.test_path)
        result = agent.execute_task(task, max_rounds=args.max_rounds)
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        if not result.success:
            raise SystemExit(1)


def main() -> None:
    from pathlib import Path
    from .web_ui import cmd_ui

    load_dotenv()
    p = argparse.ArgumentParser(prog="mas")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats").set_defaults(fn=cmd_stats)
    ch = sub.add_parser("chat", help="交互模式：@agent 私聊，不带 @ 为群聊")
    ch.add_argument("--team", type=Path, help="从 YAML 加载团队角色及工具配置")
    ch.set_defaults(fn=cmd_chat)
    ui = sub.add_parser("ui", help="打开本地网页任务台")
    ui.add_argument("--port", type=int, default=8765)
    team_source = ui.add_mutually_exclusive_group()
    team_source.add_argument("--demo", action="store_true", help="运行离线示例")
    team_source.add_argument("--team", type=Path, help="团队 YAML，默认使用课堂演示团队")
    team_source.add_argument("--scenario", type=Path, metavar="角色说明.md", help="从课程角色说明直接组队")
    ui.add_argument("--allow-search", action="store_true", help="启用场景内的网页检索，默认用 DeepSeek Search")
    ui.add_argument("--search-provider", choices=("ddgs", "deepseek"),
                    help="启用网页检索并选择检索服务，可与模型服务独立设置")
    ui.add_argument("--env-file", type=Path, help="从指定的本地文件读取模型配置")
    ui.add_argument("--provider", choices=("deepseek", "hkgai"), help="覆盖环境中的模型服务选择")
    ui.add_argument("--no-browser", action="store_true", help="启动任务台时不自动打开浏览器")
    ui.set_defaults(fn=cmd_ui)
    r = sub.add_parser("run")
    r.add_argument("task")
    r.set_defaults(fn=cmd_run)
    e = sub.add_parser("eval")
    e.add_argument("tasks")
    e.set_defaults(fn=cmd_eval)
    c = sub.add_parser("coder", help="独立运行 Agent 3（无需其他 agent）")
    c.add_argument("task")
    c.add_argument("--require", nargs="+", default=["run_tests"])
    c.add_argument("--test-path", default="tests")
    c.add_argument("--max-rounds", type=int, default=3)
    c.set_defaults(fn=cmd_coder)
    f = sub.add_parser("filer", help="独立运行 Agent 4（无需其他 agent）")
    f.add_argument("task")
    f.set_defaults(fn=cmd_filer)
    for command in (ch, r, e, c, f):
        command.add_argument("--backend", choices=("docker", "local"), default="docker",
                             help="默认 docker；local 仅供可信代码调试，没有文件系统或网络隔离")
    args = p.parse_args()
    if args.cmd == "ui" and (args.allow_search or args.search_provider) and not args.scenario:
        ui.error("--allow-search 和 --search-provider 需要同时指定 --scenario")
    args.fn(args)


if __name__ == "__main__":
    main()
