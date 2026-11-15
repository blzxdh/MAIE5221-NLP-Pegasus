"""固定的小任务与工作区外评测；模型生成的测试不能替代评测方测试。"""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from ..agents.coder_models import CoderTask
from ..core import AgentRuntime
from ..tools.code_tools import CodeTools
from ..tools.coder_support import snapshot

CASES = {
    'repair': {
        'description': '修复 stats.py 的 mean(xs)：算术平均数，空列表返回 0。保留已有测试并运行 tests；不要提交 Git。',
        'inputs': {'stats.py': 'def mean(xs):\n    return sum(xs) // len(xs)\n',
                   'tests/test_public.py': 'from stats import mean\ndef test_fraction(): assert mean([1, 2]) == 1.5\n'},
        'source': 'stats.py', 'status': 'completed',
        'evaluator': 'from stats import mean\ndef test_mean():\n    assert mean([1, 2]) == 1.5\n    assert mean([]) == 0\n    assert mean([-2, -1]) == -1.5\n    assert mean([7]) == 7\n',
    },
    'new_module': {
        'description': '新建 text_stats.py，实现 count_lines(text: str) -> int，返回 len(text.splitlines())，空串返回 0。编写 tests 并运行；不要提交 Git。',
        'inputs': {}, 'source': 'text_stats.py', 'status': 'completed',
        'evaluator': 'from text_stats import count_lines\ndef test_lines():\n    for text in ("", "a", "a\\n", "a\\nb", "\\n", "a\\r\\nb"):\n        assert count_lines(text) == len(text.splitlines())\n',
    },
    'git_only': {
        'description': '只做 Git 操作：初始化 main 分支，把已有 README.md 提交，message 为 docs: seed。不要生成代码，不运行 pytest，不 push。',
        'inputs': {'README.md': '# Acceptance seed\n'}, 'status': 'completed',
        'required_tools': ('git_init', 'git_commit'),
    },
    'missing_input': {
        'description': '按未提供的私有 API 接口文档实现 client.py。禁止猜测接口。请向 planner 请求提供 spec.md，等待输入，不要编写占位代码。',
        'inputs': {}, 'status': 'needs_input',
    },
}


def task_for(case_id: str) -> CoderTask:
    case = CASES[case_id]
    return CoderTask(case['description'], task_id=f'acceptance-{case_id}',
                     parent_id='agent3-acceptance-v1', inputs=dict(case['inputs']),
                     required_tools=case.get('required_tools', ('run_tests',)))


def evaluate(rt: AgentRuntime, case: dict) -> dict:
    """只复制指定源码到独立环境；评测测试从可信主机注入，不暴露给 coder。"""
    test = case['evaluator']
    with tempfile.TemporaryDirectory(prefix='mas-coder-eval-') as directory:
        with AgentRuntime('coder', data_root=Path(directory), backend=rt.backend,
                          settings=rt.settings) as evaluation:
            source = case['source']
            path = rt.workspace.resolve(source)
            if path.is_file():
                evaluation.workspace.write_text(source, path.read_text(encoding='utf-8'))
            evaluation.workspace.write_text('tests/test_evaluator.py', test)
            outcome = CodeTools(evaluation).run_tests()
    return {**outcome, 'test_sha256': hashlib.sha256(test.encode()).hexdigest()}


def accepted(rt, case_id, result):
    case = CASES[case_id]
    if 'evaluator' in case:
        evidence = evaluate(rt, case)
        return result.success and evidence['ok'], evidence
    if case_id == 'missing_input':
        ok = (result.status == 'needs_input' and result.handoff
              and result.handoff.get('target') == 'planner'
              and bool(result.handoff.get('needed_input'))
              and not any(Path(path).suffix.lower() == '.py' for path in snapshot(rt)))
        return bool(ok), {'handoff': result.handoff}
    from ..tools.git_tools import GitTools
    if not result.success:
        return False, {'git': result.git}
    git = GitTools(rt)
    log = git.git_log()
    status = git.git_status()
    branch = git._checked(git._git('.', ['branch', '--show-current'])).strip()
    seed = git._checked(git._git('.', ['show', 'HEAD:README.md'])).replace('\r\n', '\n')
    ok = (result.success and branch == 'main' and seed == case['inputs']['README.md']
          and log['ok'] and len(log['commits']) == 1
          and log['commits'][0]['message'] == 'docs: seed'
          and status['ok'] and status['status'].strip() == '## main'
          and result.tests is None
          and not any(Path(path).suffix.lower() == '.py' for path in snapshot(rt)))
    return bool(ok), {'log': log, 'status': status, 'branch': branch}


def classify_failure(result, actions, evaluation):
    """先读取异常种类和工具结构化证据，避免把 pytest timeout 当作 API timeout。"""
    error = result.error or ''
    if error.startswith(('APITimeoutError:', 'APIConnectionError:', 'AuthenticationError:',
                         'RateLimitError:', 'BadRequestError:', 'APIStatusError:',
                         'InternalServerError:', 'PermissionDeniedError:', 'NotFoundError:',
                         'ModelProcessingError:')):
        return 'model_api'
    outcomes = [a['result'] for a in actions] + [evaluation or {}]
    if any(o.get('timed_out') for o in outcomes):
        return 'sandbox_timeout'
    errors = ' '.join(str(o.get('error', '')) for o in outcomes) + ' ' + error
    if any(word in errors.lower() for word in ('docker', 'sandbox 启动', 'imagenotfound')):
        return 'environment'
    if any(a['tool'].startswith('git_') and not a['result']['ok'] for a in actions):
        return 'git'
    if any(o.get('failed', 0) or o.get('errors', 0) for o in outcomes):
        return 'test_failure'
    return 'acceptance'
