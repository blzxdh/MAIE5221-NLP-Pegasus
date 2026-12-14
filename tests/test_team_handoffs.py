from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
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
                            "text": "Huge page " * 5000},
                           {"source_id": "S2", "url": "https://example.org/unused"}]}
    notes = dependency_notes([Task(id="source", content="Research", state=TaskState.DONE,
                                  result=json.dumps(content))])
    assert "https://example.org/evidence" in notes[0] and "Verified claim" in notes[0]
    assert "Huge page" not in notes[0] and len(notes[0]) < 7000
    assert "https://example.org/unused" not in notes[0]


def test_fact_checker_handoff_supersedes_only_the_evidence_it_reviewed():
    def evidence(task_id, statement, url, **options):
        payload = {'evidence_summary': [{'statement': statement, 'citations': ['S1']}],
                   'sources': [{'source_id': 'S1', 'url': url}]}
        return Task(id=task_id, content=statement, state=options.pop('state', TaskState.DONE),
                    result=json.dumps(payload), additional_info=options)

    reporter = evidence('reporter', 'An unverified figure.', 'https://example.org/unverified')
    original = json.loads(reporter.result)
    original['evidence_summary'].append({'statement': 'Reviewed finding.', 'citations': ['S1']})
    reporter.result = json.dumps(original)
    checker = evidence('checker', 'The original study supports a narrower claim.', 'https://example.org/study',
                       reviewed_research=['reporter'], reviewed_claims={'reporter': ['Reviewed finding.']})
    other = evidence('other', 'The official guide provides additional context.', 'https://example.org/guide')
    failed = evidence('failed', 'A rejected finding.', 'https://example.org/rejected', state=TaskState.FAILED)
    text = '\n'.join(dependency_notes([reporter, checker, other, failed]))
    assert 'Reviewed finding.' not in text and 'A rejected finding.' not in text
    assert 'An unverified figure.' in text and 'not independently confirmed' in text
    assert 'checker:S1: https://example.org/study' in text and '[checker:S1]' in text
    assert 'other:S1: https://example.org/guide' in text and '[other:S1]' in text


def test_filer_reads_only_verified_upstream_documents_in_its_own_task(tmp_path):
    from mas.agents.filer import build_filer
    from mas.tools.file_tools import DocFileTools

    settings = load_settings()
    settings.agents['reviewer'] = replace(settings.agents['filer'], agent_id='reviewer', role='Reviewer')
    with (AgentRuntime('filer', data_root=tmp_path, settings=settings, backend='local') as sender,
          AgentRuntime('reviewer', data_root=tmp_path, settings=settings, backend='local') as receiver):
        filename = 'brief.md'
        text = '# Upstream verified details\nUse the accepted version.'
        alias = '.handoff/filer/draft/brief.md'
        sender_model = ScriptedCoderModel([('write_file', {'path': filename, 'content': text}), None])
        sender_agent = build_filer(sender, model=sender_model)
        sender_agent.enforce_worker_result = True
        writer = TaskAwareWorker('Writer', sender_agent, use_agent_pool=False)
        draft = Task(id='draft', content='Write brief.md.', assigned_worker_id=writer.node_id)
        draft.state = asyncio.run(writer._process_task(draft, []))
        assert draft.state == TaskState.DONE
        [receipt] = json.loads(draft.result)['documents']
        assert receipt['path'] == filename and receipt['sha256'] == sha256(text.encode()).hexdigest()

        class ReviewerModel(ScriptedCoderModel):
            def _run(self, messages, response_format=None, tools=None):
                if self.calls == 1:
                    assert any(all(line in str(message.get('content')) for line in text.splitlines())
                               for message in messages)
                return super()._run(messages, response_format, tools)

        receiver.workspace.write_text(filename, 'Local draft stays intact.')
        reviewer_agent = build_filer(receiver, model=ReviewerModel([('read_file', {'path': alias}), None]))
        reviewer_agent.enforce_worker_result = True
        reader = TaskAwareWorker('Reviewer', reviewer_agent, use_agent_pool=False)
        reader.artifact_workers = {writer.node_id: sender, reader.node_id: receiver}
        assert reader._document_inputs([draft]) == ((alias, text),)
        review = Task(id='review', content='Read the accepted upstream brief.')
        assert asyncio.run(reader._process_task(review, [draft])) == TaskState.DONE
        assert receiver.workspace.read_text(filename) == 'Local draft stays intact.'
        tools = DocFileTools(receiver)
        assert tools.read_file(alias).startswith('ERROR:')  # The virtual file is scoped to the review task.
        assert tools.write_file(alias, 'A different draft').startswith('ERROR:')
        sender.workspace.write_text(filename, text.replace('accepted', 'modified'))
        assert reader._document_inputs([draft]) == ()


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


