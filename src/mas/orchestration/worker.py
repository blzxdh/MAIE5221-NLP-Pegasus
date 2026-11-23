"""为 CAMEL 实际借出的 worker 实例绑定子任务身份。"""
from __future__ import annotations

import json
import re
from hashlib import sha256
from html import unescape

from camel.societies.workforce import Workforce
from camel.societies.workforce.single_agent_worker import SingleAgentWorker
from camel.societies.workforce.utils import RecoveryStrategy, TaskAnalysisResult, TaskAssignResult
from camel.tasks.task import TaskState

from ..agents.coder_models import CoderTask
from ..core.task_context import TaskIdentity, worker_task
from ..results import redact
from ..tools.coder_support import code_path
from ..tools.file_tools import ALLOWED_DOC_SUFFIXES, HANDOFF_DIR
from .acceptance import current_request, fact_check_task, implementation_task, recent_event_window
from .artifacts import output_records, prior_deliveries, read_verified, result_payload as _result_payload
from .assignments import InvalidPlan, validate_plan

_CHECKER = re.compile(r'\bfact[-_ ]check(?:er|ing)?\b|\bverify\b|核查|核验', re.I)


def _cited_sources(result):
    cited = {citation for row in result['evidence_summary'] if isinstance(row, dict)
             for citation in row.get('citations', [])}
    metadata = result.get('metadata')
    event = metadata.get('verified_event') if isinstance(metadata, dict) else None
    if isinstance(event, dict):
        cited.add(event.get('source_id'))
    return [source for source in result.get('sources', []) if isinstance(source, dict)
            and source.get('source_id') in cited and source.get('url')]


def _accepted_dependencies(dependencies):
    completed, visited = [], set()

    def visit(dep):
        if dep.id in visited or dep.state != TaskState.DONE:
            return
        visited.add(dep.id)
        for upstream in dep.dependencies:
            visit(upstream)
        completed.append(dep)

    for dep in dependencies:
        visit(dep)
    return completed


def _review_scope(completed):
    scope = {}
    for dep in completed:
        info = dep.additional_info or {}
        for task_id in info.get('reviewed_research', []):
            scope.setdefault(task_id, set())
        for task_id, claims in info.get('reviewed_claims', {}).items():
            scope.setdefault(task_id, set()).update(claims)
    return scope


def _evidence_note(dep, payload, limit, reviewed=None):
    metadata = payload.get('metadata')
    event = metadata.get('verified_event') if isinstance(metadata, dict) else None
    lines = [f'Upstream {dep.id}']
    if reviewed is not None:
        lines.append('Remaining reporter leads, not independently confirmed. Do not publish these as facts.')
    elif (dep.additional_info or {}).get('reviewed_research'):
        lines.append('Fact-check findings. Do not infer that unlisted claims were confirmed.')
    if reviewed is None and isinstance(event, dict) and {'title', 'date', 'source_url', 'quote'} <= event.keys():
        date_label = "Verified publication date of the announcement" if event.get('date_basis') == 'publication' else "Verified occurrence"
        dated = (f"{date_label}: {event['title']} | {event['date']} | {event['source_url']}",
                 f"Dated source excerpt: {event['quote']}")
        if sum(len(line) + 1 for line in [*lines, *dated]) <= limit:
            lines.extend(dated)
    sources = {row['source_id']: row.get('final_url') or row['url'] for row in _cited_sources(payload)}
    length = sum(len(line) + 1 for line in lines)
    listed = set()
    for finding in payload['evidence_summary']:
        if not isinstance(finding, dict) or not isinstance(finding.get('statement'), str):
            continue
        if reviewed is not None and finding['statement'] in reviewed:
            continue
        citations = finding.get('citations', [])
        if not citations or not all(source_id in sources for source_id in citations):
            continue
        refs = [f'{dep.id}:{source_id}' for source_id in citations]
        bundle = [f'{ref}: {sources[source_id]}' for ref, source_id in zip(refs, citations) if ref not in listed]
        bundle.append(f"{finding['statement']} [{', '.join(refs)}]")
        size = sum(len(line) + 1 for line in bundle)
        if length + size <= limit:
            lines.extend(bundle)
            listed.update(refs)
            length += size
    return '\n'.join(lines)


