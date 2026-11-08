import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from camel.agents import ChatAgent
from camel.memories import MemoryRecord
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse
from camel.types import OpenAIBackendRole
from pydantic import BaseModel

from mas.core import AgentRuntime
from mas.core.base_agent import MasAgent
from mas.llm import create_model
from mas.memory import MemoryManager
from mas.memory.prune import prune
from mas.memory.reflector import reflect
from mas.memory.schemas import Lesson
from mas.orchestration.planner import PlannerMemoryAgent, build_workforce, run_task
from scripts.smoke_memory import LESSON, MemoryDemoModel, run_demo


def reply(content):
    return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message("reflection", content)],
                             terminated=False, info={})


def test_persisted_failure_lesson_changes_next_instance_tool_execution(tmp_path, monkeypatch):
    def reject_network(*args, **kwargs):
        raise AssertionError("offline demonstration must not use the network")
    monkeypatch.setattr("socket.socket.connect", reject_network)
    result = run_demo(tmp_path)
    assert result["outcomes"] == [False, True] and result["demonstration_passed"]
    memory = MemoryManager("filer", tmp_path / "memory")
    episodes = memory.list_episodes()
    assert episodes[0].actions[0]["ok"] is False
    assert episodes[1].actions[0]["ok"] is True
    lesson = memory.list_lessons()[0]
    assert lesson.content == LESSON and lesson.kind == "failure_avoidance"
    assert lesson.use_count == lesson.success_count == 1
    assert MemoryManager("coder", tmp_path / "memory").recall("quantity_validation") == []


@pytest.mark.parametrize("raw", [
    "not JSON", '{"operations":[{"op":"EXEC","command":"x"}]}',
    '{"operations":[{"op":"ADD","content":"valid"},{"op":"EDIT","lesson_id":"foreign","content":"x"}]}',
    '{"operations":[{"op":"ADD","content":""}]}',
    '{"operations":[{"op":"ADD","content":"x","tags":[123]}]}',
    '{"operations":[],"unexpected":"field"}',
])
def test_bad_reflection_leaves_existing_lessons_intact(tmp_path, monkeypatch, raw):
    memory = MemoryManager("filer", tmp_path)
    memory.add_lesson("original")
    old = (memory.dir / "lessons.json").read_bytes()
    episode = memory.finish_episode(memory.start_episode("task"), False, error="actual failure")
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply(raw))
    with pytest.raises((ValueError, TypeError)):
        memory.reflect(episode, create_model("stub"))
    assert (memory.dir / "lessons.json").read_bytes() == old


def test_unverified_episode_is_not_reflected_or_counted_as_lesson_success(tmp_path, monkeypatch):
    memory = MemoryManager("filer", tmp_path)
    lesson = memory.add_lesson("task")
    episode = memory.finish_episode(memory.start_episode("task"), None, used_lessons=[lesson.lesson_id])
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: pytest.fail("no model call expected"))
    assert reflect(episode, memory.list_lessons(), create_model("stub")) == []
    assert memory.list_lessons()[0].use_count == 0
    assert memory.stats()["success_rate"] == 0


def test_operations_are_validated_as_a_batch_and_cannot_cross_agents(tmp_path):
    a, b = MemoryManager("filer", tmp_path), MemoryManager("coder", tmp_path)
    own, foreign = a.add_lesson("own"), b.add_lesson("foreign")
    with pytest.raises(ValueError):
        a.apply_operations([{"op":"ADD","content":"must not be saved"},
                            {"op":"EDIT","lesson_id":foreign.lesson_id,"content":"bad"}])
    assert [lesson.content for lesson in a.list_lessons()] == ["own"]
    a.apply_operations([{"op":"EDIT","lesson_id":own.lesson_id,"content":"edited"}])
    a.apply_operations([{"op":"AGREE","lesson_id":own.lesson_id}])
    assert a.list_lessons()[0].success_count == 0
    a.apply_operations([{"op":"REMOVE","lesson_id":own.lesson_id}])
    assert a.list_lessons() == [] and b.list_lessons()[0].content == "foreign"


def test_concurrent_instances_do_not_lose_lessons_or_counters(tmp_path):
    def add(index):
        return MemoryManager("filer", tmp_path).add_lesson(f"lesson {index}")
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(add, range(30)))
    memory = MemoryManager("filer", tmp_path)
    assert len(memory.list_lessons()) == 30
    lesson = memory.list_lessons()[0]
    def use(_):
        manager = MemoryManager("filer", tmp_path)
        manager.finish_episode(manager.start_episode("task"), True, used_lessons=[lesson.lesson_id])
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(use, range(20)))
    assert memory.list_lessons()[0].use_count == 20
    assert memory.list_lessons()[0].success_count == 20
    assert len(memory.list_episodes()) == 20


