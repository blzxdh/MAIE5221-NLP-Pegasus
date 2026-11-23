"""Validate and complete Planner assignments before dispatch."""
from __future__ import annotations

import re
from graphlib import CycleError, TopologicalSorter
from pathlib import PurePosixPath

from camel.societies.workforce.utils import TaskAssignment
from camel.tasks.task import TaskState

from .acceptance import file_names, implementation_task, requested_outputs

_QA = re.compile(r'^\s*\[verification\]|\b(?:run|execute)\s+(?:the\s+)?(?:pytest|tests|test suite)\b|运行.{0,12}(?:pytest|测试)', re.I)
_GIT = re.compile(r'\bgit\s+(?:init|add|commit|push|clone)\b', re.I)
_SEARCH = re.compile(r'\b(?:search the web|web search|fetch the (?:web )?page)\b|网页检索|联网搜索', re.I)
_CODE_LABEL = re.compile(r'^\s*\[(implementation|verification|release)\]', re.I)
_RESEARCH_STAGES = ('research', 'assessment', 'delivery')
_RESEARCH_LABEL = re.compile(r'^\s*\[(research|assessment|delivery)\]', re.IGNORECASE)
_NEWS_ROLES = (
    re.compile(r'\breporter\b|记者', re.I),
    re.compile(r'\bfact[-_ ]checker\b|事实核查员', re.I),
    re.compile(r'\beditor\b|^编辑$', re.I),
)


class InvalidPlan(ValueError):
    pass


def _allowed_kinds(task, outputs):
    if implementation_task(task.content) or _QA.search(task.content) or _GIT.search(task.content):
        return {'coder'}
    if outputs:
        return {'coder', 'filer'} if all(PurePosixPath(p).suffix.lower() in {'.md', '.txt'}
                                         for p in outputs) else {'coder'}
    if _SEARCH.search(task.content):
        return {'searcher'}
    return {'coder', 'filer', 'searcher'}


def _stage(task, config):
    code = _CODE_LABEL.match(task.content)
    if code:
        return 'code', ('implementation', 'verification', 'release').index(code[1].lower())
    stage = getattr(config, 'workflow_stage', None)
    if stage:
        return 'research', _RESEARCH_STAGES.index(stage)
    for index, role in enumerate(_NEWS_ROLES):
        if role.search(config.role):
            return 'news', index
    return None


def validate_plan(tasks, proposed, runtimes, existing):
    """Use only registered roles and valid, acyclic task dependencies."""
    by_id = {task.id: task for task in tasks}
    known = {task.id: task for task in existing if task.state != TaskState.FAILED}
    known.update(by_id)
    suggestions = {}
    for row in proposed:
        if row.task_id not in by_id or row.task_id in suggestions:
            raise InvalidPlan(f'无效或重复的分派任务 ID：{row.task_id}')
        suggestions[row.task_id] = row

    chosen, edges, stages = {}, {}, {}
    outputs = {task.id: requested_outputs(task.content) for task in known.values()}
    for task_id, task in by_id.items():
        row = suggestions.get(task_id)
        allowed = _allowed_kinds(task, outputs[task_id])
        candidates = {key: rt.config for key, rt in runtimes.items() if rt.config.kind in allowed}
        label = _RESEARCH_LABEL.match(task.content)
        if label and any(getattr(rt.config, 'workflow_stage', None) for rt in runtimes.values()):
            candidates = {key: cfg for key, cfg in candidates.items()
                          if getattr(cfg, 'workflow_stage', None) == label[1].lower()}
        assignee = row.assignee_id if row else None
        if assignee not in candidates:
            aliases = [key for key in candidates if runtimes[key].agent_id == assignee]
            if len(aliases) == 1:
                assignee = aliases[0]
            elif len(candidates) == 1:
                assignee = next(iter(candidates))
            else:
                raise InvalidPlan(f'子任务 {task_id} 缺少合适的已配置角色，所需能力：{"/".join(sorted(allowed))}')
        chosen[task_id] = assignee
        stages[task_id] = _stage(task, candidates[assignee])
        edges[task_id] = dict.fromkeys([*(d.id for d in task.dependencies), *(row.dependencies if row else [])])
        invalid = (edges[task_id].keys() - known.keys()) | ({task_id} & edges[task_id].keys())
        if invalid:
            raise InvalidPlan(f'子任务 {task_id} 包含无效依赖：{", ".join(sorted(invalid))}')

    for task_id in known.keys() - by_id.keys():
        task = known[task_id]
        runtime = runtimes.get(task.assigned_worker_id)
        if runtime:
            stages[task_id] = _stage(task, runtime.config)

    for task_id, task in by_id.items():
        for path in set(file_names(task.content)) - outputs[task_id]:
            producers = [other for other, paths in outputs.items() if other != task_id and path in paths]
            if len(producers) == 1:
                edges[task_id][producers[0]] = None
        stage = stages[task_id]
        if stage is not None:
            family, rank = stage
            upstream = {other: position[1] for other, position in stages.items()
                        if position is not None and position[0] == family and position[1] < rank
                        and getattr(known[other].parent, 'id', None) == getattr(task.parent, 'id', None)}
            if upstream:
                nearest = max(upstream.values())
                edges[task_id].update(dict.fromkeys(other for other, level in upstream.items() if level == nearest))

    graph = {task_id: {d.id for d in task.dependencies} & known.keys() for task_id, task in known.items()}
    graph.update({task_id: paths.keys() for task_id, paths in edges.items()})
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise InvalidPlan('子任务依赖形成循环：' + ' → '.join(exc.args[1])) from exc

    assignments = []
    for task_id, task in by_id.items():
        dependencies = list(edges[task_id])
        task.dependencies = [known[dep_id] for dep_id in dependencies]
        assignments.append(TaskAssignment(task_id=task_id, assignee_id=chosen[task_id], dependencies=dependencies))
    return assignments
