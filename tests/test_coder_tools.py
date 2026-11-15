"""真实本地 Python / pytest / Git，均在临时工作区，无网络 / LLM / 真实远端。"""
import json
from unittest.mock import Mock

import pytest

from mas.core import AgentRuntime
from mas.tools.code_tools import CodeTools
from mas.tools.coder_support import CoderSession
from mas.tools.git_tools import GitTools


@pytest.fixture
def tools(tmp_path):
    with AgentRuntime("coder", data_root=tmp_path, prefer_docker=False) as rt:
        session = CoderSession(rt)
        yield rt, CodeTools(rt, session), GitTools(rt, session), session


def test_code_write_read_run_and_literal_arguments(tools):
    _, code, _, _ = tools
    assert code.write_code("a file.py", "import sys; print(sys.argv[1])")["ok"]
    assert "import sys" in code.read_code("a file.py")["content"]
    assert "a file.py" in code.list_code()["files"]
    result = code.run_code("a file.py", ["literal & echo MUST_NOT_RUN"])
    assert result["ok"] and result["stdout"].strip() == "literal & echo MUST_NOT_RUN"


@pytest.mark.parametrize("path", ["../escape.py", ".git/config", ".mas/code.py", ".env", "report.docx"])
def test_paths_and_document_formats_rejected(tools, path):
    _, code, _, _ = tools
    assert not code.write_code(path, "text")["ok"]
    assert not code.read_code(path)["ok"]


@pytest.mark.parametrize("source,passed,failed,errors,skipped", [
    ("def test_a(): assert 2 == 2", 1, 0, 0, 0),
    ("def test_a(): assert 2 == 3", 0, 1, 0, 0),
    ("def test_a(: pass", 0, 0, 1, 0),
    ("import pytest\n@pytest.mark.skip\ndef test_a(): pass", 0, 0, 0, 1),
    ("value = 1", 0, 0, 0, 0),
])
def test_junit_outcomes(tools, source, passed, failed, errors, skipped):
    _, code, _, session = tools
    code.write_code("tests/test_sample.py", source)
    result = code.run_tests()
    assert (result["passed"], result["failed"], result["errors"], result["skipped"]) == (
        passed, failed, errors, skipped)
    assert result["ok"] == (passed > 0 and failed == errors == 0)
    assert session.check(("run_tests",))[0] == result["ok"]


def test_tests_invalidate_on_tool_and_external_write(tools):
    rt, code, _, session = tools
    code.write_code("tests/test_sample.py", "def test_a(): assert True")
    assert code.run_tests()["ok"]
    assert session.check(("run_tests",))[0]
    rt.workspace.write_text("extra.py", "x = 1")
    assert not session.check(("run_tests",))[0]
    assert code.run_tests()["ok"]
    code.write_code("extra.py", "x = 1")
    assert not session.check(("run_tests",))[0]


def test_test_and_tool_budgets(tools):
    _, code, _, session = tools
    session.max_test_runs = 1
    code.write_code("tests/test_a.py", "def test_a(): assert True")
    assert code.run_tests()["ok"]
    assert not code.run_tests()["ok"] and session.exhausted
    session.reset()
    session.max_actions = 1
    assert code.list_code()["ok"]
    assert code.list_code()["budget_exhausted"]


def test_timeout_has_no_false_pass(tools):
    _, code, _, session = tools
    code.write_code("tests/test_wait.py", "import time\ndef test_wait(): time.sleep(10)")
    result = code.run_tests(timeout=1)
    assert result["timed_out"] and not result["ok"]
    assert not session.check(("run_tests",))[0]


def test_git_init_commit_log_and_special_message(tools):
    _, code, git, session = tools
    assert git.git_init("repo with spaces")["ok"]
    code.write_code("repo with spaces/main.py", "print('hello')")
    message = 'feat: literal "quote" & echo NOT_A_COMMAND'
    result = git.git_commit(message, "repo with spaces")
    assert result["ok"], result
    assert len(result["commit_sha"]) == 40
    assert git.git_log(repo="repo with spaces")["commits"][0]["message"] == message
    assert session.check(("git_commit",))[0]
    assert not git.git_commit("nothing changed", "repo with spaces")["ok"]


