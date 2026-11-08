"""公共工具结果与脱敏。ok=None 表示尚无客观证据，不能计入成功。"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from typing import Any

SECRET_KEYS = ("GITHUB_TOKEN", "DEEPSEEK_API_KEY", "HKGAI_API_KEY", "GITHUB_ACCESS_TOKEN")


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): ("[REDACTED]" if str(key).upper() in SECRET_KEYS
                           or str(key).lower() in {"authorization", "password", "api_key", "token"}
                           else redact(item)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value
    for key in SECRET_KEYS:
        secret = os.getenv(key)
        if secret:
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"https://[^/\s@]+@", "https://[REDACTED]@", value)
    value = re.sub(r"(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,})", "[REDACTED]", value)
    return value


@dataclass
class ToolResult:
    ok: bool | None = None
    output: Any = None
    error: str | None = None
    exit_code: int | None = None
    timed_out: bool = False

    def to_dict(self) -> dict:
        return redact(asdict(self))

    @classmethod
    def from_value(cls, value: Any) -> ToolResult:
        if isinstance(value, cls):
            return cls.from_value(value.to_dict())
        if hasattr(value, "exit_code") and hasattr(value, "timed_out"):
            return cls.from_value({"exit_code": value.exit_code, "timed_out": value.timed_out,
                                   "output": getattr(value, "stdout", ""),
                                   "error": getattr(value, "stderr", "") if not value.ok else None})
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, (dict, list)):
                return cls.from_value(parsed)
            if value.lstrip().upper().startswith(("ERROR:", "ERROR ", "TRACEBACK ")):
                return cls(False, redact(value), redact(value[:2000]))
            code = re.search(r"(?:^|\n)exit_code=(-?\d+)\b", value)
            if code:
                return cls.from_value({"exit_code": int(code[1]), "output": value})
            return cls(output=redact(value))
        if isinstance(value, list):
            children = [cls.from_value(item) for item in value]
            errors = [child.error for child in children if child.ok is False]
            ok = False if errors else (True if children and all(c.ok is True for c in children) else None)
            return cls(ok, redact(value), "; ".join(str(error) for error in errors) or None)
        if isinstance(value, dict):
            code = value.get("exit_code")
            code = code if isinstance(code, int) and not isinstance(code, bool) else None
            timed_out = value.get("timed_out") is True
            error = value.get("error")
            ok = value.get("ok") if isinstance(value.get("ok"), bool) else None
            if timed_out or (code is not None and code != 0) or error or ok is False:
                ok = False
                error = str(error or ("timeout" if timed_out else f"exit_code={code}" if code is not None else "tool failed"))
            elif code == 0:
                ok = True
            return cls(ok, redact(value.get("output", value)), redact(error) if error else None, code, timed_out)
        return cls(output=redact(value))
