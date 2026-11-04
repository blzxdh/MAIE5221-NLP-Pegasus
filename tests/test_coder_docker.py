"""显式开启 MAS_DOCKER_TESTS=1 才运行；没有外部 GitHub 推送。"""
import os
from pathlib import Path

import pytest

from mas.agents.coder import CoderAgent
from mas.agents.coder_models import CoderTask
from mas.core import AgentRuntime
from mas.sandbox import Workspace
from mas.tools.code_tools import CodeTools
from mas.tools.git_tools import GitTools
from mas.tools.git_transport import GitPushTransport
from scripts.smoke_coder import ScriptedCoderModel, demo_actions

pytestmark = pytest.mark.skipif(os.getenv("MAS_DOCKER_TESTS") != "1", reason="real Docker opt-in")


def test_full_camel_docker_write_fail_repair_test_commit(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ARTIFICIAL_TOKEN")
    with AgentRuntime("coder", data_root=tmp_path) as rt:
        agent = CoderAgent(rt, model=ScriptedCoderModel(demo_actions()))
        result = agent.execute_task(CoderTask("write, test, repair and commit",
                                              required_tools=("run_tests", "git_commit")))
        assert result.success, result.to_dict()
        actions = rt.memory.list_episodes()[-1].actions
        assert any(a["tool"] == "run_tests" and not a["ok"] for a in actions)
        assert len(result.git["git_commit"]["commit_sha"]) == 40
        # 普通执行容器始终没有 Token，即使已经完成 Git 提交。
        assert agent.code_tools.run_shell("test -z \"$GITHUB_TOKEN\"")["ok"]


def test_real_sealed_bundle_transport_with_local_destination(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ARTIFICIAL_TOKEN")
    with AgentRuntime("coder", data_root=tmp_path) as rt:
        git, code = GitTools(rt), CodeTools(rt)
        assert git.git_init()["ok"]
        code.write_code("main.py", "print('hello')")
        commit = git.git_commit("initial")
        assert commit["ok"], commit
        bundle = ".mas/source.bundle"
        rt.workspace.resolve(bundle).parent.mkdir(parents=True, exist_ok=True)
        assert git._git(".", ["bundle", "create", bundle, "refs/heads/main"]).ok
        ws = Workspace("sealed", tmp_path / "transport")
        ws.resolve("source.bundle").write_bytes(rt.workspace.resolve(bundle).read_bytes())
        transport = GitPushTransport(ws, rt.policy)
        try:
            # 测试私有传输实现，不经过 GitTools 的 GitHub URL 入口；只推向容器内临时 bare repo。
            assert transport.run_argv(["git", "init", "--bare", "/tmp/remote.git"]).ok
            result = transport.push_approved("/tmp/remote.git", "refs/heads/main", commit["commit_sha"])
            assert result.ok, result.stderr
            assert "ARTIFICIAL_TOKEN" not in result.stdout + result.stderr
            assert list(ws.root.iterdir()) == [ws.resolve("source.bundle")]
        finally:
            transport.stop()
