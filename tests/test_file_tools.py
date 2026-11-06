from __future__ import annotations

import pytest

from mas.core import AgentRuntime
from mas.tools.file_tools import BACKUP_DIR, MAX_DOC_BYTES, DocFileTools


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
