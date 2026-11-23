from mas.eval.harness import run_eval
from mas.eval.metrics import summarize, to_markdown
from mas.memory import MemoryManager
from mas.config import memory_dir


def test_harness_counts_and_survives_crash():
    def run_fn(tid, text):
        if tid == "b":
            raise RuntimeError("boom")
        return True, "ok"

    r = run_eval([{"id": "a", "task": "x"}, {"id": "b", "task": "y"}], run_fn, run_id="t")
    assert r["tasks"] == 2 and r["completed"] == 1 and r["completion_rate"] == 0.5


def test_harness_checks_expect_and_preserves_manual_review_status():
    cases = [
        {"id": "a", "task": "Write a report.", "expect": {"files": [{"path": "report.md"}]}},
        {"id": "b", "task": "Write a good report.", "expect": "Assess the analysis."},
    ]
    r = run_eval(cases, lambda *_: (True, "Done"), run_id="expect",
                 verify=lambda expected: False if isinstance(expected, dict) else None)
    assert r["completed"] == 0 and r["unverified"] == 1 and r["completion_rate"] == 0


def test_structured_expect_checks_current_file_and_test_evidence(tmp_path):
    import json
    from hashlib import sha256

    from camel.tasks import Task
    from camel.tasks.task import TaskState

    from mas.core import AgentRuntime
    from mas.eval.harness import check_expectation

    content = 'Confirmed result\nhttps://example.org/evidence'
    file = {'path': 'report.md', 'size': len(content), 'sha256': sha256(content.encode()).hexdigest()}
    with AgentRuntime('filer', data_root=tmp_path, backend='local') as rt:
        rt.workspace.write_text('report.md', content)
        result = {'success': True, 'documents': [file], 'tests': {'ok': True, 'passed': 1}}
        task = Task(id='wrote', content='Write report.md.', state=TaskState.DONE,
                    assigned_worker_id='f', result=json.dumps(result))
        rule = {'files': [{'path': 'report.md', 'contains': ['Confirmed result'], 'min_urls': 1}], 'tests_passed': True}
        assert check_expectation(rule, task, {'f': rt}) is True
        rt.workspace.write_text('report.md', 'Different revision')
        assert check_expectation(rule, task, {'f': rt}) is False


def test_summarize():
    m = MemoryManager("coder", memory_dir())
    m.finish_episode(m.start_episode("x"), success=True)
    s = summarize()
    assert s["episodes"] == 1 and s["per_agent"]["coder"]["success_rate"] == 1.0
    assert "coder" in to_markdown(s)
