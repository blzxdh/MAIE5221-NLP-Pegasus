import pytest

from mas.sandbox import SandboxViolation, Workspace


def test_read_write_inside(tmp_path):
    ws = Workspace("filer", tmp_path)
    ws.write_text("notes/a.md", "# hi")
    assert ws.read_text("notes/a.md") == "# hi"
    assert ws.list_dir(".") == ["notes/"]


@pytest.mark.parametrize("bad", [
    "../coder/secret.txt", "a/../../x.txt", "/etc/passwd",
    "C:/Windows/tmp", r"C:\Windows\tmp", r"C:tmp", r"\tmp", r"\\host\share\tmp",
])
def test_escape_blocked(tmp_path, bad):
    ws = Workspace("filer", tmp_path)
    with pytest.raises(SandboxViolation):
        ws.resolve(bad)


def test_symlink_escape_blocked(tmp_path, make_symlink):
    other = Workspace("coder", tmp_path)
    other.write_text("secret.txt", "token")
    ws = Workspace("filer", tmp_path)
    make_symlink(ws.root / "link", other.root, target_is_directory=True)
    with pytest.raises(SandboxViolation):
        ws.read_text("link/secret.txt")


def test_agents_are_isolated(tmp_path):
    a, b = Workspace("filer", tmp_path), Workspace("coder", tmp_path)
    a.write_text("x.txt", "1")
    assert not b.exists("x.txt")
