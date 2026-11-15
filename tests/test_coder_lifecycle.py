import asyncio
import threading

import pytest
from camel.agents import ChatAgent

from mas.agents.coder import CoderAgent
from mas.agents.coder_models import CoderTask
from mas.core import AgentRuntime
from mas.llm import create_model
from camel.messages import BaseMessage
from camel.responses import ChatAgentResponse


def reply():
    return ChatAgentResponse(msgs=[BaseMessage.make_assistant_message('Coder', 'done')],
                             terminated=False, info={})


def test_handoff_blocks_later_tools(tmp_path, monkeypatch):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        agent = CoderAgent(rt, model=create_model('stub'))
        def scripted(*args, **kwargs):
            assert agent.request_handoff('planner', 'missing API', 'spec.md')['ok']
            assert not agent.code_tools.write_code('late.py', 'raise RuntimeError')['ok']
            return reply()
        monkeypatch.setattr(ChatAgent, 'step', scripted)
        result = agent.execute_task(CoderTask('implement missing API'))
        assert result.status == 'needs_input'
        assert not rt.workspace.resolve('late.py').exists()


def test_cancel_drains_operation_and_releases_workspace(tmp_path, monkeypatch):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        agent = CoderAgent(rt, model=create_model('stub'))
        entered, release = threading.Event(), threading.Event()
        def scripted(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            assert not agent.code_tools.write_code('late.py', 'pass')['ok']
            return reply()
        monkeypatch.setattr(ChatAgent, 'step', scripted)
        async def run():
            pending = asyncio.create_task(agent.aexecute_task(CoderTask('cancel me')))
            assert await asyncio.to_thread(entered.wait, 5)
            pending.cancel()
            await asyncio.sleep(.02)
            assert not pending.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await pending
        asyncio.run(run())
        assert agent.last_result.status == 'cancelled'
        assert not rt.workspace.resolve('late.py').exists()
        monkeypatch.setattr(ChatAgent, 'step', lambda *a, **k: (agent.git_tools.git_init(), reply())[1])
        assert agent.execute_task(CoderTask('init', required_tools=('git_init',))).success


def test_worker_stop_event_blocks_tools_and_records_cancelled(tmp_path, monkeypatch):
    stop = threading.Event()
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        agent = CoderAgent(rt, model=create_model('stub'), stop_event=stop)
        def scripted(*args, **kwargs):
            stop.set()
            assert not agent.code_tools.write_code('late.py', 'pass')['ok']
            return reply()
        monkeypatch.setattr(ChatAgent, 'step', scripted)
        assert agent.execute_task(CoderTask('worker stop')).status == 'cancelled'


def test_cancel_queued_task_does_not_import_inputs(tmp_path, monkeypatch):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        agent = CoderAgent(rt, model=create_model('stub'))
        entered, release = threading.Event(), threading.Event()
        def scripted(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            return reply()
        monkeypatch.setattr(ChatAgent, 'step', scripted)
        async def run():
            first = asyncio.create_task(agent.aexecute_task(CoderTask('first'), max_rounds=1))
            assert await asyncio.to_thread(entered.wait, 5)
            clone = agent.clone()
            queued = asyncio.create_task(clone.aexecute_task(CoderTask('queued', inputs={'late.py': 'pass'})))
            await asyncio.sleep(.02)
            queued.cancel()
            await asyncio.sleep(.02)
            release.set()
            await first
            with pytest.raises(asyncio.CancelledError):
                await queued
            assert clone.last_result.status == 'cancelled'
        asyncio.run(run())
        assert not rt.workspace.resolve('late.py').exists()


def test_real_camel_handoff_stops_model_iterations(tmp_path):
    from scripts.smoke_coder import ScriptedCoderModel
    model = ScriptedCoderModel([
        ('request_handoff', {'target': 'planner', 'reason': 'missing', 'needed_input': 'spec.md'}),
        ('write_code', {'path': 'late.py', 'code': 'pass'}),
    ])
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        coder = CoderAgent(rt, model=model, auto_reflect=False)
        result = coder.execute_task(CoderTask('need API spec'))
        assert result.status == 'needs_input'
        assert model.calls == 1


def test_cancel_astep_preserves_cancellation_if_model_fails(tmp_path, monkeypatch):
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        coder = CoderAgent(rt, model=create_model('stub'))
        entered, release = threading.Event(), threading.Event()
        def scripted(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            raise RuntimeError('model failed during cancelled request')
        monkeypatch.setattr(ChatAgent, 'step', scripted)
        async def run():
            pending = asyncio.create_task(coder.astep('cancel'))
            assert await asyncio.to_thread(entered.wait, 5)
            pending.cancel()
            await asyncio.sleep(.02)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await pending
        asyncio.run(run())


def test_handoff_does_not_start_reflection_model(tmp_path, monkeypatch):
    from unittest.mock import Mock
    with AgentRuntime('coder', data_root=tmp_path, backend='local') as rt:
        coder = CoderAgent(rt, model=create_model('stub'), auto_reflect=True, reflection_model=Mock())
        reflect = Mock()
        monkeypatch.setattr(rt.memory, 'reflect', reflect)
        def scripted(*args, **kwargs):
            coder.request_handoff('planner', 'missing', 'spec.md')
            return reply()
        monkeypatch.setattr(ChatAgent, 'step', scripted)
        assert coder.execute_task(CoderTask('need spec')).status == 'needs_input'
        reflect.assert_not_called()
        assert coder.auto_reflect
