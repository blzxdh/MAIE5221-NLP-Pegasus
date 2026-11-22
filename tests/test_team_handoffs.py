from __future__ import annotations

import asyncio
import json
from hashlib import sha256
from types import SimpleNamespace

from camel.tasks import Task
from camel.tasks.task import TaskState

from mas.agents.coder import CoderAgent
from mas.agents.coder_models import CoderTask
from mas.config import load_settings
from mas.core import AgentRuntime
from mas.orchestration.chat import ChatRouter
from mas.orchestration.worker import TaskAwareWorker, dependency_notes
from mas.tools.coder_support import snapshot
from mas.tools.deepseek_search import DeepSeekRetrieval
from scripts.smoke_coder import ScriptedCoderModel


def test_configured_roles_support_verified_coder_handoff(tmp_path):
    config = tmp_path / "team.yaml"
    config.write_text("""agents:
  dev:
    kind: coder
    role: Developer
    description: implements code
  qa:
    kind: coder
    role: Tester
    description: tests code
""")
    settings = load_settings(config)
    with AgentRuntime("dev", settings=settings, data_root=tmp_path, backend="local") as dev, \
            AgentRuntime("qa", settings=settings, data_root=tmp_path, backend="local") as qa:
        model = ScriptedCoderModel([("write_code", {"path": "tests/test_smoke.py",
                                                     "code": "def test_smoke(): assert 2 + 2 == 4\n"}), None])
        node = TaskAwareWorker("developer", CoderAgent(dev, model=model, auto_reflect=False))
        node.artifact_workers = {}
        source = Task(id="implementation", content="Write a smoke test.")
        assert asyncio.run(node._process_task(source, [])) == TaskState.DONE
        source.state, source.assigned_worker_id = TaskState.DONE, node.node_id
        path = "tests/test_smoke.py"
        assert source.additional_info["code_manifest"][path]["sha256"] == sha256(
            dev.workspace.resolve(path).read_bytes()).hexdigest()

        verifier = TaskAwareWorker("tester", CoderAgent(qa, model=ScriptedCoderModel([None]), auto_reflect=False))
        verifier.artifact_workers = {node.node_id: dev}
        check = Task(id="validation", content="Run the provided tests.")
        assert asyncio.run(verifier._process_task(check, [source])) == TaskState.DONE
        assert qa.workspace.read_text(path) == dev.workspace.read_text(path)
        assert check.additional_info["coder_result"]["tests"]["passed"] == 1


def test_search_dependencies_keep_urls_and_drop_raw_bodies():
    content = {"evidence_summary": [{"statement": "Verified claim", "citations": ["S1"]}],
               "sources": [{"source_id": "S1", "url": "https://example.org/evidence",
                            "text": "Huge page " * 5000}]}
    notes = dependency_notes([Task(id="source", content="Research", result=json.dumps(content))])
    assert "https://example.org/evidence" in notes[0] and "Verified claim" in notes[0]
    assert "Huge page" not in notes[0] and len(notes[0]) < 7000


def test_build_script_without_the_requested_html_is_incomplete(tmp_path):
    with AgentRuntime("coder", data_root=tmp_path, backend="local") as runtime:
        model = ScriptedCoderModel([("write_code", {"path": "build.py", "code": "print('build')"}), None])
        agent = CoderAgent(runtime, model=model, auto_reflect=False)
        result = agent.execute_task(CoderTask("Deliver a slide deck", required_tools=("write_code",),
                                              required_artifact_suffixes=(".html",)), max_rounds=1)
        assert not result.success and ".html" in result.error


def test_old_passing_tests_do_not_complete_a_feature_request(tmp_path):
    with AgentRuntime("coder", data_root=tmp_path, backend="local") as runtime:
        runtime.workspace.write_text("tests/test_old.py", "def test_old(): assert 2 + 2 == 4\n")
        agent = CoderAgent(runtime, model=ScriptedCoderModel([("run_tests", {"path": "tests"}), None]),
                           auto_reflect=False)
        result = agent.execute_task(CoderTask("Add a new feature", require_code_changes=True), max_rounds=1)
        assert result.tests["passed"] == 1
        assert not result.success and "new or updated source" in result.error


