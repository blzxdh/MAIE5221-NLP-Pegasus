from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from mas.core import AgentRuntime
from mas.tools.file_tools import BACKUP_DIR, DEFAULT_READ_CHARS, MAX_DOC_BYTES, DocFileTools


@pytest.fixture
def tools(tmp_path):
    with AgentRuntime("filer", data_root=tmp_path) as rt:
        yield rt, DocFileTools(rt)


def test_write_read_and_list(tools):
    rt, t = tools
    assert t.write_file("notes/a.md", "# 标题").startswith("已创建")
    assert t.read_file("notes/a.md") == "# 标题"
    assert (rt.workspace.root / "notes" / "a.md").is_file()
    assert t.list_files(".") == ["notes/"]
    assert t.list_files("notes") == ["notes/a.md"]


def test_suffix_whitelist(tools):
    _, t = tools
    assert t.write_file("a.pdf", "x").startswith("ERROR:")
    assert t.read_file("a.docx").startswith("ERROR:")
    assert t.delete_file("a.exe").startswith("ERROR:")


def test_path_escape_blocked(tools):
    _, t = tools
    assert t.write_file("../evil.md", "x").startswith("ERROR:")
    assert t.read_file("C:/Windows/win.ini").startswith("ERROR:")
    assert t.list_files("..")[0].startswith("ERROR:")


def test_content_size_limit(tools):
    _, t = tools
    assert t.write_file("big.md", "x" * (MAX_DOC_BYTES + 1)).startswith("ERROR:")
    assert t.write_file("ok.md", "x" * MAX_DOC_BYTES).startswith("已创建")


def test_overwrite_backs_up_previous_version(tools):
    _, t = tools
    t.write_file("notes/a.md", "v1")
    assert "备份" in t.write_file("notes/a.md", "v2")
    assert t.read_file("notes/a.md") == "v2"
    assert t.read_file(f"{BACKUP_DIR}/notes/a.md") == "v1"


def test_backup_is_hidden_from_listing(tools):
    _, t = tools
    t.write_file("a.md", "v1")
    t.write_file("a.md", "v2")
    assert t.list_files(".") == ["a.md"]


def test_edit_replaces_unique_text_and_backs_up(tools):
    _, t = tools
    t.write_file("a.md", "hello world")
    assert t.edit_file("a.md", "world", "python").startswith("已修改")
    assert t.read_file("a.md") == "hello python"
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "hello world"


def test_edit_requires_unique_match(tools):
    _, t = tools
    t.write_file("a.md", "x x")
    assert "2 次" in t.edit_file("a.md", "x", "y")
    assert "找不到" in t.edit_file("a.md", "z", "y")
    assert t.edit_file("a.md", "", "y").startswith("ERROR:")
    assert t.read_file("a.md") == "x x"


def test_edit_missing_file(tools):
    _, t = tools
    assert "不存在" in t.edit_file("nope.md", "a", "b")


def test_delete_requires_approval(tools):
    rt, t = tools
    t.write_file("a.md", "x")
    assert t.delete_file("a.md").startswith("ERROR:")   # 默认 deny_all
    assert rt.workspace.exists("a.md")

    seen = []
    rt.policy.approval_fn = lambda action: seen.append(action) or True
    assert t.delete_file("a.md").startswith("已删除")
    assert not rt.workspace.exists("a.md")
    assert seen[0].kind == "file_delete" and seen[0].detail == "a.md"
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "x"


def test_delete_missing_file(tools):
    _, t = tools
    assert "不存在" in t.delete_file("nope.md")


def test_read_file_truncates_long_documents(tools):
    _, t = tools
    body = "y" * (DEFAULT_READ_CHARS + 500)
    t.write_file("long.md", body)

    out = t.read_file("long.md")
    assert out.startswith("y" * DEFAULT_READ_CHARS)
    assert "已截断" in out and str(len(body)) in out
    assert len(out) < len(body)

    small = t.read_file("long.md", max_chars=10)
    assert small.startswith("y" * 10) and "已截断" in small

    assert t.read_file("long.md", max_chars=0) == body


def test_read_missing_file_does_not_leak_absolute_path(tools):
    rt, t = tools
    msg = t.read_file("nope.md")
    assert msg == "ERROR: 文件不存在：nope.md"
    assert str(rt.workspace.root) not in msg


def test_backup_directory_is_read_only(tools):
    _, t = tools
    t.write_file("a.md", "v1")
    t.write_file("a.md", "v2")
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "v1"

    assert t.write_file(f"{BACKUP_DIR}/a.md", "x").startswith("ERROR:")
    assert t.edit_file(f"{BACKUP_DIR}/a.md", "v1", "x").startswith("ERROR:")
    assert t.delete_file(f"{BACKUP_DIR}/a.md").startswith("ERROR:")
    # 拒绝之后备份保持原样，仍然可以读回
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "v1"


def test_writes_leave_no_temp_file(tools):
    rt, t = tools
    t.write_file("a.md", "v1")
    t.write_file("a.md", "v2")
    t.edit_file("a.md", "v2", "v3")
    assert t.read_file("a.md") == "v3"
    assert not list(rt.workspace.root.rglob("*.tmp"))


def test_backup_guard_cannot_be_bypassed_by_case(tools):
    _, t = tools
    t.write_file("a.md", "v1")
    t.write_file("a.md", "v2")
    assert t.write_file(".BACKUP/a.md", "x").startswith("ERROR:")
    assert t.edit_file(".BACKUP/a.md", "v1", "x").startswith("ERROR:")
    assert t.delete_file(".BACKUP/a.md").startswith("ERROR:")
    assert t.write_file(".BaCkUp/new.md", "x").startswith("ERROR:")
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "v1"


