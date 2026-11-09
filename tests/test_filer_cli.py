from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import mas.core
from mas.main import main


class FakeRuntime:
    def __init__(self, agent_id, *, approval_fn=None, backend="docker", **kwargs):
        self.agent_id = agent_id
        self.approval_fn = approval_fn
        self.backend = backend
        self.config = SimpleNamespace(needs_sandbox=False)
        self.closed = False

    @property
    def executor(self):
        return object()

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


class FakeAgent:
    def __init__(self, response, tools):
        self.response = response
        self.tools = tools
        self.tasks = []

    def step(self, text):
        self.tasks.append(text)
        return self.response

    def tool_results(self, response):
        return self.tools


def make_response(content, success, status="succeeded", error=None):
    return SimpleNamespace(
        msgs=[SimpleNamespace(content=content)],
        info={"task_outcome": {"success": success, "status": status, "error": error}},
    )


@pytest.fixture
def fake_cli(monkeypatch):
    state = SimpleNamespace(runtime=None, agent=None)

    def fake_runtime(agent_id, **kwargs):
        state.runtime = FakeRuntime(agent_id, **kwargs)
        return state.runtime

    def fake_build(rt, model=None):
        return state.agent

    monkeypatch.setattr(mas.core, "AgentRuntime", fake_runtime)
    monkeypatch.setattr("mas.agents.filer.build_filer", fake_build)
    return state


def run_cli(monkeypatch, capsys, *argv):
    """执行 CLI，返回 (解析后的 JSON 输出, 退出码)。"""
    monkeypatch.setattr("sys.argv", ["mas", *argv])
    code = 0
    try:
        main()
    except SystemExit as exc:  # 失败时 cmd_filer 用 SystemExit(1) 报错
        code = exc.code if isinstance(exc.code, int) else 1
    return json.loads(capsys.readouterr().out), code


def test_filer_cli_reports_success(fake_cli, monkeypatch, capsys):
    fake_cli.agent = FakeAgent(
        make_response("已创建 notes/a.md", True),
        [{"tool": "write_file", "ok": True}, {"tool": "read_file", "ok": None}],
    )

    payload, code = run_cli(monkeypatch, capsys, "filer", "创建 notes/a.md")

    assert code == 0
    assert payload["success"] is True and payload["status"] == "succeeded"
    assert payload["error"] is None
    assert payload["content"] == "已创建 notes/a.md"
    assert [tool["tool"] for tool in payload["tools"]] == ["write_file", "read_file"]
    assert fake_cli.agent.tasks == ["创建 notes/a.md"]


def test_filer_cli_exits_nonzero_when_task_fails(fake_cli, monkeypatch, capsys):
    fake_cli.agent = FakeAgent(
        make_response("文件已创建", False, status="failed", error="没有调用写操作工具"),
        [],
    )

    payload, code = run_cli(monkeypatch, capsys, "filer", "创建 notes/a.md")

    assert code == 1
    assert payload["success"] is False
    assert payload["status"] == "failed"
    assert payload["error"] == "没有调用写操作工具"


def test_filer_cli_uses_console_approval_and_backend(fake_cli, monkeypatch, capsys):
    fake_cli.agent = FakeAgent(make_response("ok", True), [])

    run_cli(monkeypatch, capsys, "filer", "看一下目录", "--backend", "local")

    assert fake_cli.runtime.agent_id == "filer"
    assert fake_cli.runtime.backend == "local"
    assert fake_cli.runtime.approval_fn.__name__ == "console_approval"
    assert fake_cli.runtime.closed is True