def _verified_documents(runtime, payload):
    if runtime is None or not isinstance(payload, dict) or payload.get('success') is not True:
        return
    for record in payload.get('documents') or payload.get('artifacts', []):
        verified = read_verified(runtime, record)
        if verified is not None:
            name, data = verified
            try:
                if not name.lower().endswith(tuple(ALLOWED_DOC_SUFFIXES)):
                    continue
                yield name, data.decode('utf-8')
            except UnicodeError:
                continue


def _document_excerpt(content):
    if len(content) <= 4000:
        return content
    headings = '\n'.join(line for line in content.splitlines() if line.lstrip().startswith('#'))[:800]
    return f'Headings:\n{headings}\n\nOpening excerpt:\n{content[:1800]}\n\nClosing excerpt:\n{content[-1200:]}'


def _html_excerpt(content):
    headings = re.findall(r'<(title|h[1-3])\b[^>]*>(.*?)</\1\s*>', content, flags=re.IGNORECASE | re.DOTALL)
    raw = [' '.join(unescape(re.sub(r'<[^>]+>', '', body)).split()) for _, body in headings[:20]]
    sections = len(re.findall(r'<section\b', content, flags=re.IGNORECASE))
    has_script = bool(re.search(r'<script\b', content, flags=re.IGNORECASE))
    controls = len(re.findall(r'<button\b', content, flags=re.IGNORECASE))
    keys = [key for key in ('ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown', 'Home', 'End') if key in content]
    return (f"HTML headings: {' / '.join(raw)[:1000]}\nSection elements: {sections}. "
            f"Script element present: {has_script}. Button elements: {controls}. "
            f"Keyboard identifiers in the file: {', '.join(keys) or 'none detected'}.")


def dependency_notes(dependencies, budget=6800):
    """Transfer cited findings and artifact paths without carrying entire pages."""
    from .chat import format_result_text

    completed = _accepted_dependencies(dependencies)
    scope = _review_scope(completed)
    notes = []
    gaps = {dep.id: dep for dep in [*dependencies, *(d for sub in completed for d in sub.dependencies)]
            if (dep.additional_info or {}).get('research_gap')}
    if gaps:
        missing = '\n'.join(f"- {dep.content.splitlines()[0][:180]}" for dep in gaps.values())[:800]
        notes.append("Evidence gaps. State these limitations in the output. Do not invent substitute facts.\n" + missing)
    limit = max(0, budget - sum(len(note) for note in notes)) // max(1, len(completed))
    for dep in completed:
        raw = dep.result or ""
        payload = _result_payload(dep)
        if isinstance(payload, dict) and payload.get("evidence_summary"):
            notes.append(_evidence_note(dep, payload, limit, scope.get(dep.id)))
        else:
            notes.append(f"Upstream {dep.id}\n{format_result_text(raw)}"[:limit])
        warning = (dep.additional_info or {}).get('quality_warning')
        if warning:
            notes.append(f"Upstream {dep.id} limitation: {warning[:450]}")
    return notes