def test_prune_requires_evidence_and_records_removals(tmp_path):
    memory = MemoryManager("filer", tmp_path)
    cold = Lesson("filer", "cold", use_count=0, success_count=0, updated_at=100)
    bad = Lesson("filer", "bad", use_count=8, success_count=0, updated_at=100)
    good = Lesson("filer", "good", use_count=8, success_count=8, updated_at=100)
    memory.save_lessons([cold, bad, good])
    assert [lesson.content for lesson in memory.prune()] == ["bad"]
    assert {lesson.content for lesson in memory.list_lessons()} == {"cold", "good"}
    assert memory.prune() == []
    assert len((memory.dir / "pruned.jsonl").read_text().splitlines()) == 1
    kept, removed = prune([good], max_idle_days=1, now=100+86401)
    assert not kept and removed == [good]


def test_chat_automatically_restores_without_duplicates_or_system_replacement(tmp_path):
    runtime = AgentRuntime("filer", data_root=tmp_path)
    agent = MasAgent(runtime, "original system", model=create_model("stub"))
    agent.step("remember a previous request")
    agent.save_chat()
    saved = runtime.memory.load_chat()
    assert len(saved) == 2 and all(record["role_at_backend"] != "system" for record in saved)
    restored = MasAgent(AgentRuntime("filer", data_root=tmp_path), "current system", model=create_model("stub"))
    messages = [record.memory_record.message.content for record in restored.memory.retrieve()]
    assert "remember a previous request" in messages
    assert "current system" in messages and "original system" not in messages
    restored.load_chat()
    restored.save_chat()
    assert len(restored.runtime.memory.load_chat()) == 2
    restored.step("second request")
    assert len(runtime.memory.load_chat()) == 4


def test_clone_without_memory_appends_new_turn_instead_of_overwriting_old(tmp_path):
    runtime = AgentRuntime("filer", data_root=tmp_path)
    original = MasAgent(runtime, "system", model=create_model("stub"))
    original.step("first")
    original.clone(with_memory=False).step("second")
    user_messages = [record["message"]["content"] for record in runtime.memory.load_chat()
                     if record["role_at_backend"] == "user"]
    assert user_messages == ["first", "second"]


def test_corrupt_or_foreign_chat_is_preserved_and_never_loaded(tmp_path):
    foreign = MemoryRecord(message=BaseMessage.make_user_message("other", "PRIVATE"),
                           role_at_backend=OpenAIBackendRole.USER, agent_id="coder").to_dict()
    runtime = AgentRuntime("filer", data_root=tmp_path)
    runtime.memory.chat_path.write_text(json.dumps(foreign)+"\n")
    original = runtime.memory.chat_path.read_bytes()
    agent = MasAgent(runtime, "current", model=create_model("stub"))
    assert all(record.memory_record.message.content != "PRIVATE" for record in agent.memory.retrieve())
    response = agent.step("task")
    assert "chat_save_failed" in response.info["memory_warnings"]
    assert runtime.memory.chat_path.read_bytes() == original


def test_chat_trims_only_complete_turns_and_separates_namespaces(tmp_path):
    runtime = AgentRuntime("filer", data_root=tmp_path)
    runtime.settings.memory["chat_window"] = 2
    agent = MasAgent(runtime, "system", model=create_model("stub"))
    for i in range(4):
        agent.step(f"request {i}")
    records = runtime.memory.load_chat()
    assert [record["message"]["content"] for record in records if record["role_at_backend"] == "user"] == ["request 2", "request 3"]
    assert records[0]["role_at_backend"] == "user"
    assert runtime.memory.load_chat("different_role") == []


def test_reflection_failure_does_not_change_business_result(monkeypatch):
    runtime = AgentRuntime("filer")
    agent = MasAgent(runtime, "test", model=create_model("stub"), result_validator=lambda response: True,
                     reflection_model=MemoryDemoModel(reflection=True))
    monkeypatch.setattr(runtime.memory, "reflect", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad JSON")))
    response = agent.step("task")
    assert response.info["task_outcome"]["success"] is True
    assert response.info["memory_warnings"] == ["reflection_failed"]
    assert runtime.memory.list_episodes()[0].success is True


def test_planner_final_instances_keep_hooks_and_task_context(monkeypatch):
    runtime = AgentRuntime("filer")
    worker = MasAgent(runtime, "test", model=create_model("stub"))
    wf = build_workforce({"filer": worker}, model=create_model("stub"))
    assert isinstance(wf.coordinator_agent, PlannerMemoryAgent)
    assert isinstance(wf.task_agent, PlannerMemoryAgent)
    assert wf.coordinator_agent.runtime is wf.task_agent.runtime
    assert wf.coordinator_agent.chat_key != wf.task_agent.chat_key
    assert worker.enforce_worker_result
    def fail(task):
        assert wf.coordinator_agent.current_task_id == "top-task"
        raise RuntimeError("workflow stopped")
    monkeypatch.setattr(wf, "process_task", fail)
    with pytest.raises(RuntimeError):
        run_task(wf, "task", "top-task")
    assert wf.coordinator_agent.current_task_id is None


def test_planner_schema_validation_is_phase_evidence_not_final_completion(monkeypatch):
    class Plan(BaseModel):
        worker: str
    agent = PlannerMemoryAgent(AgentRuntime("planner"), "planner", model=create_model("stub"))
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply('{"worker":"filer"}'))
    result = agent.step("make plan", response_format=Plan)
    assert result.info["task_outcome"]["success"] is True
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply('{"worker":null}'))
    result = agent.step("make plan", response_format=Plan)
    assert result.info["task_outcome"]["success"] is False