@pytest.mark.parametrize("date_window", [None, ("2025-11-22", "2026-11-22")])
def test_hosted_search_returns_readable_pages_and_keeps_key_on_host(monkeypatch, date_window):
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
        body = json.loads(req.content)
        assert body["need_content"] is True
        assert body["query"] == ("test after:2025-11-21" if date_window else "test")
        return httpx.Response(200, json={"results": [
            {"title": "No readable page", "url": "https://example.org/bad", "content": ""},
            {"title": "Upcoming event", "url": "https://example.org/preview", "content": "The school will host the forum on 5 June 2026."},
            {"title": "Completed event", "url": "https://example.org/event", "content": "The school hosted the forum on 5 June 2026."},
            {"title": "Original source", "url": "https://example.org/evidence", "content": "Fetched article"},
        ]})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(request), **kwargs))
    result = DeepSeekRetrieval(sandbox).run({"query": "test", "top_k": 1}, event_window=date_window)
    assert result["status"] == "success"
    assert len(result["results"]) == 1
    assert result["results"][0]["title"] == ("Completed event" if date_window else "Upcoming event")
    sandbox.run.assert_not_called()


@pytest.mark.parametrize('recover', [True, False])
def test_hosted_search_retries_transient_errors_before_fallback(monkeypatch, recover):
    from unittest.mock import Mock
    import httpx

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fake-test-key')
    monkeypatch.setattr('mas.tools.deepseek_search.sleep', lambda _: None)
    runtime = SimpleNamespace(config=SimpleNamespace(network=True),
                              policy=SimpleNamespace(cfg=SimpleNamespace(network=True)))
    sandbox = SimpleNamespace(runtime=runtime, run=Mock(return_value={
        'status': 'success', 'results': [], 'errors': [], 'metadata': {'backend': 'fallback'},
    }))
    statuses = iter([None, 429, 200 if recover else 503])
    real_client = httpx.Client

    def request(req):
        status = next(statuses)
        if status is None:
            raise httpx.ReadTimeout('Timed out', request=req)
        return httpx.Response(status, json={'results': [
            {'title': 'Source', 'url': 'https://example.org/evidence', 'content': 'Fetched article'},
        ]})

    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_client(
        transport=httpx.MockTransport(request), **kwargs))
    result = DeepSeekRetrieval(sandbox).run({'query': 'test', 'top_k': 1})
    assert result['status'] == 'success'
    assert result['metadata']['backend'] == ('deepseek' if recover else 'fallback')
    assert [attempt['code'] for attempt in result['metadata']['backend_attempts']] == [
        'TIMEOUT', 'RATE_LIMITED', '' if recover else 'HTTP_ERROR',
    ]
    assert sandbox.run.call_count == (0 if recover else 1)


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


@pytest.mark.parametrize('optional_gap', [False, True])
def test_parallel_research_gap_allows_delivery(tmp_path, monkeypatch, optional_gap):
    from camel.societies.workforce import Workforce
    from camel.societies.workforce.utils import TaskAnalysisResult, TaskAssignment, TaskAssignResult
    from mas.agents.filer import build_filer
    from mas.llm import create_model
    from mas.orchestration.planner import build_workforce, run_task
    from test_searcher_midterm import make_searcher

    searcher, _, _ = make_searcher(tmp_path)
    with AgentRuntime('filer', data_root=tmp_path, backend='local') as rt:
        writer = build_filer(rt, model=ScriptedCoderModel([
            ('write_file', {'path': 'report.md', 'content': '# Findings\nThe second evidence topic was not verified.'}), None,
        ]))
        wf = build_workforce({'searcher': searcher, 'filer': writer}, model=create_model('stub'),
                             task_timeout_seconds=5)
        search_id, write_id = [node.node_id for node in wf._children]

        def decompose(parent, _):
            parent.subtasks = [Task(id=f'group.{i}', content=content, parent=parent)
                               for i, content in enumerate(
                                   ['Find the first evidence topic.', 'Find the second evidence topic.', 'Write report.md.'], 1)]
            return parent.subtasks

        monkeypatch.setattr(wf, '_decompose_task', decompose)
        monkeypatch.setattr(wf, '_call_coordinator_for_assignment', lambda _: TaskAssignResult(assignments=[
            TaskAssignment(task_id='group.1', assignee_id=search_id),
            TaskAssignment(task_id='group.2', assignee_id=search_id),
            TaskAssignment(task_id='group.3', assignee_id=write_id, dependencies=['group.1', 'group.2']),
        ]))
        reason = 'OPTIONAL_GAP: No optional comparison table.' if optional_gap else 'Unsupported evidence for this topic.'
        monkeypatch.setattr(Workforce, '_analyze_task', lambda self, task, **kwargs:
                            TaskAnalysisResult(reasoning=reason, issues=['Missing evidence'], quality_score=20)
                            if task.id == 'group.2'
                            else TaskAnalysisResult(reasoning='Accepted.', quality_score=90))
        task = run_task(wf, 'Research two topics and save report.md.', 'group')
        draft = task.subtasks[-1]
        assert draft.state == TaskState.DONE and rt.workspace.exists('report.md'), task.result
        notes = '\n'.join(dependency_notes(draft.dependencies))
        if optional_gap:
            assert task.state == task.subtasks[1].state == TaskState.DONE
            assert 'No optional comparison table.' in notes
        else:
            assert task.subtasks[1].state == TaskState.FAILED
            assert task.state == TaskState.FAILED and task.additional_info['status'] == 'partial'
            assert 'Evidence gaps' in notes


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