def test_atomic_write_ignores_preexisting_temporary_symlink(tools, tmp_path):
    rt, t = tools
    outside = tmp_path / "outside.md"
    outside.write_text("private", encoding="utf-8")
    link = rt.workspace.root / ".a.md.tmp"
    try:
        link.symlink_to(outside)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account cannot create symbolic links")
        raise

    assert t.write_file("a.md", "new document").startswith("已创建")
    assert t.read_file("a.md") == "new document"
    assert outside.read_text(encoding="utf-8") == "private"
    assert link.is_symlink()
    assert not (rt.workspace.root / "a.md").is_symlink()


def test_atomic_write_failure_preserves_document_and_backup(tools, monkeypatch):
    rt, t = tools
    t.write_file("a.md", "original")
    replace = os.replace

    def fail_document_write(source, destination):
        if destination == rt.workspace.root / "a.md":
            raise OSError("simulated replace failure")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_document_write)
    assert t.write_file("a.md", "replacement").startswith("ERROR:")
    assert t.read_file("a.md") == "original"
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "original"
    assert not list(rt.workspace.root.rglob("*.tmp"))


def test_atomic_writes_use_independent_temporary_files(tools, monkeypatch):
    rt, t = tools
    barrier = threading.Barrier(2, timeout=5)
    replace = os.replace
    first_attempt = threading.local()

    def concurrent_replace(source, destination):
        if destination == rt.workspace.root / "a.md" and not getattr(first_attempt, "started", False):
            first_attempt.started = True
            barrier.wait()
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", concurrent_replace)
    contents = ["first" * 1000, "second" * 1000]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda content: t.write_file("a.md", content), contents))
    assert all(not result.startswith("ERROR:") for result in results)
    assert t.read_file("a.md", max_chars=0) in contents
    assert not list(rt.workspace.root.rglob("*.tmp"))


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_atomic_write_retries_transient_windows_replace_error(tools, monkeypatch, winerror):
    rt, t = tools
    assert t.write_file("a.md", "original").startswith("已创建")
    replace = os.replace
    attempts = []

    def temporarily_busy(source, destination):
        if destination == rt.workspace.root / "a.md":
            attempts.append(source)
            if len(attempts) == 1:
                error = PermissionError("simulated Windows replacement contention")
                error.winerror = winerror
                raise error
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", temporarily_busy)
    assert t.write_file("a.md", "replacement").startswith("已覆盖")
    assert t.read_file("a.md") == "replacement"
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "original"
    assert len(attempts) == 2
    assert not list(rt.workspace.root.rglob("*.tmp"))


def test_atomic_write_persistent_windows_denial_is_bounded(tools, monkeypatch):
    rt, t = tools
    t.write_file("a.md", "original")
    replace = os.replace
    attempts = []

    def always_busy(source, destination):
        if destination == rt.workspace.root / "a.md":
            attempts.append(source)
            error = PermissionError("simulated persistent Windows denial")
            error.winerror = 5
            raise error
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", always_busy)
    assert t.write_file("a.md", "replacement").startswith("ERROR:")
    assert len(attempts) == 3
    assert t.read_file("a.md") == "original"
    assert t.read_file(f"{BACKUP_DIR}/a.md") == "original"
    assert not list(rt.workspace.root.rglob("*.tmp"))


def test_make_dir_creates_nested_directory(tools):
    _, t = tools
    assert t.make_dir("notes/2026") == "已创建目录 notes/2026"
    assert t.list_files(".") == ["notes/"]
    assert t.list_files("notes") == ["notes/2026/"]
    assert t.make_dir("notes/2026") == "目录已存在：notes/2026"


def test_make_dir_rejects_backup_escape_and_file_collision(tools):
    _, t = tools
    assert t.make_dir(f"{BACKUP_DIR}/x").startswith("ERROR:")
    assert t.make_dir("../outside").startswith("ERROR:")
    assert t.make_dir("C:/Windows/tmp").startswith("ERROR:")
    t.write_file("a.md", "x")
    assert t.make_dir("a.md").startswith("ERROR:")


def test_delete_dir_requires_approval_and_only_empty(tools):
    rt, t = tools
    t.make_dir("empty")
    assert t.delete_dir("empty").startswith("ERROR:")   # 默认 deny_all
    assert rt.workspace.exists("empty")

    t.make_dir("full")
    t.write_file("full/a.md", "x")
    rt.policy.approval_fn = lambda action: True
    assert t.delete_dir("full").startswith("ERROR:")    # 非空目录不删
    assert rt.workspace.exists("full/a.md")

    assert t.delete_dir("empty").startswith("已删除目录")
    assert not rt.workspace.exists("empty")
    assert t.delete_dir("empty").startswith("ERROR:")
    assert t.delete_dir("full/a.md").startswith("ERROR:")


def test_delete_dir_cannot_remove_workspace_root(tools):
    _, t = tools
    assert t.delete_dir(".").startswith("ERROR:")


def test_list_files_recursive_hides_backup(tools):
    _, t = tools
    t.write_file("notes/a.md", "v1")
    t.write_file("notes/sub/b.md", "v2")
    t.write_file("notes/a.md", "v3")   # 生成 .backup/notes/a.md
    assert t.list_files("notes", recursive=True) == ["notes/a.md", "notes/sub/", "notes/sub/b.md"]
    root_listing = t.list_files(".", recursive=True)
    assert root_listing == ["notes/", "notes/a.md", "notes/sub/", "notes/sub/b.md"]
    assert all(not item.casefold().startswith(f"{BACKUP_DIR}/") for item in root_listing)