def test_automatic_prune_after_a_verified_failure(monkeypatch):
    runtime = AgentRuntime("filer")
    lesson = Lesson("filer", "task", use_count=4, success_count=0)
    runtime.memory.save_lessons([lesson])
    agent = MasAgent(runtime, "system", model=create_model("stub"))
    failing = ChatAgentResponse(msgs=[BaseMessage.make_assistant_message("test", "failed")],
                                terminated=False, info={"tool_calls": [{
                                    "tool_name":"operation", "args":{}, "result":{"ok":False,"error":"failed"}}]})
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: failing)
    agent.step("task")
    assert runtime.memory.list_lessons() == []
    decision = json.loads((runtime.memory.dir / "pruned.jsonl").read_text())
    assert decision["lesson"]["use_count"] == 5


def test_failed_turn_restores_current_system_and_does_not_persist_partial_chat(monkeypatch):
    agent = MasAgent(AgentRuntime("filer"), "authoritative current system", model=create_model("stub"))
    agent.step("completed request")
    saved = agent.runtime.memory.chat_path.read_bytes()
    before = [item.memory_record.message.content for item in agent.memory.retrieve()]
    def fail(self, *args, **kwargs):
        self.memory.write_record(MemoryRecord(
            message=BaseMessage.make_user_message("user", "unfinished request"),
            role_at_backend=OpenAIBackendRole.USER, agent_id=self.agent_id))
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(ChatAgent, "step", fail)
    with pytest.raises(RuntimeError):
        agent.step("unfinished request")
    assert agent.runtime.memory.chat_path.read_bytes() == saved
    assert [item.memory_record.message.content for item in agent.memory.retrieve()] == before
    assert agent.runtime.memory.list_episodes()[-1].success is False


def test_planner_prompt_schema_path_also_records_verified_phase(monkeypatch):
    from camel.societies.workforce.structured_output_handler import StructuredOutputHandler
    from camel.societies.workforce.utils import TaskAssignResult
    runtime = AgentRuntime("planner")
    agent = PlannerMemoryAgent(runtime, "planner", model=create_model("stub"),
                               reflection_model=MemoryDemoModel(reflection=True))
    reflected = []
    def reflect_phase(episode, model=None):
        assert episode.success is True
        reflected.append(episode.episode_id)
        return []
    monkeypatch.setattr(runtime.memory, "reflect", reflect_phase)
    content = '{"assignments":[{"task_id":"s1","assignee_id":"worker-1","dependencies":[]}]}'
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply(content))
    prompt = StructuredOutputHandler().generate_structured_prompt("assign task", TaskAssignResult)
    result = agent.step(prompt)
    assert result.info["task_outcome"]["success"] is True and reflected
    monkeypatch.setattr(ChatAgent, "step", lambda *a, **k: reply('{"assignments":[]}'))
    assert agent.step(prompt).info["task_outcome"]["success"] is False


def test_clone_with_memory_keeps_system_policy_and_save_is_idempotent():
    agent = MasAgent(AgentRuntime("filer"), "retain this policy", model=create_model("stub"))
    agent.step("first request")
    clone = agent.clone(with_memory=True)
    assert clone.system_message.content == "retain this policy"
    clone.save_chat()
    assert len(agent.runtime.memory.load_chat()) == 2
    clone.reset()
    assert [record.memory_record.message.content for record in clone.memory.retrieve()] == ["retain this policy"]


def test_corrupt_lesson_cache_does_not_overwrite_evidence_or_block_business():
    runtime = AgentRuntime("filer")
    path = runtime.memory.dir / "lessons.json"
    path.write_text('{broken')
    runtime.workspace.write_text("proof.md", "verified artifact")
    agent = MasAgent(runtime, "test", model=create_model("stub"),
                     result_validator=lambda response: runtime.workspace.read_text("proof.md") == "verified artifact")
    response = agent.step("verify artifact")
    assert response.info["task_outcome"]["success"] is True
    assert "lesson_recall_failed" in response.info["memory_warnings"]
    assert path.read_text() == '{broken'