def test_html_delivery_remains_visible_on_quality_retry(tmp_path, monkeypatch):
    from camel.societies.workforce import Workforce
    from mas.orchestration.planner import build_workforce

    html = '<html><head><title>Example deck</title></head><body><section><h1>Summary</h1></section></body></html>'
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        rt.config.required_tools = []
        rt.config.artifact_formats = ['.html']
        rt.config.workflow_stage = 'delivery'
        model = ScriptedCoderModel([('write_code', {'path': 'slides.html', 'code': html}), None])
        coder = CoderAgent(rt, model=model, auto_reflect=False)
        wf = build_workforce({'coder': coder}, model=model)
        worker = wf._children[0]
        requirement = 'Prepare a browser slide presentation as HTML.'
        parent = Task(id='case', content=requirement)
        task = Task(id='case.1', content='Prepare the requested presentation. Produce a separate tool log.',
                    assigned_worker_id=worker.node_id, parent=parent)
        assert asyncio.run(worker._process_task(task, [])) == TaskState.DONE
        assert asyncio.run(worker._process_task(task, [])) == TaskState.DONE
        payload = json.loads(task.result)
        payload['summary'] = ''
        task.result = json.dumps(payload)
        assert [file['path'] for file in payload['artifacts']] == ['slides.html']
        reviews = []
        monkeypatch.setattr(Workforce, '_analyze_task', lambda self, task, **kw: reviews.append(task))
        wf._analyze_task(task, for_failure=False)
        [review] = reviews
        assert 'Section elements: 1' in review.result and 'Example deck / Summary' in review.result
        assert requirement in review.result
        assert requirement in review.content and 'separate tool log' not in review.content
        assert 'content receipts' in review.result


def test_group_requires_requested_output_from_this_run(tmp_path, monkeypatch):
    from mas.agents.filer import build_filer
    from mas.llm import create_model
    from mas.orchestration.planner import build_workforce, run_task

    with AgentRuntime('filer', data_root=tmp_path, backend='local') as rt:
        rt.workspace.write_text('required-output.md', '# An older report')
        model = create_model('stub')
        wf = build_workforce({'filer': build_filer(rt, model=model)}, model=model)
        child = Task(id='list', content='List files.', state=TaskState.DONE,
                     assigned_worker_id=wf._children[0].node_id)
        root = Task(id='group', content='Write and save required-output.md.',
                    result='Files listed.', state=TaskState.DONE, subtasks=[child])
        monkeypatch.setattr(wf, 'process_task', lambda _: root)
        result = run_task(wf, root.content, root.id)
        assert result.state == TaskState.FAILED
        assert '缺少本轮指定交付文件：required-output.md' in result.result


def test_nested_human_handoff_uses_clarification_route(monkeypatch):
    from mas.llm import create_model
    from mas.orchestration.planner import build_workforce

    wf = build_workforce({}, model=create_model('stub'))
    returned = []

    def process(task):
        returned.append(task)
        if len(returned) == 1:
            task.state = TaskState.FAILED
            task.subtasks = [Task(id='branch', content='Prepare the delivery.', subtasks=[
                Task(id='inner', content='Prepare the specification.', state=TaskState.FAILED,
                     additional_info={'coder_result': {'status': 'needs_input', 'handoff': {
                         'target': 'human', 'needed_input': 'Which input format?'}}}),
            ])]
        else:
            task.state, task.result = TaskState.DONE, 'Received the format.'
        return task

    monkeypatch.setattr(wf, 'process_task', process)
    router = ChatRouter({}, wf)
    question = router.send('Prepare the delivery.')
    assert question.success is None and question.content == 'Which input format?'
    answer = router.send('CSV')
    assert answer.success is True and answer.task_id == question.task_id
    assert '[用户补充]\nCSV' in returned[1].content