class TaskAwareWorker(SingleAgentWorker):
    def _get_dep_tasks_info(self, dependencies):
        return "\n".join(dependency_notes(dependencies))[:7000]

    async def _process_task(self, task, dependencies, stream_callback=None):
        from ..agents.searcher import SearcherAgent, _successful

        parent = current_request(task.parent.content) if task.parent else task.content
        is_research = isinstance(self.worker, SearcherAgent)
        runtimes = getattr(self, "artifact_workers", {}).values()
        uses_web_evidence = (is_research and self.worker.runtime.config.network) or any(
            rt.config.kind == "searcher" and rt.config.network for rt in runtimes
        )
        # Local-material workflows have no web evidence producer. Their editor
        # receives the supplied evidence in the parent task and dependency notes.
        window = recent_event_window(parent) if uses_web_evidence else None
        needs_primary_retry = (
            is_research and self.worker.runtime.config.workflow_stage == 'research' and task.failure_count > 0
        )
        fact_check = is_research and window is None and (fact_check_task(parent) or needs_primary_retry)
        title = task.content.partition('\n')[0]
        checks_evidence = is_research and bool(_CHECKER.search(f'{self.worker.runtime.config.role} {title}'))
        current_ids = {dep.id for dep in _accepted_dependencies(dependencies)}
        dependencies = [*(dep for dep in prior_deliveries.get() if dep.id not in current_ids), *dependencies]
        completed = _accepted_dependencies(dependencies)
        reviewed = _review_scope(completed)
        events = []
        reference_sources = []
        reviewed_research = set()
        if window or fact_check:
            for dep in completed:
                result = _result_payload(dep)
                if _successful(result) and (checks_evidence or dep.id not in reviewed):
                    if fact_check:
                        reference_sources.extend(_cited_sources(result))
                        reviewed_research.add(dep.id)
                        continue
                    event = result['metadata'].get('verified_event')
                    if event and window[0] <= event['date'] <= window[1]:
                        events.append(event)
                        reference_sources.extend(s for s in result['sources'] if s['source_id'] == event['source_id'])
                        reviewed_research.add(dep.id)
        identity = TaskIdentity(task.id, task.parent.id if task.parent else None, task.content,
                                event_window=window, verified_events=tuple(events),
                                reference_sources=tuple(reference_sources), fact_check=fact_check,
                                documents=self._document_inputs(dependencies))
        token = worker_task.set(identity)
        try:
            if getattr(self, "artifact_workers", None) is not None and callable(
                    getattr(self.worker, "aexecute_task", None)):
                return await self._process_coder(task, dependencies)
            if is_research and task.additional_info:
                task.additional_info.pop('research_result', None)
                task.additional_info.pop('reviewed_research', None)
                task.additional_info.pop('reviewed_claims', None)
            state = await super()._process_task(task, dependencies, stream_callback)
            if is_research:
                result = _result_payload(task)
                if _successful(result):
                    # CAMEL scans the entire result for failure wording, including
                    # quotations from the web. The search result has its own validator.
                    if state == TaskState.FAILED:
                        task.additional_info = dict(task.additional_info or {}, research_result=result)
                        task.result = f"Research returned {len(result['evidence_summary'])} validated cited findings."
                    if checks_evidence and reviewed_research:
                        checked = {row['statement'].strip().casefold()
                                   for row in result['evidence_summary']}
                        claims = {dep.id: [row['statement'] for row in _result_payload(dep)['evidence_summary']
                                          if row['statement'].strip().casefold() in checked]
                                  for dep in completed if dep.id in reviewed_research}
                        task.additional_info = dict(task.additional_info or {},
                                                    reviewed_research=sorted(reviewed_research), reviewed_claims=claims)
                    return TaskState.DONE
            return state
        finally:
            worker_task.reset(token)

    def _document_inputs(self, dependencies):
        runtime = getattr(self.worker, 'runtime', None)
        if runtime is None or runtime.config.kind != 'filer':
            return ()
        runtimes = getattr(self, 'artifact_workers', {})
        documents, total = [], 0
        for dep in _accepted_dependencies(dependencies):
            sender = runtimes.get(dep.assigned_worker_id)
            if sender is None or sender is runtime:
                continue
            for name, content in _verified_documents(sender, _result_payload(dep)):
                total += len(content.encode('utf-8'))
                if total > 2_000_000 or len(documents) >= 20:
                    return tuple(documents)
                documents.append((f'{HANDOFF_DIR}/{sender.agent_id}/{dep.id}/{name}', content))
        return tuple(documents)

    def _artifact_inputs(self, dependencies, target):
        candidates = {}
        # A downstream verified revision supersedes an earlier version of the same file.
        for dep in _accepted_dependencies(dependencies):
            source = self.artifact_workers.get(dep.assigned_worker_id)
            manifest = (dep.additional_info or {}).get("code_manifest", {})
            if source is None or source is target:
                continue
            if source.config.kind == 'filer':
                manifest = {record['path']: record for record in output_records(dep)
                            if isinstance(record, dict) and isinstance(record.get('path'), str)}
            for name, file in manifest.items():
                src, _ = code_path(source, name)
                dst, _ = code_path(target, name)
                if dst.exists() and name not in target.imported_artifacts:
                    continue  # A worker's own files take precedence over a handoff.
                if not src.is_file() or src.stat().st_size != file["size"]:
                    continue
                data = src.read_bytes()
                if sha256(data).hexdigest() != file["sha256"]:
                    continue  # Only import the validated snapshot.
                if dst.exists() and sha256(dst.read_bytes()).hexdigest() != target.imported_artifacts[name]:
                    continue
                candidates[name] = data, file["sha256"]
        inputs, total = {}, 0
        for name, (data, digest) in candidates.items():
            if target.imported_artifacts.get(name) == digest and target.workspace.exists(name):
                continue  # Already has the selected revision, even if an earlier dependency differs.
            if len(inputs) >= 120 or total + len(data) > 2_000_000:
                raise ValueError("代码交接超过文件或字节上限")
            inputs[name] = data.decode("utf-8")
            total += len(data)
        return inputs

    async def _process_coder(self, task, dependencies):
        agent = await self._get_worker_agent()
        try:
            prior = (task.additional_info or {}).get("coder_result")
            if prior and prior.get("status") == "needs_input":
                return TaskState.FAILED
            inputs = self._artifact_inputs(dependencies, agent.runtime)
            notes = dependency_notes(dependencies)
            if task.parent and task.parent.content:
                request_text = current_request(task.parent.content, include_clarification=True)
                notes.insert(0, f"Current user requirements:\n{request_text[:3200]}")
            formats = tuple(agent.runtime.config.artifact_formats)
            parent = current_request(task.parent.content) if task.parent else ""
            html_requested = re.search(r"\bHTML\b|网页(?:版)?(?:幻灯片|演示)|浏览器.{0,16}幻灯片|幻灯片",
                                       f"{task.content}\n{parent}", re.IGNORECASE)
            if ".html" in formats and html_requested:
                formats = (".html",)
            else:
                formats = tuple(ext for ext in formats if ext != ".html") or formats
            cfg = agent.runtime.config
            # A QA/release subtask that explicitly promises written evidence must leave it on disk.
            if (not formats and re.search(r'^\s*\[(?:verification|release)\]', task.content, re.I)
                    and re.search(r'\.(?:md|txt)\b|报告|使用说明|launch guide|QA report|README', task.content, re.I)):
                formats = (".md", ".txt")
            require_changes = cfg.require_code_changes or (
                "run_tests" in cfg.required_tools and implementation_task(task.content)
            )
            request = CoderTask(task.content, task_id=task.id, parent_id=task.parent.id if task.parent else None,
                                inputs=inputs, context=notes, auto_verify=True,
                                required_tools=tuple(agent.runtime.config.required_tools),
                                required_artifact_suffixes=formats,
                                require_code_changes=require_changes)
            result = await agent.aexecute_task(request)
            payload = result.to_dict()
            manifest = payload.pop("workspace_files")
            imported = {path: sha256(content.encode('utf-8')).hexdigest() for path, content in inputs.items()}
            payload["artifacts"] = [row for row in payload["artifacts"] if imported.get(row["path"]) != row["sha256"]]
            for path, content in inputs.items():
                target, _ = code_path(agent.runtime, path)
                if target.is_file() and target.read_bytes() == content.encode("utf-8"):
                    agent.runtime.imported_artifacts[path] = sha256(content.encode("utf-8")).hexdigest()
            task.additional_info = dict(task.additional_info or {}, coder_result=payload)
            task.additional_info.pop("code_manifest", None)
            task.additional_info["feature_verified"] = bool(result.success and require_changes)
            if result.success:
                task.additional_info["code_manifest"] = manifest
                payload["handoff_files"] = list(manifest)
            task.result = json.dumps(payload, ensure_ascii=False)
            return TaskState.DONE if result.success else TaskState.FAILED
        except Exception as exc:
            task.additional_info = dict(task.additional_info or {})
            task.additional_info.pop("code_manifest", None)
            task.additional_info.pop("feature_verified", None)
            task.result = json.dumps({"success": False, "error": redact(f"{type(exc).__name__}: {exc}")},
                                     ensure_ascii=False)
            return TaskState.FAILED
        finally:
            await self._return_worker_agent(agent)

    async def _get_worker_agent(self):
        agent = await super()._get_worker_agent()
        identity = worker_task.get()
        if identity is not None:
            agent.current_task_id = identity.task_id
            agent.current_parent_id = identity.parent_id
        return agent

    async def _return_worker_agent(self, agent):
        # 先清理身份再归还池，下一次借用从新任务绑定。
        agent.current_task_id = None
        agent.current_parent_id = None
        await super()._return_worker_agent(agent)


