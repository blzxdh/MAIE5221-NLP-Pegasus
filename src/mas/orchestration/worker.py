"""为 CAMEL 实际借出的 worker 实例绑定子任务身份。"""
from __future__ import annotations

import json
import re
from hashlib import sha256

from camel.societies.workforce import Workforce
from camel.societies.workforce.single_agent_worker import SingleAgentWorker
from camel.societies.workforce.utils import TaskAnalysisResult
from camel.tasks.task import TaskState

from ..agents.coder_models import CoderTask
from ..core.task_context import TaskIdentity, worker_task
from ..results import redact
from ..tools.coder_support import code_path
from .acceptance import current_request, implementation_task, recent_event_window


def dependency_notes(dependencies, budget=6800):
    """Transfer cited findings and artifact paths without carrying entire pages."""
    from .chat import format_result_text

    notes = []
    limit = budget // max(1, len(dependencies))
    for dep in dependencies:
        raw = dep.result or ""
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict) and payload.get("evidence_summary"):
            # List source IDs and URLs before findings so a long summary cannot
            # use up the entire handoff budget before the citations are sent.
            links = "\n".join(f"{s['source_id']}: {s.get('final_url') or s['url']}"
                              for s in payload.get("sources", []) if isinstance(s, dict)
                              and "source_id" in s and "url" in s)
            findings = "\n".join(f"{r.get('statement')} [{', '.join(r.get('citations', []))}]"
                                 for r in payload["evidence_summary"] if isinstance(r, dict))
            metadata = payload.get('metadata')
            event = metadata.get('verified_event') if isinstance(metadata, dict) else None
            verified = (f"Verified occurrence: {event['title']} | {event['date']} | {event['source_url']}\n"
                        if isinstance(event, dict) and {'title', 'date', 'source_url'} <= event.keys() else "")
            text = f"{verified}{links[:limit // 2]}\n{findings}"
        else:
            text = format_result_text(raw)
        notes.append(f"Upstream {dep.id}\n{text}"[:limit])
    return notes


class TaskAwareWorker(SingleAgentWorker):
    def _get_dep_tasks_info(self, dependencies):
        return "\n".join(dependency_notes(dependencies))[:7000]

    async def _process_task(self, task, dependencies, stream_callback=None):
        parent = current_request(task.parent.content) if task.parent else task.content
        window = recent_event_window(parent)
        events = []
        if window:
            from ..agents.searcher import _successful

            for dep in dependencies:
                try:
                    result = json.loads(dep.result or '{}')
                except (TypeError, ValueError):
                    continue
                if dep.state == TaskState.DONE and _successful(result):
                    event = result['metadata'].get('verified_event')
                    if event and window[0] <= event['date'] <= window[1]:
                        events.append(event)
        identity = TaskIdentity(task.id, task.parent.id if task.parent else None, task.content,
                                event_window=window, verified_events=tuple(events))
        token = worker_task.set(identity)
        try:
            if getattr(self, "artifact_workers", None) is not None and callable(
                    getattr(self.worker, "aexecute_task", None)):
                return await self._process_coder(task, dependencies)
            return await super()._process_task(task, dependencies, stream_callback)
        finally:
            worker_task.reset(token)

    def _artifact_inputs(self, dependencies, target):
        candidates, visited = {}, set()
        direct = {dep.id: dep for dep in dependencies}
        ordered = []

        def visit(dep):
            if dep.id in visited:
                return
            visited.add(dep.id)
            for upstream in dep.dependencies:
                if upstream.id in direct:
                    visit(direct[upstream.id])
            ordered.append(dep)

        for dep in dependencies:
            visit(dep)
        # A downstream verified revision supersedes an earlier version of the same file.
        for dep in ordered:
            source = self.artifact_workers.get(dep.assigned_worker_id)
            manifest = (dep.additional_info or {}).get("code_manifest", {})
            if dep.state != TaskState.DONE or source is None or source is target:
                continue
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
            if ".html" in formats and re.search(r"\bHTML\b", task.content, re.IGNORECASE):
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
    def _analyze_task(self, task, *, for_failure, error_message=None):
        original = task
        if not for_failure:
            from ..agents.searcher import _successful
            from .chat import format_result_text

            try:
                result = json.loads(task.result or '')
            except (TypeError, ValueError):
                result = None
            if isinstance(result, dict) and _successful(result):
                # The judge receives the findings and source links. Raw page
                # bodies stay in the original Task for dependency handoffs.
                verified = result['metadata'].get('verified_event')
                evidence = (f"Verified dated excerpt: {verified['date']} | {verified['source_url']} | {verified['quote']}\n"
                            if verified else "")
                task = task.model_copy(update={'result': evidence + format_result_text(task.result)})
            elif isinstance(result, dict) and result.get('success') and result.get('handoff_files'):
                # Prefer actual test and file evidence over a possibly truncated model summary.
                node = getattr(self, 'artifact_workers', {}).get(task.assigned_worker_id)
                docs = []
                if node is not None:
                    for item in result.get('artifacts', []):
                        name = item['path']
                        if not name.lower().endswith(('.md', '.txt')):
                            continue
                        try:
                            path, _ = code_path(node, name)
                            if path.is_file() and path.stat().st_size <= 1_000_000:
                                docs.append(f"{name}: {path.read_text(encoding='utf-8', errors='replace')[:1500]}")
                        except (OSError, ValueError):
                            continue
                        if len(docs) == 3:
                            break
                evidence = dict(result, delivery_documents=docs)
                summary = result.get('summary') or ''
                if (result.get('tests') or {}).get('ok') and not summary.strip():
                    evidence['summary'] = f"Verified pytest run: {result['tests']['summary']}"
                review = ("Review only the requested behaviors. A passing JUnit case named for a behavior is "
                          "real execution evidence even when the narrative is terse. Do not demand additional "
                          "reports, formats or deployment unless the task explicitly asks for them.\n")
                task = task.model_copy(update={'result': review + json.dumps(evidence, ensure_ascii=False)})
        evaluation = super()._analyze_task(task, for_failure=for_failure, error_message=error_message)
        if not for_failure and isinstance(evaluation, TaskAnalysisResult):
            info = dict(original.additional_info or {})
            info.pop('quality_rejection', None)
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
