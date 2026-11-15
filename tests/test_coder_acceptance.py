from mas.eval.coder_acceptance import CASES, evaluate, task_for
from mas.core import AgentRuntime
import pytest


def test_fixed_evaluator_rejects_bug_and_keeps_same_tests(tmp_path):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        case = CASES['repair']
        task = task_for('repair')
        for path, text in task.inputs.items():
            rt.workspace.write_text(path, text)
        before = evaluate(rt, case)
        assert not before['ok']
        rt.workspace.write_text('stats.py', 'def mean(xs):\n    return sum(xs) / len(xs) if xs else 0\n')
        after = evaluate(rt, case)
        assert after['ok']
        assert before['test_sha256'] == after['test_sha256']


def test_four_categories_have_explicit_contract():
    assert set(CASES) == {'repair', 'new_module', 'git_only', 'missing_input'}
    assert task_for('git_only').required_tools == ('git_init', 'git_commit')
    assert CASES['missing_input']['status'] == 'needs_input'


@pytest.mark.parametrize('case_id', ['missing_input', 'git_only'])
def test_non_coding_cases_reject_nested_python(tmp_path, case_id):
    from scripts.evaluate_coder import scripted_actions
    from scripts.smoke_coder import ScriptedCoderModel
    from mas.agents.coder import CoderAgent
    from mas.eval.coder_acceptance import accepted
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        # Existing nested code must not count as a valid no-code outcome.
        rt.workspace.write_text('src/client.py', 'raise NotImplementedError\n')
        coder = CoderAgent(rt, model=ScriptedCoderModel(scripted_actions(case_id)), auto_reflect=False)
        result = coder.execute_task(task_for(case_id))
        ok, evidence = accepted(rt, case_id, result)
        assert not ok, evidence


@pytest.mark.parametrize('case_id', list(CASES))
def test_scripted_fixed_suite(tmp_path, case_id):
    from scripts.evaluate_coder import scripted_actions
    from scripts.smoke_coder import ScriptedCoderModel
    from mas.agents.coder import CoderAgent
    from mas.eval.coder_acceptance import accepted
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        coder = CoderAgent(rt, model=ScriptedCoderModel(scripted_actions(case_id)), auto_reflect=False)
        result = coder.execute_task(task_for(case_id))
        ok, evidence = accepted(rt, case_id, result)
        assert ok, (result.to_dict(), evidence)


@pytest.mark.parametrize('error,actions,evaluation,expected', [
    ('APITimeoutError: Request timed out.', [], {}, 'model_api'),
    ('ModelProcessingError: Unable to process messages: rate limited', [], {}, 'model_api'),
    ('missing acceptance', [{'tool': 'run_tests', 'result': {'ok': False, 'timed_out': True}}], {}, 'sandbox_timeout'),
    ('missing acceptance', [{'tool': 'run_tests', 'result': {'ok': False, 'error': 'RuntimeError: Docker sandbox 启动失败'}}], {}, 'environment'),
    ('missing acceptance', [], {'failed': 1}, 'test_failure'),
    ('missing acceptance', [{'tool': 'git_push', 'result': {'ok': False}}], {}, 'git'),
])
def test_failure_categories(error, actions, evaluation, expected):
    from types import SimpleNamespace
    from mas.eval.coder_acceptance import classify_failure
    assert classify_failure(SimpleNamespace(error=error), actions, evaluation) == expected