def test_git_delete_and_secret_preflight(tools, monkeypatch):
    rt, code, git, _ = tools
    git.git_init()
    code.write_code("main.py", "x = 1")
    assert git.git_commit("initial")["ok"]
    rt.workspace.delete("main.py")
    assert git.git_commit("delete main")["ok"]
    monkeypatch.setenv("GITHUB_TOKEN", "ARTIFICIAL_VALUE_FOR_TEST")
    code.write_code("secret.py", "value = 'ARTIFICIAL_VALUE_FOR_TEST'")
    result = git.git_commit("must fail")
    assert not result["ok"] and "ARTIFICIAL_VALUE_FOR_TEST" not in json.dumps(result)


def test_local_bare_push_approved_once_and_remote_ref_matches(tools):
    rt, code, git, _ = tools
    remote = rt.workspace.resolve(".mas/remote.git")
    remote.parent.mkdir(parents=True)
    assert rt.executor.run_argv(["git", "init", "--bare", str(remote)]).ok
    git.git_init()
    code.write_code("main.py", "x = 1")
    commit = git.git_commit("initial")
    assert git.git_remote(".mas/remote.git")["ok"]
    approval = Mock(return_value=True)
    rt.policy.approval_fn = approval
    result = git.git_push()
    assert result["ok"], result
    approval.assert_called_once()
    assert commit["commit_sha"] in approval.call_args.args[0].detail
    actual = rt.executor.run_argv(["git", "--git-dir", str(remote), "rev-parse", "refs/heads/main"])
    assert actual.stdout.strip() == commit["commit_sha"]


def test_push_denied_and_unsafe_remote_rejected(tools):
    rt, code, git, _ = tools
    git.git_init()
    code.write_code("main.py", "x = 1")
    git.git_commit("initial")
    for url in ("https://token@github.com/a/b.git", "ext::evil", "../../outside"):
        assert not git.git_remote(url)["ok"]
    assert git.git_remote(".mas/remote.git")["ok"]
    result = git.git_push()
    assert not result["ok"] and "SandboxViolation" in result["error"]


def test_real_local_non_fast_forward_keeps_remote_sha(tools):
    rt, code, git, _ = tools
    rt.policy.approval_fn = lambda action: True
    remote = rt.workspace.resolve('.mas/remote.git')
    remote.parent.mkdir(parents=True)
    assert rt.executor.run_argv(['git', 'init', '--bare', str(remote)]).ok
    assert git.git_init()['ok']
    code.write_code('main.py', 'x = 1')
    assert git.git_commit('seed')['ok']
    assert git.git_remote('.mas/remote.git')['ok']
    assert git.git_push()['ok']
    code.write_code('main.py', 'x = 2')
    advanced = git.git_commit('remote advances')
    assert git.git_push()['ok']
    # 将本地 ref 回到父提交后创建另一条历史，不使用 reset --hard 或强推。
    assert git._git('.', ['checkout', '-b', 'diverged', 'HEAD~1']).ok
    code.write_code('main.py', 'x = 3')
    assert git.git_commit('divergent')['ok']
    # git_push 同名分支接口：用本地分支覆盖 main ref，触发正常 non-fast-forward 拒绝。
    assert git._git('.', ['branch', '-f', 'main', 'HEAD']).ok
    result = git.git_push(branch='main')
    assert not result['ok']
    assert 'rejected' in result['stderr'] + result['stdout']
    actual = rt.executor.run_argv(['git', '--git-dir', str(remote), 'rev-parse', 'refs/heads/main'])
    assert actual.stdout.strip() == advanced['commit_sha']


def test_git_cannot_accidentally_use_parent_repo(tools):
    rt, _, git, _ = tools
    git.git_init()
    rt.workspace.resolve("child").mkdir()
    assert not git.git_status("child")["ok"]


def test_commit_and_push_must_refer_to_same_commit(tools):
    _, _, _, session = tools
    session.actions = [
        {"tool": "git_commit", "result": {"ok": True, "commit_sha": "a" * 40}},
        {"tool": "git_push", "result": {"ok": True, "commit_sha": "b" * 40}},
    ]
    assert not session.check(("git_commit", "git_push"))[0]
