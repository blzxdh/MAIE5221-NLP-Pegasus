"""执行后端必须贯通 CLI；构建失败和任务异常都应释放容器。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import mas.main as cli
from mas import agents, core, llm
from mas.orchestration import planner


@pytest.fixture
def system_parts(monkeypatch):
    events, runtimes = [], []

    class Runtime:
        def __init__(self, agent_id, *, approval_fn, backend):
            self.agent_id, self.backend = agent_id, backend
            self.config = SimpleNamespace(needs_sandbox=True)
            self.close = Mock(side_effect=lambda: events.append(("close", agent_id)))
            runtimes.append(self)

        @property
        def executor(self):
            events.append(("start", self.agent_id))
            return object()

    monkeypatch.setattr(core, "AgentRuntime", Runtime)
    monkeypatch.setattr(agents, "BUILDERS", {
        aid: (lambda runtime, model: SimpleNamespace(runtime=runtime))
        for aid in ("searcher", "coder", "filer")
    })
    model = Mock(side_effect=lambda: events.append(("model", None)) or object())
    monkeypatch.setattr(llm, "create_model", model)
    schedule = Mock(return_value=object())
    monkeypatch.setattr(planner, "build_workforce", schedule)
    return events, runtimes, model, schedule


@pytest.mark.parametrize("backend", ["docker", "local"])
def test_cli_propagates_backend_and_prepares_environments_first(system_parts, backend):
    events, runtimes, _, _ = system_parts
    with cli._managed_system(backend=backend):
        assert [runtime.backend for runtime in runtimes] == [backend] * 3
        assert events[:4] == [("start", "searcher"), ("start", "coder"),
                              ("start", "filer"), ("model", None)]
        assert all(not runtime.close.called for runtime in runtimes)
    assert all(runtime.close.call_count == 1 for runtime in runtimes)


def test_model_build_failure_releases_every_started_environment(system_parts):
    _, runtimes, model, _ = system_parts
    model.side_effect = ValueError("missing key")
    with pytest.raises(ValueError, match="missing key"):
        cli._build_system()
    assert len(runtimes) == 3
    assert all(runtime.close.call_count == 1 for runtime in runtimes)


def test_worker_build_failure_also_cleans_unbuilt_workers(system_parts, monkeypatch):
    _, runtimes, _, _ = system_parts
    monkeypatch.setattr(agents, "BUILDERS", {
        "coder": Mock(side_effect=RuntimeError("worker failure")),
        "filer": Mock(),
    })
    with pytest.raises(RuntimeError, match="worker failure"):
        cli._build_system()
    assert len(runtimes) == 2
    assert all(runtime.close.call_count == 1 for runtime in runtimes)


def test_preflight_failure_never_creates_model_or_silently_retries_local(system_parts, monkeypatch):
    _, runtimes, model, schedule = system_parts
    constructor = core.AgentRuntime

    def failing_runtime(agent_id, **kwargs):
        if agent_id == "coder":
            raise RuntimeError("Docker unavailable")
        return constructor(agent_id, **kwargs)

    monkeypatch.setattr(core, "AgentRuntime", failing_runtime)
    with pytest.raises(RuntimeError, match="Docker unavailable"):
        cli._build_system()
    assert len(runtimes) == 1 and runtimes[0].backend == "docker"
    runtimes[0].close.assert_called_once()
    model.assert_not_called()
    schedule.assert_not_called()


def test_task_interrupt_and_cleanup_failure_still_attempt_every_cleanup(system_parts):
    _, runtimes, _, _ = system_parts
    with pytest.raises(RuntimeError, match="cleanup failure"):
        with cli._managed_system():
            runtimes[-1].close.side_effect = RuntimeError("cleanup failure")
            raise KeyboardInterrupt
    assert all(runtime.close.call_count == 1 for runtime in runtimes)


@pytest.mark.parametrize("command", [["run", "task"], ["eval", "tasks.jsonl"], ["coder", "task"]])
@pytest.mark.parametrize("backend", [None, "local"])
def test_execution_commands_expose_backend_choice(monkeypatch, command, backend):
    callback = Mock()
    for name in ("cmd_run", "cmd_eval", "cmd_coder"):
        monkeypatch.setattr(cli, name, callback)
    monkeypatch.setattr(cli, "load_dotenv", Mock())
    monkeypatch.setattr("sys.argv", ["mas", *command, *(["--backend", backend] if backend else [])])
    cli.main()
    assert callback.call_args.args[0].backend == (backend or "docker")


def test_unknown_backend_is_rejected_before_running(monkeypatch):
    monkeypatch.setattr("sys.argv", ["mas", "run", "task", "--backend", "auto"])
    callback = Mock()
    monkeypatch.setattr(cli, "cmd_run", callback)
    monkeypatch.setattr(cli, "load_dotenv", Mock())
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    callback.assert_not_called()