class TaskAwareWorkforce(Workforce):
    def _decompose_task(self, task, stream_callback=None):
        from camel.tasks import Task as CamelTask

        # Reset task_agent so prior turns' quality-review transcripts cannot bloat or corrupt XML decomposition.
        self.task_agent.reset()
        scoped_task = task.model_copy(update={
            'content': task.content + (
                "\n\n[Scope constraint] Decompose strictly according to the user's explicit request. "
                "Do not invent unrequested metrics, fixed source counts, git commits, or extra deliverables."
            )
        })
        subtasks = super()._decompose_task(scoped_task, stream_callback=stream_callback)
        for sub in subtasks:
            sub.parent = task
        task.subtasks = subtasks
        runtimes = getattr(self, 'artifact_workers', {})
        stages = {rt.config.workflow_stage for rt in runtimes.values() if getattr(rt.config, 'workflow_stage', None)}
        if not ({'assessment', 'delivery'} <= stages):
            return subtasks

        def _missing_stages(items):
            text = '\n'.join(sub.content for sub in items)
            present = set(m.lower() for m in re.findall(r'\[(research|assessment|delivery)\]', text, re.I))
            smashed = any(len(re.findall(r'\[(?:research|assessment|delivery)\]', sub.content, re.I)) > 1
                          for sub in items)
            return smashed or not ({'assessment', 'delivery'} <= present)

        if _missing_stages(subtasks):
            # Recover when the LLM omits closing </task> tags or truncates the XML plan.
            fixed = []
            for sub in subtasks:
                chunks = re.split(r'(?=\[(?:research|assessment|delivery)\])', sub.content, flags=re.I)
                chunks = [re.sub(r'</?tasks?>', '', c, flags=re.I).strip() for c in chunks if c.strip()]
                if len(chunks) > 1:
                    for chunk in chunks:
                        fixed.append(CamelTask(content=chunk, id=f"{task.id}.{len(fixed) + 1}", parent=task))
                else:
                    sub.content = re.sub(r'</?tasks?>', '', sub.content, flags=re.I).strip()
                    fixed.append(sub)
            if not _missing_stages(fixed):
                task.subtasks = fixed
                return fixed
            # Still missing assessment or delivery stage: retry decomposition once with strict XML reminder.
            self.task_agent.reset()
            retry_task = task.model_copy(update={
                'content': task.content + (
                    "\n\n[Formatting requirement] Wrap EVERY subtask in explicit <task>...</task> tags "
                    "inside <tasks>...</tasks>. Include [research], [assessment], and [delivery] subtasks."
                )
            })
            retry_subs = super()._decompose_task(retry_task, stream_callback=stream_callback)
            for idx, sub in enumerate(retry_subs, 1):
                sub.id = f"{task.id}.{idx}"
                sub.parent = task
            if not _missing_stages(retry_subs):
                task.subtasks = retry_subs
                return retry_subs
            raise InvalidPlan("任务拆解不完整（缺少评估或最终交付子任务），请重试。")
        return subtasks

    def _is_search_branch(self, task):
        node_id = task.assigned_worker_id or getattr(self, '_assignees', {}).get(task.id)
        runtime = getattr(self, 'artifact_workers', {}).get(node_id)
        return runtime is not None and runtime.config.kind == 'searcher'

    def _can_continue_with_gap(self, task):
        if task.parent is None or not self._is_search_branch(task):
            return False
        request = current_request(task.parent.content)
        if recent_event_window(request) or fact_check_task(request):
            return False
        return any(
            other.id != task.id and self._is_search_branch(other)
            and task.id not in {d.id for d in other.dependencies}
            and other.id not in {d.id for d in task.dependencies}
            for other in task.parent.subtasks
        )

    async def _post_ready_tasks(self):
        from ..agents.searcher import _successful

        completed = {task.id: task for task in self._completed_tasks}
        for task in self._pending_tasks:
            edges = self._task_dependencies.get(task.id, [])
            deps = [completed[dep] for dep in edges if dep in completed]
            if any(dep.state == TaskState.DONE and self._is_search_branch(dep)
                   and _successful(_result_payload(dep)) for dep in deps):
                gaps = {dep.id for dep in deps if (dep.additional_info or {}).get('research_gap')}
                if gaps:
                    # Keep the real task dependency objects for reporting. Relax
                    # dispatch only, and only when a declared input has evidence.
                    self._task_dependencies[task.id] = [dep for dep in edges if dep not in gaps]
        await super()._post_ready_tasks()

    async def _find_assignee(self, tasks):
        runtimes = getattr(self, 'artifact_workers', {})
        if not runtimes:
            return await super()._find_assignee(tasks)
        self.coordinator_agent.reset()
        existing = [*self._completed_tasks, *self._pending_tasks]
        planning_tasks = tasks
        for attempt in range(2):
            proposed = self._call_coordinator_for_assignment(planning_tasks)
            try:
                return TaskAssignResult(assignments=validate_plan(tasks, proposed.assignments, runtimes, existing))
            except InvalidPlan as error:
                if attempt:
                    raise
                self.coordinator_agent.reset()
                planning_tasks = [task.model_copy(update={
                    'additional_info': dict(task.additional_info or {}, assignment_error=str(error)),
                }) for task in tasks]

    async def _handle_failed_task(self, task):
        outcome = (task.additional_info or {}).get('coder_result', {})
        if outcome.get('status') == 'needs_input' and (outcome.get('handoff') or {}).get('target') == 'human':
            await self._mark_task_permanently_failed(task)
            self._stop_requested = True
            return True
        if (task.failure_count + 1 >= self.failure_handling_config.max_retries
                and self._can_continue_with_gap(task)):
            await self._record_research_gap(task)
            return False
        return await super()._handle_failed_task(task)

    async def _record_research_gap(self, task):
        task.additional_info = dict(task.additional_info or {}, research_gap=True)
        task.failure_count = self.failure_handling_config.max_retries
        await self._mark_task_permanently_failed(task)
        await self._post_ready_tasks()

    def _analyze_task(self, task, *, for_failure, error_message=None):
        from ..agents.searcher import _successful, _valid_result

        # Each quality/failure analysis is self-contained; reset prevents cross-subtask context bloat.
        self.task_agent.reset()
        original = task
        result = _result_payload(task)
        if (for_failure and _valid_result(result)
                and any(error['code'] in {'UNVERIFIED_EVENT_DATE', 'NO_PRIMARY_EVIDENCE'} for error in result['errors'])):
            # The research worker already tries alternate leads. Retry the original
            # assignment so the planner cannot turn a rejected lead into a requirement.
            return TaskAnalysisResult(reasoning='Search again using the original evidence requirements.',
                                      recovery_strategy=RecoveryStrategy.RETRY)
        if not for_failure:
            from .chat import format_result_text

            if isinstance(result, dict) and _successful(result):
                # The judge receives the findings and source links. Raw page
                # bodies stay in the original Task for dependency handoffs.
                verified = result['metadata'].get('verified_event')
                evidence = ""
                if verified:
                    date_label = "Announcement publication date" if verified.get('date_basis') == 'publication' else "Occurrence date"
                    evidence = f"{date_label}: {verified['date']} | {verified['source_url']} | {verified['quote']}\n"
                review_content = task.content
                if task.parent and task.parent.content:
                    request = current_request(task.parent.content, include_clarification=True)
                    runtime = getattr(self, 'artifact_workers', {}).get(task.assigned_worker_id)
                    if verified:
                        title = task.content.partition('\n')[0]
                        review_content = (
                            f"{title}\n"
                            "Review this research stage only. Check that the cited evidence covers the user's topic, "
                            "the selected event, and its date. A publication date establishes the public announcement "
                            "only. Check that the announcement itself qualifies under the user's request. "
                            "A dated source excerpt and cited key facts are "
                            "sufficient for a request to choose and investigate one event. Treat source counts, "
                            "candidate comparisons, and direct quotations for every fact as requirements only if "
                            "explicitly requested by the user. Do not require the final article in this stage.\n"
                            f"Original request:\n{request[:3200]}"
                        )
                    elif fact_check_task(request):
                        title = task.content.partition('\n')[0]
                        review_content = (
                            f"{title}\nReview this evidence handoff for the original fact-check. "
                            "Check that the supplied primary-source excerpts support the findings within their scope. "
                            "A study result applies to its sample and tools; official guidance describes that provider's position. "
                            "Accept a well-supported explanation of uncertainty. Require specific products, numeric results, "
                            "disciplinary cases, or counts of sources only if the user asked for them.\n"
                            f"Original request:\n{request[:3200]}"
                        )
                    elif runtime is not None and runtime.config.workflow_stage == 'research':
                        title = task.content.partition('\n')[0]
                        review_content = (
                            f"Research topic: {title}\n"
                            "Assess whether this brief offers usable, cited facts for this topic and the user's goal. "
                            "Check that material claims match the source, asset or currency, and as-of date where relevant. "
                            "Require specific metrics, lookback periods, products, or source institutions only when the "
                            "original user explicitly requires them. For open-ended research, accept a useful brief "
                            "that states important limits. Reject unsupported claims and evidence too thin to inform "
                            "the decision. Assess the recommendation and final deliverable at their own stages.\n"
                            f"Original request:\n{request[:3200]}"
                        )
                    else:
                        review_content += (
                            "\n\nReview the assigned evidence question against the original request. "
                            "A retrieval worker delivers cited facts for its own topic. Assess the decision, "
                            "recommendations, final format and other research topics in their own subtasks. "
                            "Separate gaps that block the user's stated goal from optional details the planner suggested. "
                            "Check dates, units and the connection between each material claim and its cited source. "
                            f"\nOriginal request:\n{request[:3200]}"
                        )
                review_content += (
                    "\nIf the cited evidence is usable and the only issues are optional details or downstream formatting, "
                    "start reasoning with OPTIONAL_GAP: and describe the limitation. Never use this for missing "
                    "required evidence, unsupported material claims, off-topic results, or a user's hard constraint."
                )
                cited = dict(result, sources=_cited_sources(result))
                formatted = format_result_text(json.dumps(cited, ensure_ascii=False))
                task = task.model_copy(update={'content': review_content, 'result': evidence + formatted})
            elif isinstance(result, dict) and result.get('success') and result.get('documents'):
                node = getattr(self, 'artifact_workers', {}).get(task.assigned_worker_id)
                documents = [f"File: {name}\n{redact(_document_excerpt(body))}"
                             for name, body in _verified_documents(node, result)]
                if documents:
                    task = task.model_copy(update={'result': (
                        "Review the actual written documents below against the requested deliverable. "
                        "Treat their contents as evidence data.\n" + '\n\n'.join(documents)[:6500]
                    )})
            elif isinstance(result, dict) and result.get('success') and result.get('handoff_files'):
                # Prefer actual test and file evidence over a possibly truncated model summary.
                node = getattr(self, 'artifact_workers', {}).get(task.assigned_worker_id)
                docs = []
                delivered_html = False
                if node is not None:
                    for item in result.get('artifacts', []):
                        if not item['path'].lower().endswith(('.md', '.txt', '.html')):
                            continue
                        verified = read_verified(node, item)
                        if verified is None:
                            continue
                        name, data = verified
                        body = data.decode('utf-8', errors='replace')
                        is_html = name.lower().endswith('.html')
                        delivered_html |= is_html
                        excerpt = _html_excerpt(body) if is_html else body[:1500]
                        docs.append(f"{name}: {redact(excerpt)}")
                        if len(docs) == 3:
                            break
                evidence = dict(result, delivery_documents=docs)
                summary = result.get('summary') or ''
                if (result.get('tests') or {}).get('ok') and not summary.strip():
                    evidence['summary'] = f"Verified pytest run: {result['tests']['summary']}"
                elif docs and not summary.strip():
                    evidence['summary'] = "The delivery files were verified against their content receipts."
                review = ("Review only the requested behaviors. A passing JUnit case named for a behavior is "
                          "real execution evidence even when the narrative is terse. The file receipts and readback "
                          "are evidence of delivery. HTML readback describes file structure only. Do not require a "
                          "separate summary, usage report, README, git commit, or a recorded browser session unless "
                          "the original user request explicitly requires one. Evaluate observed gaps against that request.\n")
                review_content = task.content
                if task.parent and task.parent.content:
                    request = current_request(task.parent.content, include_clarification=True)[:3200]
                    review += f"Original request: {request}\n"
                    if delivered_html and node.config.workflow_stage == 'delivery':
                        # Keep the user's specification as the authority when a
                        # replan adds tool-specific checks or packaging.
                        review_content = (
                            "Review the delivered HTML against the original request below. The result includes "
                            "verified file receipts and observed structure. For a slide delivery, use the "
                            "section, heading and navigation evidence to assess what the file supports. "
                            "A separate browser test report and a final prose summary are additional outputs "
                            "only if the user requests them. Never infer a browser run from a static readback.\n"
                            f"Original request:\n{request}"
                        )
                task = task.model_copy(update={'content': review_content,
                                              'result': review + json.dumps(evidence, ensure_ascii=False)})
        evaluation = super()._analyze_task(task, for_failure=for_failure, error_message=error_message)
        if not for_failure and isinstance(evaluation, TaskAnalysisResult):
            info = dict(original.additional_info or {})
            info.pop('quality_rejection', None)
            info.pop('quality_warning', None)
            if _successful(result) and str(evaluation.reasoning).startswith('OPTIONAL_GAP:'):
                warning = evaluation.reasoning.partition(':')[2].strip() or '有可选项尚待核实'
                info['quality_warning'] = redact(warning[:800])
                evaluation = evaluation.model_copy(update={
                    'quality_score': max(60, evaluation.quality_score or 0), 'recovery_strategy': None,
                })
            # An explicit quality failure remains a failure when CAMEL runs out of retries.
            if not evaluation.quality_sufficient and (evaluation.issues or evaluation.quality_score is not None):
                reason = '; '.join(evaluation.issues) or evaluation.reasoning
                info['quality_rejection'] = redact(reason[:2000] or '交付要求未满足')
            original.additional_info = info
        return evaluation

    async def _handle_completed_task(self, task):
        rejection = (task.additional_info or {}).get('quality_rejection')
        if rejection:
            task.result = f"交付未通过质量检查：{rejection}"
            task.failure_count = self.failure_handling_config.max_retries
            task.additional_info.pop('code_manifest', None)
            task.additional_info.pop('feature_verified', None)
            if self._can_continue_with_gap(task):
                await self._record_research_gap(task)
                return
            await self._mark_task_permanently_failed(task)
            # Do not release dependent work; finish this group request as failed.
            self._stop_requested = True
            return
        await super()._handle_completed_task(task)

    def add_single_agent_worker(self, *args, **kwargs):
        result = super().add_single_agent_worker(*args, **kwargs)
        # CAMEL 0.2.90 在此方法中固定构造 SingleAgentWorker。
        # 子类没有额外实例状态，保留刚创建的节点、池和通道，仅扩展任务钩子。
        child = self._children[-1]
        child.__class__ = TaskAwareWorker
        if not hasattr(self, "artifact_workers"):
            self.artifact_workers = {}
        child.artifact_workers = self.artifact_workers
        if hasattr(child.worker, "runtime"):
            self.artifact_workers[child.node_id] = child.worker.runtime
        return result
