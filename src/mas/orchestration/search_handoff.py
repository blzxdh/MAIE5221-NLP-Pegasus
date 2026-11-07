"""The narrow Agent1 -> Agent2 delegation contract.

Workforce already registers Searcher through BUILDERS; structured Planner callers
can use this function without creating another planner or changing other workers.
"""
from collections.abc import Mapping


SEARCH_TASK_TYPES = frozenset({"web_search", "search", "research", "find"})


def dispatch_search_task(task, searcher) -> dict:
    """Delegate a typed search task and return Agent2's complete v1.2 response.

    Accepted fields: type (optional), task_id, query, context, top_k. Unsupported
    task types never invoke the model or network. ResearchAgent validates the
    remaining fields, including unknown keys and input limits.
    """
    from ..agents.searcher import failure_result

    if not isinstance(task, Mapping):
        return searcher.execute_task(task)
    task_type = task.get("type", "web_search")
    if not isinstance(task_type, str) or task_type not in SEARCH_TASK_TYPES:
        return failure_result(task, "UNSUPPORTED_TASK", "Agent2 handles web_search, search, research, or find tasks.")
    return searcher.execute_task({key: value for key, value in task.items() if key != "type"})
