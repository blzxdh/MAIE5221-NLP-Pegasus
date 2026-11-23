"""Coder 固定验收基线，默认使用 DeepSeek。从仓库根目录运行。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import time

from dotenv import load_dotenv
from mas.agents.coder import CoderAgent
from mas.core import AgentRuntime
from mas.eval.coder_acceptance import CASES, accepted, classify_failure, evaluate, task_for
from mas.llm import create_model
from mas.tools.coder_support import redact


def scripted_actions(case_id):
    if case_id == 'repair':
        return [('run_tests', {}),
                ('write_code', {'path': 'stats.py', 'code': 'def mean(xs):\n    return sum(xs) / len(xs) if xs else 0\n'}),
                ('run_tests', {})]
    if case_id == 'new_module':
        return [('write_code', {'path': 'text_stats.py', 'code': 'def count_lines(text):\n    return len(text.splitlines())\n'}),
                ('write_code', {'path': 'tests/test_public.py', 'code': 'from text_stats import count_lines\ndef test_empty(): assert count_lines("") == 0\n'}),
                ('run_tests', {})]
    if case_id == 'git_only':
        return [('git_init', {}), ('git_diff', {}), ('git_commit', {'message': 'docs: seed'})]
    return [('request_handoff', {'target': 'planner', 'reason': 'missing private API spec', 'needed_input': 'spec.md'})]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--case', choices=list(CASES))
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--provider', choices=['deepseek', 'hkgai', 'scripted'], default='deepseek')
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error('--repeat must be positive')
    args.output.mkdir(parents=True, exist_ok=False)
    load_dotenv()
    report = {'suite': 'agent3-acceptance-v1', 'provider': args.provider,
              'model': 'scripted-stub' if args.provider == 'scripted' else None,
              'temperature': None,
              'timeout_s': 60, 'max_retries': 0, 'max_rounds': 3,
              'auto_reflect': False, 'backend': 'docker',
              'started_at': datetime.now(timezone.utc).isoformat(),
              'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'diff_sha256': hashlib.sha256(subprocess.check_output(['git', 'diff'])).hexdigest(),
              'cases': []}
    report['source_sha256'] = {str(path.as_posix()): hashlib.sha256(path.read_bytes()).hexdigest()
                              for pattern in ('src/mas/agents/coder*.py', 'src/mas/tools/coder_support.py',
                                              'src/mas/eval/coder_acceptance.py', 'scripts/evaluate_coder.py')
                              for path in Path('.').glob(pattern)}
    for repetition in range(args.repeat):
        for case_id in ([args.case] if args.case else CASES):
            started = time.monotonic()
            phase = 'environment'
            row = {'case': case_id, 'repetition': repetition + 1, 'passed': False,
                   'failure_type': None, 'rounds': 0, 'repair_rounds': 0, 'test_retries': 0}
            try:
                with AgentRuntime('coder', data_root=args.output / f'{case_id}-{repetition + 1}',
                                  backend='docker') as rt:
                    # 明确验证环境，避免 Docker 失败被混记成模型失败。
                    probe = rt.executor.run_argv(['python', '-V'])
                    if not probe.ok:
                        raise RuntimeError(f'Docker preflight: {probe.stderr}')
                    task = task_for(case_id)
                    if case_id == 'repair':
                        for path, content in task.inputs.items():
                            rt.workspace.write_text(path, content)
                        row['before'] = evaluate(rt, CASES[case_id])
                    phase = 'model_configuration'
                    if args.provider == 'scripted':
                        from smoke_coder import ScriptedCoderModel
                        model = ScriptedCoderModel(scripted_actions(case_id))
                    else:
                        model = create_model(args.provider, timeout=60, max_retries=0)
                        report.update(model=str(model.model_type),
                                      temperature=model.model_config_dict.get('temperature'))
                    agent = CoderAgent(rt, model=model,
                                       auto_reflect=False, persist_chat=False)
                    phase = 'execution'
                    result = agent.execute_task(task)
                    row.update(result=result.to_dict(), rounds=result.rounds,
                               repair_rounds=max(0, result.rounds - 1),
                               test_retries=max(0, agent.session.test_runs - 1))
                    phase = 'evaluator'
                    row['passed'], row['evaluation'] = accepted(rt, case_id, result)
                    if not row['passed']:
                        row['failure_type'] = classify_failure(result, agent.session.actions, row['evaluation'])
                    row['actions'] = agent.session.actions
            except Exception as exc:
                row.update(failure_type=phase,
                           error=redact(f'{type(exc).__name__}: {exc}'))
            row['duration_s'] = round(time.monotonic() - started, 3)
            report['cases'].append(row)
            report['pass_rate'] = sum(c['passed'] for c in report['cases']) / len(report['cases'])
            (args.output / 'report.json').write_text(json.dumps(redact(report), ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({k: row[k] for k in ('case', 'passed', 'rounds', 'duration_s', 'failure_type')}, ensure_ascii=False), flush=True)
    print(f"Pass rate: {report['pass_rate']:.1%}")


if __name__ == '__main__':
    main()
