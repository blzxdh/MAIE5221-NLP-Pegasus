import json
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from mas.orchestration.chat import ChatReply
from mas.web_ui import TaskSession


def wait_for(session, predicate):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        state = session.status()
        if predicate(state):
            return state
        sleep(0.01)
    pytest.fail(f"Unexpected task state: {session.status()}")


def test_ui_resumes_clarification_and_previews_workspace_file(tmp_path):
    description = "请根据材料整理课堂简报，并核对每一段要点。\n" * 30 + "最后回读完整的交付文件。"

    class Router:
        pending_task = None

        def send(self, body, target):
            assert target is None
            if self.pending_task is None:
                self.pending_task = ("task-1", body, "需要什么文件名？")
                return ChatReply("planner", "group", self.pending_task[2], task_id="task-1")

            self.pending_task = None
            session.progress(SimpleNamespace(
                event_type="task_created", task_id="sub-1", parent_task_id="task-1",
                description=description,
            ), {})
            folder = tmp_path / "workspaces" / "filer"
            folder.mkdir(parents=True)
            (folder / body).write_text("简报内容", encoding="utf-8")
            (folder / "memory").mkdir()
            (folder / "memory" / "agent2_history.json").write_text("{}", encoding="utf-8")
            return ChatReply("planner", "group", "已保存", True, "task-1",
                             subtasks=[{"id": "sub-1", "worker": "filer", "state": "DONE"}])

    @contextmanager
    def router_context(_):
        yield Router()

    session = TaskSession(router_context, {"filer": "文件员"}, tmp_path)
    try:
        session.submit("保存一份简报", None)
        needs_input = wait_for(session, lambda state: state["phase"] == "needs_input")
        with pytest.raises(ValueError, match="群聊"):
            session.submit("brief.md", "filer")
        session.submit("brief.md", None)
        done = wait_for(session, lambda state: state["phase"] == "done")
        assert needs_input["messages"][-1]["task_id"] == done["messages"][-1]["task_id"]
        assert done["tasks"] == [{"id": "sub-1", "worker": "filer", "state": "DONE", "description": description}]
        [file] = done["files"]
        assert session.preview(file["id"])["content"] == "简报内容"

        saved = tmp_path / "workspaces" / "filer" / file["name"]
        saved.rename(saved.with_suffix(".bak"))
        saved.symlink_to(Path("/etc/hosts"))
        with pytest.raises(OSError):
            session.preview(file["id"])
    finally:
        session.close()


def test_new_run_preserves_previous_files(tmp_path):
    @contextmanager
    def router_context(_):
        class Router:
            pending_task = None

            def send(self, body, target):
                workspace = tmp_path / "workspaces" / "filer"
                workspace.mkdir(parents=True, exist_ok=True)
                if body == "write":
                    (workspace / "first.md").write_text("First report", encoding="utf-8")
                    return ChatReply("planner", "group", "Done", True, "first")
                (workspace / "second.md").write_text("Second report", encoding="utf-8")
                return ChatReply("planner", "group", "Done 2", True, "second")

        yield Router()

    session = TaskSession(router_context, {"filer": "Filer"}, tmp_path)
    try:
        session.submit("write", None)
        first = wait_for(session, lambda state: state["phase"] == "done")
        [file1] = first["files"]
        assert file1["round"] == 1
        session.submit("write second", None)
        second = wait_for(session, lambda state: len(state["files"]) == 2 and state["phase"] == "done")
        names = {f["name"]: f for f in second["files"]}
        assert set(names) == {"first.md", "second.md"}
        assert names["first.md"]["round"] == 1
        assert names["second.md"]["round"] == 2
        assert session.preview(file1["id"])["content"] == "First report"
    finally:
        session.close()


