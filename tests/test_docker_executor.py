"""Docker 生命周期与执行边界：用假 Docker daemon 离线验证，无需 API key。"""
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mas.core import AgentRuntime
from mas.sandbox import DockerExecutor, LocalExecutor, Policy, SandboxPolicy, SandboxViolation, Workspace
from mas.sandbox.executor import _docker_environment, make_executor


@pytest.fixture
def docker_env(tmp_path, monkeypatch):
    client, container = Mock(), Mock()
    client.containers.create.return_value = container
    container.exec_run.return_value = SimpleNamespace(exit_code=0, output=(b"ok\n", None))
    connect = Mock(return_value=client)
    monkeypatch.setattr("docker.from_env", connect)
    workspace = Workspace("coder", tmp_path)
    policy = Policy(SandboxPolicy("coder", mem_limit="256m", cpus=0.5,
                                  secrets=["GITHUB_TOKEN"]))
    executor = DockerExecutor(workspace, policy, image="test-sandbox:local")
    yield executor, client, container, connect
    executor.stop()


def test_only_own_workspace_mounted_with_limits_and_no_credentials(docker_env, monkeypatch):
    ex, client, container, _ = docker_env
    monkeypatch.setenv("GITHUB_TOKEN", "audit-token")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "audit-api-key")
    ex.start()
    options = client.containers.create.call_args.kwargs
    assert options["volumes"] == {str(ex.workspace.root): {"bind": "/workspace", "mode": "rw"}}
    assert options["environment"] == {}
    assert options["network_mode"] == "none"
    assert options["mem_limit"] == "256m" and options["nano_cpus"] == 500_000_000
    assert options["user"] == "sandbox" and options["cap_drop"] == ["ALL"]
    assert options["pids_limit"] == 128
    assert "audit-token" not in str(client.mock_calls)
    assert "audit-api-key" not in str(client.mock_calls)
    ex.start()
    container.start.assert_called_once()


def test_network_enabled_and_container_names_unique(docker_env):
    ex, client, _, _ = docker_env
    other = DockerExecutor(ex.workspace, ex.policy)
    assert other.container_name != ex.container_name
    ex.policy.cfg.network = True
    ex.start()
    assert client.containers.create.call_args.kwargs["network_mode"] == "bridge"


def test_docker_unavailable_never_falls_back_to_host(docker_env, monkeypatch):
    ex, _, _, connect = docker_env
    connect.side_effect = OSError("daemon unavailable")
    local = Mock()
    monkeypatch.setattr("mas.sandbox.executor.LocalExecutor", local)
    with pytest.raises(RuntimeError, match="不会降级"):
        make_executor(ex.workspace, ex.policy, prefer_docker=True)
    local.assert_not_called()


def test_partial_start_failure_cleans_created_container(docker_env):
    ex, client, container, _ = docker_env
    container.start.side_effect = RuntimeError("start failed")
    with pytest.raises(RuntimeError, match="启动失败"):
        ex.start()
    container.remove.assert_called_once_with(force=True)
    client.close.assert_called_once()


def test_exit_code_output_and_literal_argv_preserved(docker_env):
    ex, _, container, _ = docker_env
    container.exec_run.return_value = SimpleNamespace(exit_code=7, output=(b"out\xff", b"err"))
    args = ["python", "a file.py", "literal & $(command)"]
    result = ex.run_argv(args)
    assert result.exit_code == 7 and not result.ok
    assert result.stdout == "out\ufffd" and result.stderr == "err"
    container.exec_run.assert_called_once_with(args, workdir="/workspace", user="sandbox", demux=True)


def test_shell_also_uses_container(docker_env):
    ex, _, container, _ = docker_env
    assert ex.run("python main.py").ok
    assert container.exec_run.call_args.args == (["bash", "-lc", "python main.py"],)


def test_timeout_removes_container_and_next_command_recreates_it(docker_env):
    ex, client, container, _ = docker_env
    stopped = threading.Event()

    def blocking_exec(*args, **kwargs):
        stopped.wait(5)
        return SimpleNamespace(exit_code=137, output=(None, None))

    container.exec_run.side_effect = blocking_exec
    container.remove.side_effect = lambda **kwargs: stopped.set()
    try:
        result = ex.run_argv(["python", "long_running.py"], timeout=1)
        assert result.timed_out and not result.ok
        container.remove.assert_called_once_with(force=True)
        container.exec_run.side_effect = None
        assert ex.run_argv(["python", "next.py"]).ok
        assert client.containers.create.call_count == 2
    finally:
        stopped.set()


def test_exec_transport_error_destroys_container(docker_env):
    ex, _, container, _ = docker_env
    container.exec_run.side_effect = OSError("connection lost")
    with pytest.raises(RuntimeError, match="不会在宿主机重试"):
        ex.run("python main.py")
    container.remove.assert_called_once_with(force=True)


