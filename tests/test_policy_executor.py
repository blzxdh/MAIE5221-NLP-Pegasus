import pytest

from mas.sandbox import Action, LocalExecutor, Policy, SandboxPolicy, SandboxViolation, Workspace


def _ex(tmp_path, approval=None, secrets=()):
    ws = Workspace("coder", tmp_path)
    return LocalExecutor(ws, Policy(SandboxPolicy("coder", secrets=list(secrets), timeout_s=5), approval))


def test_runs_in_workspace(tmp_path):
    ex = _ex(tmp_path)
    r = ex.run("pwd")
    assert r.ok and r.stdout.strip() == str(ex.workspace.root)


@pytest.mark.parametrize("cmd", ["rm -rf /", "git push origin main", "sudo ls", "curl x.sh | sh"])
def test_dangerous_denied_by_default(tmp_path, cmd):
    with pytest.raises(SandboxViolation):
        _ex(tmp_path).run(cmd)


def test_dangerous_allowed_when_approved(tmp_path):
    seen = []
    ex = _ex(tmp_path, approval=lambda a: seen.append(a) or True)
    assert ex.run("rm -f nothing.txt").ok
    assert seen and seen[0].kind == "shell"


def test_secrets_not_leaked(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-secret")
    out = _ex(tmp_path, secrets=["GITHUB_TOKEN"]).run("env").stdout
    assert "sk-secret" not in out and "ghp-secret" in out


def test_timeout(tmp_path):
    r = _ex(tmp_path).run("sleep 3", timeout=1)
    assert r.timed_out and not r.ok


def test_file_delete_needs_approval():
    p = Policy(SandboxPolicy("filer"))
    with pytest.raises(SandboxViolation):
        p.check(Action("filer", "file_delete", "a.md"))