def test_planner_does_not_reask_after_user_clarification(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from mas.llm import create_model
    from mas.orchestration import planner

    question = Mock(return_value='Which input format?')
    monkeypatch.setattr(planner, 'needs_clarification', question)
    wf = planner.build_workforce({}, model=create_model('stub'))

    def complete(task):
        task.state, task.result = TaskState.DONE, 'Received the format.'
        return task

    monkeypatch.setattr(wf, 'process_task', complete)
    router = ChatRouter({}, wf, log_dir=tmp_path / 'chat')
    asked = router.send('Prepare the delivery.')
    assert asked.success is None and router.pending_task is not None
    assert router.send('CSV').success is True
    assert router.pending_task is None and question.call_count == 1


def test_assignment_rejects_unknown_and_cyclic_dependencies():
    from camel.societies.workforce.utils import TaskAssignment

    from mas.orchestration.assignments import InvalidPlan, validate_plan

    coder = SimpleNamespace(agent_id='coder', config=SimpleNamespace(kind='coder', role='Coder'))
    tasks = [Task(id='a', content='Implement the feature.'), Task(id='b', content='Run pytest.')]
    for dep, message in [('missing', '无效依赖'), ('b', '形成循环')]:
        assignments = [
            TaskAssignment(task_id='a', assignee_id='coder', dependencies=[dep]),
            TaskAssignment(task_id='b', assignee_id='coder', dependencies=['a']),
        ]
        with pytest.raises(InvalidPlan, match=message):
            validate_plan(tasks, assignments, {'coder': coder}, [])


def test_group_delivers_filer_input_through_read_only_reviewer_to_coder(tmp_path, monkeypatch):
    from camel.societies.workforce import Workforce
    from camel.societies.workforce.utils import TaskAnalysisResult, TaskAssignment, TaskAssignResult

    from mas.agents.filer import build_filer
    from mas.llm import create_model
    from mas.orchestration.planner import build_workforce

    settings = load_settings()
    settings.agents['reviewer'] = replace(settings.agents['filer'], agent_id='reviewer', role='Reviewer')
    source = 'Use the budget limit 42.'
    with (AgentRuntime('filer', data_root=tmp_path, settings=settings, backend='local') as writer,
          AgentRuntime('reviewer', data_root=tmp_path, settings=settings, backend='local') as reviewer,
          AgentRuntime('coder', data_root=tmp_path, settings=settings, backend='local') as coder):
        first = ScriptedCoderModel([('write_file', {'path': 'requirements.md', 'content': source}), None])
        second = ScriptedCoderModel([('read_file', {'path': '.handoff/filer/initial.1/requirements.md'}), None])
        third = ScriptedCoderModel([
            ('write_code', {'path': 'budget.py', 'code': 'limit = 42\n'}),
            ('write_code', {'path': 'tests/test_budget.py', 'code': 'from budget import limit\ndef test_budget(): assert limit == 42\n'}),
            ('run_tests', {'path': 'tests'}),
            None,
        ])
        wf = build_workforce({'filer': build_filer(writer, model=first),
                              'reviewer': build_filer(reviewer, model=second),
                              'coder': CoderAgent(coder, model=third, auto_reflect=False)},
                             model=create_model('stub'), task_timeout_seconds=5)
        author, review, _ = [node.node_id for node in wf._children]
        root = Task(id='initial', content='Write budget.py using the reviewed requirements.')

        def decompose(task, _):
            task.subtasks = [
                Task(id='initial.1', content='Write requirements.md.', parent=task),
                Task(id='initial.2', content='Read requirements.md.', parent=task),
                Task(id='initial.3', content='Write the script budget.py.', parent=task),
            ]
            return task.subtasks

        monkeypatch.setattr(wf, '_decompose_task', decompose)
        monkeypatch.setattr(wf, '_call_coordinator_for_assignment', lambda tasks: TaskAssignResult(assignments=[
            TaskAssignment(task_id=tasks[0].id, assignee_id=author),
            TaskAssignment(task_id=tasks[1].id, assignee_id=review),
            TaskAssignment(task_id=tasks[2].id, assignee_id=author, dependencies=[tasks[1].id]),
        ]))
        monkeypatch.setattr(Workforce, '_analyze_task',
                            lambda *args, **kwargs: TaskAnalysisResult(reasoning='Reviewed.', quality_score=90))
        from mas.orchestration.planner import run_task

        completed = run_task(wf, root.content, root.id)
        assert completed.state == TaskState.DONE, completed.result
        assert completed.subtasks[1].dependencies[0].id == 'initial.1'
        assert coder.workspace.read_text('requirements.md') == source
        assert coder.workspace.read_text('budget.py') == 'limit = 42\n'
        receipt = json.loads(completed.subtasks[2].result)
        assert receipt['tests']['passed'] == 1
        assert 'requirements.md' not in {file['path'] for file in receipt['artifacts']}


def test_followup_has_verified_file_reference_beyond_chat_excerpt(tmp_path):
    from mas.orchestration.artifacts import prior_deliveries

    with AgentRuntime('filer', data_root=tmp_path, backend='local') as rt:
        body = '# Verified original'
        rt.workspace.write_text('fact-check.md', body)
        record = {'path': 'fact-check.md', 'size': len(body), 'sha256': sha256(body.encode()).hexdigest()}
        owner = SimpleNamespace(artifact_workers={'node': rt})
        observed = []

        def run(_, prompt, task_id):
            observed.append((prompt, prior_deliveries.get()))
            child = Task(id=f'{task_id}.1', content='Write the article.', state=TaskState.DONE,
                         assigned_worker_id='node', result=json.dumps({'success': True, 'documents': [record]}))
            return Task(id=task_id, content=prompt, state=TaskState.DONE, subtasks=[child],
                        result=('Text ' * 120) + 'fact-check.md')

        router = ChatRouter({}, owner, run_task=run, log_dir=tmp_path / 'chat')
        previous = router.send('Write an article.')
        router.send('Extend the meeting room booking system with a dashboard.')
        prompt, inputs = observed[-1]
        assert '[已验收的前置文件]' in prompt and 'fact-check.md' in prompt
        assert [task.id for task in inputs] == [previous.artifacts[0]['task_id']]
        router.send('List available rooms.')
        assert not observed[-1][1]


def test_restored_followup_rebinds_dependencies_and_rechecks_files(tmp_path):
    from mas.orchestration.artifacts import prior_deliveries

    path, body = 'fact-check.md', '# Verified source'
    digest = sha256(body.encode()).hexdigest()
    record = {'path': path, 'sha256': digest, 'size': len(body.encode())}
    observed = []

    with AgentRuntime('filer', data_root=tmp_path, backend='local') as rt:
        rt.workspace.write_text(path, body)
        rt.imported_artifacts['source.md'] = digest
        previous = Task(id='draft', content='Draft report', state=TaskState.DONE, assigned_worker_id='old-node')
        final = Task(id='final', content='Verify report', state=TaskState.DONE, assigned_worker_id='old-node',
                     result=json.dumps({'success': True, 'documents': [record]}), dependencies=[previous])

        def run_first(_, prompt, task_id):
            return Task(id=task_id, content=prompt, state=TaskState.DONE, result=path, subtasks=[final])

        def run_next(_, prompt, task_id):
            observed.append((prompt, prior_deliveries.get()))
            return Task(id=task_id, content=prompt, state=TaskState.DONE, result='Revised.')

        log_dir = tmp_path / 'chat'
        router = ChatRouter({}, SimpleNamespace(artifact_workers={'old-node': rt}),
                            run_task=run_first, log_dir=log_dir)
        assert router.send('Write the original report.').success is True
        saved = json.loads(json.dumps(router.remember_state()))
        rt.imported_artifacts.clear()
        resumed = ChatRouter({}, SimpleNamespace(artifact_workers={'new-node': rt}),
                             run_task=run_next, log_dir=log_dir)
        resumed.restore_state(saved)
        assert rt.imported_artifacts['source.md'] == digest
        assert resumed.send('Revise fact-check.md.').success is True
        prompt, (task,) = observed[-1]
        assert 'Write the original report.' in prompt
        assert '[已验收的前置文件]' in prompt
        assert task.assigned_worker_id == task.dependencies[0].assigned_worker_id == 'new-node'

        rt.workspace.write_text(path, 'Changed after verification')
        resumed.restore_state(saved)
        resumed.send('Revise fact-check.md.')
        assert not observed[-1][1]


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
