"""每个 agent 独立的对话、经历和经验；线程内事务与原子文件替换。"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ..results import redact
from . import prune as _prune
from . import recall as _recall
from . import reflector as _reflector
from .schemas import Episode, Lesson
from .store import JsonDocStore, JsonlStore, _lock_for


class MemoryManager:
    def __init__(self, agent_id: str, memory_root: Path):
        self.agent_id = agent_id
        self.dir = Path(memory_root) / agent_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.chat_path = self.dir / "chat.jsonl"
        self.episodes = JsonlStore(self.dir / "episodes.jsonl")
        self._lessons = JsonDocStore(self.dir / "lessons.json", default=[])
        self._lock = _lock_for(self.dir / ".manager")

    def start_episode(self, task: str, task_id: str | None = None,
                      parent_id: str | None = None) -> Episode:
        return Episode(agent_id=self.agent_id, task=redact(task), task_id=task_id, parent_id=parent_id)

    def finish_episode(self, ep: Episode, success: bool | None, result: str | None = None,
                       error: str | None = None, used_lessons: list[str] | None = None) -> Episode:
        if ep.agent_id != self.agent_id or ep.ended_at is not None:
            raise ValueError("经历属于其他 agent 或已经结束")
        if success is not None and not isinstance(success, bool):
            raise ValueError("success 必须是 bool 或 None")
        with self._lock:
            ep.success = success
            ep.status = "unverified" if success is None else "succeeded" if success else "failed"
            ep.result = redact(str(result or ""))[:2000] or None
            ep.error = redact(error)
            ep.task = redact(ep.task)
            ep.actions = redact(ep.actions)
            ep.ended_at = time.time()
            ep.duration_s = round(ep.ended_at - ep.started_at, 3)
            if used_lessons is not None:
                ep.used_lessons = list(used_lessons)
            self.episodes.append(ep.to_dict())
            if success is not None:
                self._update_lesson_counters(ep.used_lessons, success)
        return ep

    def list_episodes(self) -> list[Episode]:
        episodes = [Episode.from_dict(data) for data in self.episodes.read_all()]
        if any(episode.agent_id != self.agent_id for episode in episodes):
            raise ValueError("经历文件包含其他 agent 的记录")
        return episodes

    def _decode_lessons(self, data) -> list[Lesson]:
        if not isinstance(data, list):
            raise ValueError("经验库必须是列表")
        lessons = [Lesson.from_dict(item) for item in data]
        if any(lesson.agent_id != self.agent_id for lesson in lessons):
            raise ValueError("经验文件包含其他 agent 的记录")
        return lessons

    def list_lessons(self) -> list[Lesson]:
        return self._decode_lessons(self._lessons.load())

    def save_lessons(self, lessons: list[Lesson]) -> None:
        self._decode_lessons([lesson.to_dict() for lesson in lessons])
        self._lessons.save(redact([lesson.to_dict() for lesson in lessons]))

    def add_lesson(self, content: str, tags: list[str] | None = None,
                   kind: str = "success_pattern", source_episode: str | None = None) -> Lesson:
        _reflector.validate_operations([{"op": "ADD", "content": content, "tags": tags or [], "kind": kind}], [])
        lesson = Lesson(agent_id=self.agent_id, content=redact(content), tags=redact(tags or []),
                        kind=kind, source_episode=source_episode)
        def add(data):
            existing = self._decode_lessons(data)
            return [item.to_dict() for item in existing] + [lesson.to_dict()]
        self._lessons.update(add)
        return lesson

    def recall(self, task: str, k: int = 3) -> list[Lesson]:
        return _recall.rank_lessons(task, self.list_lessons(), k)

    @staticmethod
    def format_lessons(lessons: list[Lesson]) -> str:
        return _recall.format_lessons(lessons)

    def reflect(self, ep: Episode, model=None) -> list[dict]:
        if ep.agent_id != self.agent_id:
            raise ValueError("不能反思其他 agent 的经历")
        operations = _reflector.reflect(ep, self.list_lessons(), model)
        self.apply_operations(operations, source_episode=ep.episode_id)
        JsonlStore(self.dir / "reflections.jsonl").append({
            "episode_id": ep.episode_id, "operations": redact(operations), "ts": time.time()})
        return operations

    def apply_operations(self, ops: list[dict], source_episode: str | None = None) -> None:
        def apply(data):
            existing = self._decode_lessons(data)
            validated = _reflector.validate_operations(ops, existing)
            lessons = {lesson.lesson_id: lesson for lesson in existing}
            now = time.time()
            for operation in redact(validated):
                kind = operation["op"]
                if kind == "ADD":
                    duplicate = next((item for item in lessons.values()
                                      if item.content.strip() == operation["content"].strip()), None)
                    if duplicate is not None:
                        duplicate.updated_at = now
                        continue
                    lesson = Lesson(agent_id=self.agent_id, content=operation["content"],
                                    tags=operation.get("tags", []), kind=operation.get("kind", "success_pattern"),
                                    source_episode=source_episode)
                    lessons[lesson.lesson_id] = lesson
                elif kind == "EDIT":
                    lesson = lessons[operation["lesson_id"]]
                    lesson.content, lesson.updated_at = operation["content"], now
                elif kind == "AGREE":
                    # 模型同意不是执行成功，不能提高 success_count。
                    lessons[operation["lesson_id"]].updated_at = now
                elif kind == "REMOVE":
                    del lessons[operation["lesson_id"]]
            return [lesson.to_dict() for lesson in lessons.values()]
        self._lessons.update(apply)

    def _update_lesson_counters(self, lesson_ids: list[str], success: bool) -> None:
        if not lesson_ids:
            return
        def update(data):
            lessons = self._decode_lessons(data)
            for lesson in lessons:
                if lesson.lesson_id in set(lesson_ids):
                    lesson.use_count += 1
                    lesson.success_count += int(success)
                    lesson.updated_at = time.time()
            return [lesson.to_dict() for lesson in lessons]
        self._lessons.update(update)

    def prune(self, **kwargs) -> list[Lesson]:
        removed = []
        def update(data):
            kept, dropped = _prune.prune(self._decode_lessons(data), **kwargs)
            for lesson in dropped:
                JsonlStore(self.dir / "pruned.jsonl").append({
                    "lesson": redact(lesson.to_dict()), "decision": "remove", "ts": time.time()})
            removed.extend(dropped)
            return [lesson.to_dict() for lesson in kept]
        self._lessons.update(update)
        return removed

    def chat_store(self, key: str | None = None) -> JsonlStore:
        if key is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key):
            raise ValueError("无效对话名称")
        return JsonlStore(self.dir / (f"chat-{key}.jsonl" if key else "chat.jsonl"))

    def load_chat(self, key: str | None = None) -> list[dict]:
        store = self.chat_store(key)
        if store.path.exists() and store.path.stat().st_size > 2_000_000:
            raise ValueError("对话文件超过 2MB 限制")
        records = store.read_all(strict=True)
        for record in records:
            if (not isinstance(record, dict) or record.get("agent_id") != self.agent_id
                    or not isinstance(record.get("message"), dict) or not record.get("uuid")):
                raise ValueError("对话记录无效或属于其他 agent")
        # system 消息始终使用当前应用提供的内容，不从历史中恢复。
        return [record for record in records if record.get("role_at_backend") != "system"]

    def save_chat(self, records: list[dict], key: str | None = None, max_turns: int = 20) -> None:
        if max_turns < 1:
            raise ValueError("对话轮数必须大于零")
        store = self.chat_store(key)
        with store._lock:
            saved = self.load_chat(key)
            ids = {record["uuid"] for record in saved}
            for record in redact(records):
                if record.get("agent_id") != self.agent_id:
                    raise ValueError("不能保存其他 agent 的对话")
                if record.get("role_at_backend") != "system" and record["uuid"] not in ids:
                    saved.append(record)
                    ids.add(record["uuid"])
            starts = [index for index, record in enumerate(saved) if record.get("role_at_backend") == "user"]
            if len(starts) > max_turns:
                saved = saved[starts[-max_turns]:]
            while len(json.dumps(saved, ensure_ascii=False, default=str).encode()) > 2_000_000:
                starts = [index for index, record in enumerate(saved) if record.get("role_at_backend") == "user"]
                if len(starts) < 2:
                    raise ValueError("单次对话超过存储限制")
                saved = saved[starts[1]:]
            store.replace(saved)

    def stats(self) -> dict:
        episodes = [episode for episode in self.list_episodes() if episode.ended_at is not None]
        count = len(episodes)
        return {"agent_id": self.agent_id, "episodes": count,
                "verified_episodes": sum(episode.success is not None for episode in episodes),
                "unverified_episodes": sum(episode.success is None for episode in episodes),
                "success_rate": round(sum(episode.success is True for episode in episodes) / count, 4) if count else None,
                "avg_duration_s": round(sum(episode.duration_s or 0 for episode in episodes) / count, 3) if count else None,
                "lessons": len(self.list_lessons())}
