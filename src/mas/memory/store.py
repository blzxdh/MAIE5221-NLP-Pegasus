"""本地 JSON 存储。

负责人：A    类别：[改CAMEL]
参考：CAMEL camel/storages/key_value_storages/json.py 的 JsonStorage
      （同样是一行一条 JSON、open("a") 追加写入）
我们的改动：
    - 加线程锁（Workforce 会并发运行多个 worker）
    - 读取时跳过损坏的行，而不是整体报错
    - 新增 JsonDocStore：整文件写入时先写临时文件再 os.replace，崩溃也不会写坏
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_locks: dict[str, Any] = {}
_locks_guard = threading.Lock()


def _lock_for(path: Path):
    key = str(path.resolve())
    with _locks_guard:
        return _locks.setdefault(key, threading.RLock())


class JsonlStore:
    """追加写入的 JSONL 文件（用于 episodes.jsonl / events.jsonl）。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _lock_for(self.path)

    def append(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def read_all(self, *, strict: bool = False) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out: list[dict[str, Any]] = []
        with self._lock, self.path.open(encoding="utf-8") as f:
            for no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    if strict:
                        raise ValueError("JSONL 文件包含损坏的记录") from None
                    log.warning("跳过损坏的记录 %s:%d", self.path, no)
        return out

    def filter(self, **equals: Any) -> list[dict[str, Any]]:
        return [r for r in self.read_all() if all(r.get(k) == v for k, v in equals.items())]

    def replace(self, records: list[dict[str, Any]]) -> None:
        with self._lock:
            fd, temporary = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    for record in records:
                        stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                os.replace(temporary, self.path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise


class JsonDocStore:
    """整文件读写的 JSON 文档（用于 lessons.json），原子替换。"""

    def __init__(self, path: Path, default: Any):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.default = default
        self._lock = _lock_for(self.path)

    def load(self) -> Any:
        with self._lock:
            if not self.path.exists():
                return json.loads(json.dumps(self.default))  # 深拷贝默认值
            return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, data: Any) -> None:
        with self._lock:
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise

    def update(self, transform) -> Any:
        """同一进程内所有实例按文件共享读改写锁，避免并发 clone 丢失更新。"""
        with self._lock:
            updated = transform(self.load())
            self.save(updated)
            return updated