def test_ui_waits_for_specific_approval_and_rejects_second_task(tmp_path):
    entered = Event()

    @contextmanager
    def router_context(session):
        class Router:
            pending_task = None

            def send(self, body, target):
                entered.set()
                allowed = session.approve(SimpleNamespace(agent_id=target, kind="file_delete", detail=body))
                return ChatReply(target, f"private:{target}", "处理完毕", allowed)
        yield Router()

    session = TaskSession(router_context, {"filer": "文件员"}, tmp_path)
    try:
        session.submit("brief.md", "filer")
        assert entered.wait(5)
        pending = wait_for(session, lambda state: state["approvals"])
        with pytest.raises(RuntimeError, match="执行"):
            session.submit("其他任务", None)
        request = pending["approvals"][0]
        assert request["detail"] == "brief.md"
        with pytest.raises(RuntimeError, match="已结束"):
            session.decide("invalid-id", True)
        session.decide(request["id"], False)
        done = wait_for(session, lambda state: state["phase"] == "failed")
        assert not done["approvals"]
        assert done["messages"][-1]["success"] is False
    finally:
        session.close()


def test_group_exposes_real_worker_events_and_renders_safe_markdown(tmp_path):
    @contextmanager
    def router_context(session):
        class Router:
            pending_task = None

            def send(self, body, target):
                ids = ["task.1", "task.2"]
                names = {"worker-1": "coder", "worker-2": "filer"}
                results = ["## Tests\n\n- 3 通过", "已保存 **报告**"]
                receipt = json.dumps({
                    "agent_id": "coder", "success": True, "summary": results[0], "duration_s": 10,
                    "tests": {"ok": True, "passed": 3, "failed": 0, "stdout": "full test log"},
                    "artifacts": [{"path": "report.md", "sha256": "full hash"}],
                    "handoff_files": ["report.md"], "git": {},
                })
                session.progress(SimpleNamespace(event_type="task_decomposed", subtask_ids=ids), names)
                session.progress(SimpleNamespace(event_type="task_created", task_id=ids[0],
                                                 parent_task_id="task",
                                                 description="[implementation] Title: Check the report\n\nVerify the file."),
                                 names)
                for task_id, worker, result in zip(ids, names, [receipt, results[1]]):
                    for stage in ("assigned", "started", "completed"):
                        session.progress(SimpleNamespace(event_type=f"task_{stage}", task_id=task_id,
                                                         worker_id=worker, result_summary=result), names)
                content = "\n\n\n\n".join(f"【{task_id}】\n{result}" for task_id, result in zip(ids, results))
                return ChatReply("planner", "group", content, True, "task", subtasks=[
                    {"id": task_id, "worker": role, "state": "DONE"}
                    for task_id, role in zip(ids, names.values())
                ])

        yield Router()

    session = TaskSession(router_context, {"coder": "Coder", "filer": "Filer"}, tmp_path)
    try:
        session.submit("# 任务\n\n<script>alert(1)</script>\n[链接](javascript:alert(1))", None)
        messages = wait_for(session, lambda state: state["phase"] == "done")["messages"]
        assert [message["sender"] for message in messages] == [
            "human", "planner", "planner", "coder", "coder", "planner", "filer", "filer", "planner",
        ]
        assert "<h1>任务</h1>" in messages[0]["html"]
        assert "<script>" not in messages[0]["html"]
        assert 'href="javascript:' not in messages[0]["html"]
        assert "<strong>Coder</strong>" in messages[2]["html"]
        assert "<h2>Tests</h2>" in messages[4]["html"]
        assert "<li>3 通过</li>" in messages[4]["html"]
        assert messages[4]["task_id"] == "task.1"
        assert messages[4]["receipt"]["tests"] == {"ok": True, "passed": 3, "failed": 0}
        assert messages[4]["receipt"]["artifacts"] == [{"path": "report.md"}]
        assert "<strong>报告</strong>" in messages[7]["html"]
        assert "2 项子任务" in messages[-1]["content"]
        assert messages[-1]["subtasks"][0]["description"] == "[implementation] Title: Check the report\n\nVerify the file."
    finally:
        session.close()
