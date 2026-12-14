"""Local task-console conversations, including logs from older versions."""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from hashlib import sha256
from threading import Lock

from .config import AgentConfig, Settings
from .memory.store import JsonDocStore, JsonlStore
from .results import redact
from .web_ui import TaskSession, demo_router, live_router

_SESSION_ID = re.compile(r"(?:session|demo)-[0-9a-f]{10}")
_AGENT_ID = re.compile(r"[a-z][a-z0-9_-]{0,39}")
log = logging.getLogger(__name__)


def _title(message):
    text = " ".join(message.split())
    return text if len(text) <= 48 else text[:47] + "…"


def _legacy_messages(root):
    return [
        row for row in JsonlStore(root / "chat" / "chat.jsonl").read_all()
        if isinstance(row, dict) and all(isinstance(row.get(key), str) for key in ("sender", "channel", "content"))
    ]


class ConversationManager:
    def __init__(self, data_root, profile):
        self.data_root = data_root
        self.root = data_root / "ui"
        self.profile = profile
        self._profile_id = sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
        self._lock = Lock()
        self._sessions = {}
        self._entries = {}
        self._selection = JsonDocStore(self.root / "last_conversation.json", None)
        for root in self.root.iterdir():
            if _SESSION_ID.fullmatch(root.name) and root.is_dir() and not root.is_symlink():
                entry = self._read_entry(root)
                if entry is not None:
                    self._entries[root.name] = entry
        try:
            saved_selection = self._selection.load()
        except (OSError, ValueError):
            saved_selection = None
        self._active = (saved_selection.get("id")
                        if isinstance(saved_selection, dict) and saved_selection.get("profile") == self._profile_id
                        else None)
        if not isinstance(self._active, str) or self._active not in self._entries:
            newest = next((entry["id"] for entry in self._ordered() if entry["profile"] == self.profile), None)
            if newest is None:
                self.create()
            else:
                self._select(newest)

    @staticmethod
    def _read_entry(root):
        try:
            entry = JsonDocStore(root / "conversation.json", None).load()
            if entry is not None:
                if (isinstance(entry, dict) and entry.get("id") == root.name and "title" in entry
                        and isinstance(entry["title"], (str, type(None)))
                        and type(entry.get("updated_at")) in (int, float)
                        and "profile" in entry and isinstance(entry["profile"], (dict, type(None)))):
                    return entry
                raise ValueError("会话信息格式错误")
            chat = root / "chat" / "chat.jsonl"
            if not chat.is_file():
                return None
            messages = _legacy_messages(root)
            if not messages:
                return None
            first = next((row["content"] for row in messages if row["sender"] == "human"), "历史会话")
            return {"id": root.name, "title": _title(redact(first)), "updated_at": chat.stat().st_mtime,
                    "profile": None}
        except (OSError, ValueError):
            log.warning("无法读取会话 %s", root.name)
            return None

    def _ordered(self):
        return sorted(self._entries.values(), key=lambda entry: entry["updated_at"], reverse=True)

    def _entry(self, key):
        if not isinstance(key, str) or key not in self._entries:
            raise ValueError("该会话不存在。")
        return self._entries[key]

    def _select(self, key):
        self._selection.save({"id": key, "profile": self._profile_id})
        self._active = key

    def _save_entry(self, entry):
        key = entry["id"]
        JsonDocStore(self.root / key / "conversation.json", None).save(entry)
        self._entries[key] = entry

    def create(self):
        with self._lock:
            key = f"{'demo' if self.profile['demo'] else 'session'}-{uuid.uuid4().hex[:10]}"
            self._save_entry({"id": key, "title": None, "updated_at": time.time(), "profile": self.profile})
            self._select(key)
            return key

    def select(self, key):
        with self._lock:
            self._entry(key)
            self._select(key)

    def rename(self, key, title):
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 80:
            raise ValueError("会话名称需为 1 至 80 个字符。")
        with self._lock:
            self._save_entry(dict(self._entry(key), title=redact(title.strip())))

    def note_message(self, key, message):
        with self._lock:
            entry = self._entry(key)
            try:
                self._save_entry(dict(entry, title=entry["title"] or _title(redact(message)),
                                      updated_at=time.time()))
            except OSError:
                log.warning("无法更新会话名称 %s", key)

    def session(self, key=None):
        with self._lock:
            key = self._active if key is None else key
            entry = self._entry(key)
            if key not in self._sessions:
                self._sessions[key] = self._open_session(entry)
            return key, self._sessions[key]

    def status(self, key=None, since=0):
        key, session = self.session(key)
        state = session.status(since)
        with self._lock:
            return dict(state, conversation_id=key, conversations=[
                {"id": entry["id"], "title": entry["title"] or "新会话", "updated_at": entry["updated_at"],
                 "demo": (entry["profile"] or {}).get("demo", entry["id"].startswith("demo-")),
                 "legacy": entry["profile"] is None}
                for entry in self._ordered()
            ])

    def _open_session(self, entry):
        key, profile = entry["id"], entry["profile"]
        root = self.root / key
        if profile is None:
            return self._open_legacy(root)

        if profile["demo"]:
            router = demo_router
        else:
            raw = profile["settings"]
            settings = Settings({key: AgentConfig(**agent) for key, agent in raw["agents"].items()},
                                raw["sandbox"], raw["memory"])

            def router(current_session):
                return live_router(current_session, settings)

        return TaskSession(router, profile["roles"], root, demo=profile["demo"], provider=profile["provider"],
                           planner=profile["planner"], search_provider=profile["search_provider"],
                           export_dir=self.data_root / "exports" / key, persistent=True)

    @staticmethod
    def _open_legacy(root):
        messages = _legacy_messages(root)
        agents = {
            path.name: path.name.replace("_", " ").title()
            for path in (root / "workspaces").glob("*") if path.is_dir() and _AGENT_ID.fullmatch(path.name)
        }
        session = TaskSession(None, agents, root, read_only=True)
        reply = next((row for row in reversed(messages) if row["sender"] != "human"), {})
        success = reply.get("success")
        phase = "done" if success is True else "failed" if success is False else "unverified"
        if messages and messages[-1]["sender"] == "human":
            phase = "interrupted"
        elif reply.get("status") == "partial":
            phase = "partial"
        session._restore({
            "messages": [{key: row[key] for key in ("sender", "channel", "content", "task_id", "success", "subtasks")
                          if key in row} for row in messages],
            "tasks": reply.get("subtasks", []), "phase": phase, "target": None,
            "elapsed": reply.get("duration_s", 0), "round": 0,
            "files": {key: {"agent": agent, "path": path.as_posix(), "round": None, "task_id": None}
                      for key, (agent, path, _) in session._find_files().items()},
        })
        return session

    def close(self):
        for session in self._sessions.values():
            session.close()