def test_named_virtual_environment_is_not_part_of_delivery_snapshot(tmp_path):
    with AgentRuntime("coder", data_root=tmp_path, backend="local") as runtime:
        runtime.workspace.write_text("app.py", "print('example')")
        executable = runtime.workspace.resolve(".venv_qa/bin/python")
        executable.parent.mkdir(parents=True)
        executable.symlink_to(tmp_path / "interpreter")
        assert set(snapshot(runtime)) == {"app.py"}


def test_clarification_resumes_same_group_task(tmp_path):
    seen = []

    def run(_, content, task_id):
        seen.append((task_id, content))
        if len(seen) == 1:
            return Task(id=task_id, content=content, state=TaskState.OPEN, result="Which file?",
                        additional_info={"status": "needs_input"})
        return Task(id=task_id, content=content, state=TaskState.DONE, result="Updated")

    router = ChatRouter({}, object(), run_task=run, log_dir=tmp_path)
    pending = router.handle("Please update the file.")[0]
    result = router.handle("Update notes.md")[0]
    assert pending.success is None and result.success is True
    assert pending.task_id == result.task_id and router.pending_task is None
    assert all(text in seen[1][1] for text in ("Please update the file.", "Which file?", "Update notes.md"))


def test_hosted_search_returns_readable_pages_and_keeps_key_on_host(monkeypatch):
    from unittest.mock import Mock
    import httpx

    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-test-key")
    runtime = SimpleNamespace(config=SimpleNamespace(network=True),
                              policy=SimpleNamespace(cfg=SimpleNamespace(network=True)))
    sandbox = SimpleNamespace(runtime=runtime, run=Mock())
    real_client = httpx.Client

    def request(req):
        assert str(req.url) == DeepSeekRetrieval.endpoint
        assert req.headers["authorization"] == "Bearer fake-test-key"
        assert json.loads(req.content)["need_content"] is True
        return httpx.Response(200, json={"results": [
            {"title": "No readable page", "url": "https://example.org/bad", "content": ""},
            {"title": "Original source", "url": "https://example.org/evidence", "content": "Fetched article"},
        ]})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(request), **kwargs))
    result = DeepSeekRetrieval(sandbox).run({"query": "test", "top_k": 2})
    assert result["status"] == "success"
    assert len(result["results"]) == 1 and result["results"][0]["text"] == "Fetched article"
    sandbox.run.assert_not_called()


def test_workforce_requires_feature_delta_without_role_flag(tmp_path):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        rt.workspace.write_text('app.py', 'value = 1\n')
        rt.workspace.write_text('tests/test_old.py', 'def test_old(): assert True\n')
        model = ScriptedCoderModel([('run_tests', {'path': 'tests'}), None, None, None])
        node = TaskAwareWorker('coder', CoderAgent(rt, model=model, auto_reflect=False))
        node.artifact_workers = {}
        task = Task(id='feature', content='[implementation] Extend the app with a new feature.')
        assert asyncio.run(node._process_task(task, [])) == TaskState.FAILED
        assert task.additional_info['coder_result']['tests']['passed'] == 1
        assert 'Passing old tests' in task.additional_info['coder_result']['error']
        assert 'code_manifest' not in task.additional_info


def test_quality_rejection_is_not_a_completed_dependency(monkeypatch):
    from unittest.mock import AsyncMock

    from camel.societies.workforce import Workforce
    from camel.societies.workforce.utils import TaskAnalysisResult

    from mas.llm import create_model
    from mas.orchestration.worker import TaskAwareWorkforce

    decision = TaskAnalysisResult(reasoning='Missing file', quality_score=20, issues=['No requested chart'])
    monkeypatch.setattr(Workforce, '_analyze_task', lambda self, *a, **k: decision)
    model = create_model('stub')
    wf = TaskAwareWorkforce('test', default_model=model)
    wf._mark_task_permanently_failed = AsyncMock(side_effect=lambda task: setattr(task, 'state', TaskState.FAILED))
    accepted = AsyncMock()
    monkeypatch.setattr(Workforce, '_handle_completed_task', accepted)
    task = Task(id='chart', content='Create the chart', state=TaskState.DONE,
                result='Done', additional_info={'code_manifest': {'old.py': {}}})
    wf._analyze_task(task, for_failure=False)
    asyncio.run(wf._handle_completed_task(task))
    assert task.state == TaskState.FAILED and 'No requested chart' in task.result
    assert 'code_manifest' not in task.additional_info
    assert wf._stop_requested and not accepted.called


