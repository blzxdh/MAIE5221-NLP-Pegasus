import ast
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mas.core import AgentRuntime
from mas.sandbox import ExecResult, Policy, SandboxPolicy, Workspace
from mas.tools.code_tools import CodeTools
from mas.tools.coder_support import CoderSession
from mas.tools.coder_support import redact
from mas.tools.git_tools import GitTools
from mas.tools.git_transport import GitPushTransport, PUSH_SCRIPT


def test_credential_container_only_mounts_readonly_bundle(tmp_path, monkeypatch):
    workspace = Workspace("sealed", tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "ARTIFICIAL_TOKEN")
    transport = GitPushTransport(workspace, Policy(SandboxPolicy("coder", network=True)))
    options = transport._container_options()
    assert options["volumes"] == {str(workspace.root): {"bind": "/workspace", "mode": "ro"}}
    assert options["environment"] == {"GITHUB_TOKEN": "ARTIFICIAL_TOKEN"}


def test_rejected_url_credentials_are_redacted_even_if_not_environment_values():
    result = redact({"url": "https://someuser:somepassword@github.com/a/b.git"})
    assert "somepassword" not in result["url"]


def test_github_push_seals_bundle_before_approval_and_never_logs_token(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ARTIFICIAL_TOKEN")
    approval = Mock(return_value=True)
    with AgentRuntime("coder", data_root=tmp_path, prefer_docker=False, approval_fn=approval) as rt:
        session = CoderSession(rt)
        git, code = GitTools(rt, session), CodeTools(rt, session)
        assert git.git_init()["ok"]
        code.write_code("main.py", "print('hello')")
        commit = git.git_commit("initial")
        assert commit["ok"], commit
        assert git.git_remote("https://github.com/example/example.git")["ok"]
        sealed_paths = []

        def fake_push(transport, url, ref, sha, timeout=60):
            assert approval.call_count == 1
            assert url == "https://github.com/example/example.git"
            assert sha == commit["commit_sha"] and ref == "refs/heads/main"
            sealed_paths.append(transport.workspace.root)
            assert list(transport.workspace.root.iterdir()) == [transport.workspace.root / "source.bundle"]
            # 封存副本与源工作区 / .git 配置分离，批准内容包含固定 SHA 和 bundle hash。
            assert rt.workspace.root not in transport.workspace.root.parents
            assert sha in approval.call_args.args[0].detail
            assert "bundle_sha256=" in approval.call_args.args[0].detail
            return ExecResult(0, "pushed", "", 0.1)

        monkeypatch.setattr(GitPushTransport, "push_approved", fake_push)
        result = git.git_push()
        assert result["ok"], result
        assert not sealed_paths[0].exists()
        assert "ARTIFICIAL_TOKEN" not in json.dumps(session.actions)
        assert not list(rt.workspace.resolve(".mas/push").glob("*.bundle"))


def test_trusted_push_script_askpass_and_error_redaction(monkeypatch, capsys):
    ast.parse(PUSH_SCRIPT)
    monkeypatch.setenv("GITHUB_TOKEN", "ARTIFICIAL_TOKEN")
    sha = "a" * 40
    monkeypatch.setattr(sys, "argv", ["push", "https://github.com/a/b.git", "refs/heads/main", sha])
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if "rev-parse" in args:
            return SimpleNamespace(returncode=0, stdout=sha + "\n", stderr="")
        if "push" in args:
            askpass = Path(kwargs["env"]["GIT_ASKPASS"]).read_text()
            assert askpass.startswith("#!/bin/sh\n")
            assert "$GITHUB_TOKEN" in askpass and "ARTIFICIAL_TOKEN" not in askpass
            assert not any("ARTIFICIAL_TOKEN" in a for a in args)
            return SimpleNamespace(returncode=1, stdout="", stderr="error ARTIFICIAL_TOKEN")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SystemExit):
        exec(PUSH_SCRIPT, {})
    assert "[REDACTED]" in capsys.readouterr().err
    assert "--template=" in calls[0]


def test_transport_cleans_up_even_if_push_raises(tmp_path, monkeypatch):
    transport = GitPushTransport(Workspace("sealed", tmp_path), Policy(SandboxPolicy("coder")))
    monkeypatch.setattr(transport, "_execute", Mock(side_effect=RuntimeError("network error")))
    cleanup = Mock()
    monkeypatch.setattr(transport, "stop", cleanup)
    with pytest.raises(RuntimeError):
        transport.push_approved("https://github.com/a/b.git", "refs/heads/main", "a" * 40)
    cleanup.assert_called_once()


@pytest.mark.parametrize('approve,stderr', [
    (False, ''),
    (True, 'remote: Invalid username or token. Authentication failed'),
    (True, '! [rejected] main -> main (non-fast-forward)'),
])
def test_push_failure_feedback_preserves_remote_boundary(tmp_path, monkeypatch, approve, stderr):
    """离线注入传输错误；不代表真实 GitHub 的认证验证。"""
    approval = Mock(return_value=approve)
    transport = Mock(return_value=ExecResult(1, '', stderr, .1))
    monkeypatch.setattr(GitPushTransport, 'push_approved', transport)
    with AgentRuntime('coder', data_root=tmp_path, backend='local', approval_fn=approval) as rt:
        git = GitTools(rt)
        assert git.git_init()['ok']
        rt.workspace.write_text('README.md', '# push fixture')
        commit = git.git_commit('seed')
        assert commit['ok']
        assert git.git_remote('https://github.com/example/agent3-test.git')['ok']
        result = git.git_push()
        assert not result['ok']
        assert commit['commit_sha'] in approval.call_args.args[0].detail
        assert 'target=refs/heads/main' in approval.call_args.args[0].detail
        assert transport.call_count == int(approve)
        if approve:
            assert stderr in result['stderr']
        assert not list(rt.workspace.resolve('.mas/push').glob('*.bundle'))
