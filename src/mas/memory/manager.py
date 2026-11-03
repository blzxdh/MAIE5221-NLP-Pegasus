"""MemoryManager：一个 agent 的全部记忆入口。

负责人：A    类别：[自研]
目录（每个 agent 独立，互不可见）：
    data/memory/<agent_id>/chat.jsonl       对话记忆（CAMEL ChatAgent.save_memory 写入）
    data/memory/<agent_id>/episodes.jsonl   任务经历（只追加）
    data/memory/<agent_id>/lessons.json     经验库（原子写入）
注意：CAMEL 读取记忆时不按 agent_id 过滤，隔离完全依赖"每个 agent 一个目录"。
"""
from __future__ import annotations

import time
from pathlib import Path

from . import recall as _recall
from . import reflector as _reflector
from .schemas import Episode, Lesson
from .store import JsonDocStore, JsonlStore


class MemoryManager:
    def __init__(self, agent_id: str, memory_root: Path):
        self.agent_id = agent_id
        self.dir = Path(memory_root) / agent_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.chat_path = self.dir / "chat.jsonl"
        self.episodes = JsonlStore(self.dir / "episodes.jsonl")
        self._lessons = JsonDocStore(self.dir / "lessons.json", default=[])

    # ---------- 经历 ----------
    def start_episode(self, task: str, task_id: str | None = None,
                      parent_id: str | None = None) -> Episode:
        return Episode(agent_id=self.agent_id, task=task, task_id=task_id, parent_id=parent_id)

    def finish_episode(self, ep: Episode, success: bool, result: str | None = None,
                       error: str | None = None, used_lessons: list[str] | None = None) -> Episode:
        ep.success = success
        ep.result = (result or "")[:2000] or None
        ep.error = error
        ep.ended_at = time.time()
        ep.duration_s = round(ep.ended_at - ep.started_at, 3)
        if used_lessons is not None:
            ep.used_lessons = list(used_lessons)
        self.episodes.append(ep.to_dict())
        self._update_lesson_counters(ep.used_lessons, success)
        return ep

    def list_episodes(self) -> list[Episode]:
        return [Episode.from_dict(d) for d in self.episodes.read_all()]

    # ---------- 经验 ----------
    def list_lessons(self) -> list[Lesson]:
        return [Lesson.from_dict(d) for d in self._lessons.load()]

    def save_lessons(self, lessons: list[Lesson]) -> None:
        self._lessons.save([les.to_dict() for les in lessons])

    def add_lesson(self, content: str, tags: list[str] | None = None,
                   kind: str = "success_pattern", source_episode: str | None = None) -> Lesson:
        les = Lesson(agent_id=self.agent_id, content=content, tags=tags or [],
                     kind=kind, source_episode=source_episode)
        self.save_lessons(self.list_lessons() + [les])
        return les

    def recall(self, task: str, k: int = 3) -> list[Lesson]:
        return _recall.rank_lessons(task, self.list_lessons(), k)

    @staticmethod
    def format_lessons(lessons: list[Lesson]) -> str:
        return _recall.format_lessons(lessons)

    def reflect(self, ep: Episode, model=None) -> list[dict]:
        ops = _reflector.reflect(ep, self.list_lessons(), model)
        self.apply_operations(ops, source_episode=ep.episode_id)
        return ops

    def apply_operations(self, ops: list[dict], source_episode: str | None = None) -> None:
        """执行 ExpeL 风格的经验库操作。"""
        if not ops:
            return
        lessons = {les.lesson_id: les for les in self.list_lessons()}
        now = time.time()
        for op in ops:
            kind = op.get("op")
            if kind == "ADD":
                les = Lesson(agent_id=self.agent_id, content=op["content"], tags=op.get("tags", []),
                             kind=op.get("kind", "success_pattern"), source_episode=source_episode)
                lessons[les.lesson_id] = les
            elif kind == "EDIT" and op.get("lesson_id") in lessons:
                lessons[op["lesson_id"]].content = op["content"]
                lessons[op["lesson_id"]].updated_at = now
            elif kind == "AGREE" and op.get("lesson_id") in lessons:
                lessons[op["lesson_id"]].updated_at = now
                # TODO(A)：AGREE 是否计入 success_count？在设计文档中定下规则
            elif kind == "REMOVE":
                lessons.pop(op.get("lesson_id"), None)
        self.save_lessons(list(lessons.values()))

    def _update_lesson_counters(self, lesson_ids: list[str], success: bool) -> None:
        if not lesson_ids:
            return
        lessons = self.list_lessons()
        ids = set(lesson_ids)
        for les in lessons:
            if les.lesson_id in ids:
                les.use_count += 1
                les.success_count += int(success)
                les.updated_at = time.time()
        self.save_lessons(lessons)

    # ---------- 统计 ----------
    def stats(self) -> dict:
        eps = [e for e in self.list_episodes() if e.success is not None]
        n = len(eps)
        return {
            "agent_id": self.agent_id,
            "episodes": n,
            "success_rate": round(sum(e.success for e in eps) / n, 4) if n else None,
            "avg_duration_s": round(sum(e.duration_s or 0 for e in eps) / n, 3) if n else None,
            "lessons": len(self.list_lessons()),
        }
