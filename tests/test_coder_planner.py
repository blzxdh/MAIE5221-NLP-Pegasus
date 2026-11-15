from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse
from mas.agents.coder import CoderAgent
from mas.agents.coder_models import CoderTask
from mas.core import AgentRuntime
from mas.llm import create_model


def test_planner_coder_input_resume(tmp_path, monkeypatch):
    from mas.orchestration.planner import PlannerCoder
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        coder = CoderAgent(rt, model=create_model('stub'))
        planner = PlannerCoder(coder)
        def scripted(*args, **kwargs):
            if not rt.workspace.resolve('spec.md').exists():
                coder.request_handoff('planner', 'missing spec', 'provide spec.md')
            else:
                coder.code_tools.write_code('answer.py', 'def answer(): return 42')
                coder.code_tools.run_tests()
            return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message('Coder', 'done')],
                                     terminated=False, info={})
        monkeypatch.setattr(ChatAgent, 'step', scripted)
        task = CoderTask('use spec', task_id='child', parent_id='goal', inputs={
            'tests/test_answer.py': 'from answer import answer\ndef test_answer(): assert answer() == 42'})
        waiting = planner.dispatch(task)
        assert waiting.status == 'needs_input'
        result = planner.resume('child', inputs={'spec.md': 'answer() returns 42'})
        assert result.success and result.parent_id == 'child' and result.task_id != 'child'
        import hashlib
        artifact = next(a for a in result.artifacts if a['path'] == 'answer.py')
        assert artifact['sha256'] == hashlib.sha256(rt.workspace.resolve('answer.py').read_bytes()).hexdigest()
        import pytest
        with pytest.raises(ValueError):
            planner.resume('child', inputs={'spec.md': 'duplicate'})
