"""Validate the JSON task received from an orchestrator."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SearchRequest:
    query: str
    task_id: str = ""
    context: str = ""
    top_k: int = 5

    @classmethod
    def from_mapping(cls, task: Mapping[str, Any]) -> "SearchRequest":
        if not isinstance(task, Mapping):
            raise ValueError("Task must be a JSON object.")
        if set(task) - {"task_id", "query", "context", "top_k"}:
            raise ValueError("Task contains unsupported fields.")
        query = task.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ValueError("query must be a non-empty string of at most 500 characters.")
        task_id = task.get("task_id", "")
        if not isinstance(task_id, str) or len(task_id) > 200:
            raise ValueError("task_id must be a string of at most 200 characters.")
        context = task.get("context", "")
        if not isinstance(context, str) or len(context) > 10000:
            raise ValueError("context must be a string of at most 10000 characters.")
        top_k = task.get("top_k", 5)
        if type(top_k) is not int or not 1 <= top_k <= 20:
            raise ValueError("top_k must be an integer from 1 to 20.")
        return cls(query.strip(), task_id, context, top_k)