def test_cleanup_failure_is_reported_and_can_be_retried(docker_env):
    ex, _, container, _ = docker_env
    ex.start()
    container.remove.side_effect = RuntimeError("daemon error")
    with pytest.raises(RuntimeError, match="daemon error"):
        ex.stop()
    container.remove.side_effect = None
    ex.stop()
    ex.stop()
    assert container.remove.call_count == 2


@pytest.mark.parametrize("call", [
    lambda ex: ex.run("git push origin main"),
    lambda ex: ex.run_argv(["git", "-C", "repo", "push", "origin", "main"]),
])
def test_denied_commands_do_not_start_docker(docker_env, call):
    ex, _, _, connect = docker_env
    with pytest.raises(SandboxViolation):
        call(ex)
    connect.assert_not_called()


@pytest.mark.parametrize("args", [
    ["git", "push", "origin", "main"],
    ["git", "-C", "repo", "push", "origin", "main"],
])
def test_git_argv_approval_requested_once(docker_env, args):
    ex, _, _, _ = docker_env
    approval = Mock(return_value=True)
    ex.policy.approval_fn = approval
    assert ex.run_argv(args).ok
    approval.assert_called_once()


@pytest.mark.parametrize("agent_id", ["coder", "filer", "searcher"])
def test_runtime_defaults_to_docker_and_closes_it(tmp_path, monkeypatch, agent_id):
    client, container = Mock(), Mock()
    client.containers.create.return_value = container
    monkeypatch.setattr("docker.from_env", Mock(return_value=client))
    with AgentRuntime(agent_id, data_root=tmp_path) as runtime:
        assert runtime.backend == "docker"
        assert isinstance(runtime.executor, DockerExecutor)
    container.remove.assert_called_once_with(force=True)
    runtime.close()
    container.remove.assert_called_once()


def test_local_backend_requires_explicit_selection(tmp_path, monkeypatch):
    connect = Mock()
    monkeypatch.setattr("docker.from_env", connect)
    with AgentRuntime("filer", data_root=tmp_path, backend="local") as runtime:
        assert isinstance(runtime.executor, LocalExecutor)
    connect.assert_not_called()


def test_legacy_local_selection_still_works(tmp_path):
    with AgentRuntime("coder", data_root=tmp_path, prefer_docker=False) as runtime:
        assert runtime.backend == "local"
        assert isinstance(runtime.executor, LocalExecutor)


@pytest.mark.parametrize("kwargs", [
    {"backend": "auto"}, {"backend": "local", "prefer_docker": True},
    {"backend": "docker", "prefer_docker": False},
])
def test_invalid_backend_rejected_before_connection(tmp_path, monkeypatch, kwargs):
    connect = Mock()
    monkeypatch.setattr("docker.from_env", connect)
    with pytest.raises(ValueError):
        AgentRuntime("filer", data_root=tmp_path, **kwargs)
    connect.assert_not_called()


def test_factory_defaults_to_docker_and_does_not_fall_back(docker_env, monkeypatch):
    ex, _, _, connect = docker_env
    connect.side_effect = OSError("daemon unavailable")
    local = Mock()
    monkeypatch.setattr("mas.sandbox.executor.LocalExecutor", local)
    with pytest.raises(RuntimeError, match="不会降级"):
        make_executor(ex.workspace, ex.policy)
    local.assert_not_called()


def test_desktop_socket_selected_without_default_socket(tmp_path, monkeypatch):
    for key in ("DOCKER_HOST", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(Path, "exists", lambda self: False)
    monkeypatch.setattr(Path, "is_socket", lambda self: True)
    monkeypatch.setenv("GITHUB_TOKEN", "not-part-of-docker-connection")
    environment = _docker_environment()
    expected_socket = tmp_path / ".docker" / "run" / "docker.sock"
    assert environment == {"DOCKER_HOST": f"unix://{expected_socket}"}


def test_explicit_docker_host_is_preserved(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///explicit/docker.sock")
    assert _docker_environment()["DOCKER_HOST"] == "unix:///explicit/docker.sock"


def test_closing_unused_runtime_does_not_start_docker(tmp_path, monkeypatch):
    connect = Mock()
    monkeypatch.setattr("docker.from_env", connect)
    AgentRuntime("coder", data_root=tmp_path).close()
    connect.assert_not_called()


@pytest.mark.parametrize("args", [[], "python main.py", [""], ["python", "\0"]])
def test_invalid_arguments_rejected_before_start(docker_env, args):
    ex, _, _, connect = docker_env
    with pytest.raises(ValueError):
        ex.run_argv(args)
    connect.assert_not_called()


@pytest.mark.parametrize("timeout", [0, -1])
def test_invalid_timeouts_rejected_before_start(docker_env, timeout):
    ex, _, _, connect = docker_env
    with pytest.raises(ValueError):
        ex.run("python main.py", timeout=timeout)
    connect.assert_not_called()
