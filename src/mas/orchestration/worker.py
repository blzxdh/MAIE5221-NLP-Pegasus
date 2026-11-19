"""为 CAMEL 实际借出的 worker 实例绑定子任务身份。"""
from __future__ import annotations

import json
import re
from hashlib import sha256

from camel.societies.workforce import Workforce
from camel.societies.workforce.single_agent_worker import SingleAgentWorker
from camel.tasks.task import TaskState

from ..agents.coder_models import CoderTask
from ..core.task_context import TaskIdentity, worker_task
from ..results import redact
from ..tools.coder_support import code_path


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
            text = f"{links[:limit // 2]}\n{findings}"
        else:
            text = format_result_text(raw)
        notes.append(f"Upstream {dep.id}\n{text}"[:limit])
    return notes


class TaskAwareWorker(SingleAgentWorker):
    def _get_dep_tasks_info(self, dependencies):
        return "\n".join(dependency_notes(dependencies))[:7000]

    async def _process_task(self, task, dependencies, stream_callback=None):
        identity = TaskIdentity(task.id, task.parent.id if task.parent else None, task.content)
        token = worker_task.set(identity)
        try:
            if getattr(self, "artifact_workers", None) is not None and callable(
                    getattr(self.worker, "aexecute_task", None)):
                return await self._process_coder(task, dependencies)
            return await super()._process_task(task, dependencies, stream_callback)
        finally:
            worker_task.reset(token)

    def _artifact_inputs(self, dependencies, target):
        inputs, total = {}, 0
        for dep in dependencies:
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
                if len(inputs) >= 120 or total + len(data) > 2_000_000:
                    raise ValueError("代码交接超过文件或字节上限")
                if dst.exists():
                    current_hash = sha256(dst.read_bytes()).hexdigest()
                    if current_hash == file["sha256"] or current_hash != target.imported_artifacts[name]:
                        continue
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
                notes.insert(0, f"Current group goal and context:\n{task.parent.content[-3200:]}")
            formats = tuple(agent.runtime.config.artifact_formats)
            if ".html" in formats and re.search(r"\bHTML\b", task.content, re.IGNORECASE):
                formats = (".html",)
            else:
                formats = tuple(ext for ext in formats if ext != ".html") or formats
            request = CoderTask(task.content, task_id=task.id, parent_id=task.parent.id if task.parent else None,
                                inputs=inputs, context=notes, auto_verify=True,
                                required_tools=tuple(agent.runtime.config.required_tools),
                                required_artifact_suffixes=formats,
                                require_code_changes=agent.runtime.config.require_code_changes)
            result = await agent.aexecute_task(request)
            payload = result.to_dict()
            manifest = payload.pop("workspace_files")
            for path, content in inputs.items():
                target, _ = code_path(agent.runtime, path)
                if target.is_file() and target.read_bytes() == content.encode("utf-8"):
                    agent.runtime.imported_artifacts[path] = sha256(content.encode("utf-8")).hexdigest()
            task.additional_info = dict(task.additional_info or {}, coder_result=payload)
            if result.success:
                task.additional_info["code_manifest"] = manifest
                payload["handoff_files"] = list(manifest)
            task.result = json.dumps(payload, ensure_ascii=False)
            return TaskState.DONE if result.success else TaskState.FAILED
        except Exception as exc:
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
                task = task.model_copy(update={'result': format_result_text(task.result)})
        return super()._analyze_task(task, for_failure=for_failure, error_message=error_message)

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