def test_implementation_group_cannot_finish_when_planner_only_requests_verification(monkeypatch):
    from mas.llm import create_model
    from mas.orchestration.planner import build_workforce, run_task

    wf = build_workforce({}, model=create_model('stub'))
    finished = Task(id='feature', content='Extend the app with a new dashboard.', state=TaskState.DONE,
                    result='The old tests pass.')
    finished.subtasks = [Task(id='review', content='Run tests.', state=TaskState.DONE)]
    monkeypatch.setattr(wf, 'process_task', lambda _: finished)
    result = run_task(wf, finished.content, finished.id)
    assert result.state == TaskState.FAILED and '未验证新功能' in result.result


def test_uncollected_changed_tests_are_not_evidence_for_new_feature(tmp_path):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        rt.workspace.write_text('tests/test_old.py', 'def test_old(): assert True\n')
        script = [('write_code', {'path': 'app.py', 'code': 'value = 2\n'}),
                  ('write_code', {'path': 'tests/test_feature.py', 'code': '# No collected test\n'}),
                  ('run_tests', {'path': 'tests'}), None]
        agent = CoderAgent(rt, model=ScriptedCoderModel(script), auto_reflect=False)
        result = agent.execute_task(CoderTask('Implement a feature.', require_code_changes=True), max_rounds=1)
    assert result.success is False
    assert result.tests['passed_test_files'] == ['tests/test_old.py']


def test_feature_with_a_collected_new_test_is_accepted(tmp_path):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        script = [('write_code', {'path': 'app.py', 'code': 'value = 2\n'}),
                  ('write_code', {'path': 'tests/test_feature.py',
                                  'code': 'from app import value\ndef test_value(): assert value == 2\n'}),
                  ('run_tests', {'path': 'tests'}), None]
        agent = CoderAgent(rt, model=ScriptedCoderModel(script), auto_reflect=False)
        result = agent.execute_task(CoderTask('Implement a feature.', require_code_changes=True), max_rounds=1)
    assert result.success is True
    assert result.tests['passed_test_files'] == ['tests/test_feature.py']


def test_release_does_not_restore_an_older_revision_when_qa_version_is_already_present(tmp_path):
    from contextlib import ExitStack

    with ExitStack() as stack:
        runtimes = [stack.enter_context(AgentRuntime('coder', data_root=tmp_path / role, backend='local'))
                    for role in ('dev', 'qa', 'release')]
        dev, qa, release = runtimes
        name = 'tests/test_app.py'
        dev.workspace.write_text(name, 'old verification')
        qa.workspace.write_text(name, 'verified correction')
        release.workspace.write_text(name, 'verified correction')
        release.imported_artifacts[name] = snapshot(qa)[name]['sha256']
        impl = Task(id='impl', content='Implement', state=TaskState.DONE, assigned_worker_id='dev',
                    additional_info={'code_manifest': snapshot(dev)})
        review = Task(id='review', content='Verify', state=TaskState.DONE, assigned_worker_id='qa',
                      additional_info={'code_manifest': snapshot(qa)}, dependencies=[impl])
        node = TaskAwareWorker('release', CoderAgent(release, model=ScriptedCoderModel([None])))
        node.artifact_workers = {'dev': dev, 'qa': qa}
        assert node._artifact_inputs([impl, review], release) == {}
        assert node._artifact_inputs([review, impl], release) == {}
        release.workspace.write_text(name, 'release-owned revision')
        assert node._artifact_inputs([impl, review], release) == {}
