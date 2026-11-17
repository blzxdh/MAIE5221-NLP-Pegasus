"""Bounded public diagnostics, never raw credentials or local paths."""

import math
import re


DIAGNOSTIC_FIELDS = {"backend", "configured_backend", "backend_attempts"}
_NAME = re.compile(r"[a-zA-Z0-9_-]{1,80}\Z")


def safe_error_message(value, fallback="A search candidate could not be retrieved."):
    """Keep useful transport detail while removing common sensitive fields.

    Diagnostics are text, not trusted instructions. Providers should already use
    safe messages; this is a second boundary for injected/custom retrievers.
    """
    if not isinstance(value, str) or not value.strip():
        return fallback
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value[:16000])
    text = "".join(c if c.isprintable() else (" " if c in "\n\r\t" else "") for c in text)
    text = re.sub(r"(?i)\b(?:https?|socks5h?)://[^\s<>\"']+", "[url]", text)
    text = re.sub(r"(?i)\b(?:Bearer|Basic|Token)\s+[^\s,;\"']+", "[credential]", text)
    text = re.sub(
        r"(?i)(?:[\"']?)(?:api[\s_-]*key|access[\s_-]*token|refresh[\s_-]*token|"
        r"authorization|password|secret|token)(?:[\"']?)\s*[:=]\s*"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)", "[credential]", text)
    text = re.sub(r"(?i)\b(?:(?:sk|secret)[_-]|gh[pousr]_|github_pat_)[a-z0-9_-]+", "[credential]", text)
    text = re.sub(r"(?i)(?:[a-z]:[\\/]|\\\\)[^\s\"'<>]+", "[path]", text)
    text = re.sub(r"(?<![\w:])/(?:[^\s/\"'<>]+/)*[^\s\"'<>]+", "[path]", text)
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return text[:500] or fallback


def valid_backend_diagnostics(metadata):
    """Validate optional diagnostics without relaxing unrelated schema fields."""
    for key in ("backend", "configured_backend"):
        if key in metadata and (not isinstance(metadata[key], str) or not _NAME.fullmatch(metadata[key])):
            return False
    if "backend_attempts" not in metadata:
        return True
    rows = metadata["backend_attempts"]
    if not isinstance(rows, list) or len(rows) > 12:
        return False
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"backend", "status", "code", "message", "duration_s"}:
            return False
        if (not isinstance(row["backend"], str) or not _NAME.fullmatch(row["backend"])
                or not isinstance(row["status"], str)
                or row["status"] not in {"success", "no_results", "error"}
                or not isinstance(row["code"], str) or len(row["code"]) > 80
                or row["code"] and not row["code"].isidentifier()
                or not isinstance(row["message"], str) or len(row["message"]) > 1000
                or type(row["duration_s"]) not in (int, float)
                or not math.isfinite(row["duration_s"]) or row["duration_s"] < 0):
            return False
    return True


def public_backend_diagnostics(metadata):
    if not valid_backend_diagnostics(metadata):
        raise ValueError("Invalid backend diagnostics")
    result = {k: metadata[k] for k in ("backend", "configured_backend") if k in metadata}
    if "backend_attempts" in metadata:
        result["backend_attempts"] = [
            {**row, "message": safe_error_message(row["message"], "")}
            for row in metadata["backend_attempts"]]
    return result
