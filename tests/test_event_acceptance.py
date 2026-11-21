from datetime import date
import json

import pytest

from agent2.research import ResearchAgent
from mas.agents.searcher import _successful
from mas.orchestration.acceptance import current_request, recent_event_window


WINDOW = ('2025-11-21', '2026-11-21')
OLD = 'On October 30, 2025 the college held its annual technology forum.'
NEW = 'The college hosted the technology forum on 18 June 2026 in the main hall.'
PREVIEW = 'The college will host its annual forum on 18 June 2026 in the main hall.'


class ScriptedResearch:
    is_mock = False

    def __init__(self, replies):
        self.replies = iter(replies)

    def complete(self, system, user):
        return json.dumps(next(self.replies))


def selection(day, quote):
    return {'event': {'title': 'Annual technology forum', 'date': day, 'quote': quote, 'source_id': 'S1'},
            'evidence_summary': [{'statement': f'The event was held on {day}.', 'citations': ['S1']}]}


class Sources:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.queries = []

    def run(self, task):
        self.queries.append(task['query'])
        url = 'https://example.org/forum'
        return {'status': 'success', 'errors': [], 'metadata': {'is_mock': False}, 'results': [
            {'title': 'College technology forum', 'url': url, 'final_url': url,
             'text': next(self.pages), 'truncated': False, 'relevance_score': .9}]}


def test_outdated_event_triggers_fresh_search_and_returns_the_supported_date():
    retrieval = Sources([OLD, NEW])
    model = ScriptedResearch([{'query': 'college technology forum'}, selection('2025-10-30', OLD),
                              {'query': 'college 2026 technology forum'}, selection('2026-06-18', NEW)])
    result = ResearchAgent(model=model, retriever=retrieval).run(
        {'query': 'Find a recent event.', 'event_window': WINDOW})
    assert len(retrieval.queries) == 2 and _successful(result)
    assert result['metadata']['verified_event']['date'] == '2026-06-18'
    assert result['metadata']['verified_event']['quote'] == NEW


@pytest.mark.parametrize('page,quoted', [(OLD, NEW), (PREVIEW, PREVIEW)])
def test_made_up_quote_or_announcement_cannot_pass_as_occurrence(page, quoted):
    retrieval = Sources([page, page])
    unsupported = selection('2026-06-18', quoted)
    model = ScriptedResearch([{'query': 'forum'}, unsupported, {'query': 'forum 2026'}, unsupported, unsupported])
    result = ResearchAgent(model=model, retriever=retrieval).run(
        {'query': 'Find a recent event.', 'event_window': WINDOW})
    assert result['status'] == 'error' and not result['evidence_summary']
    assert result['errors'][-1]['code'] == 'UNVERIFIED_EVENT_DATE'
    assert result['metadata']['model_calls'] == 5


def test_old_conversation_does_not_put_other_research_under_a_date_limit():
    history = '[群聊上下文]\nFind a recent event.\n\n[当前请求]\nFact-check this claim.'
    assert recent_event_window(current_request(history), date(2026, 11, 21)) is None
    assert recent_event_window('Choose a specific recent event.', date(2026, 11, 21)) == WINDOW


def test_research_can_select_a_dated_sentence_without_retyping_it():
    sentence = 'The College Technology Forum 2026 opened on 3 and 4 October with student projects.'
    choice = {'event': {'title': 'College Technology Forum', 'candidate_id': 'E1'},
              'evidence_summary': [{'statement': 'The forum opened on 3 October.', 'citations': ['S1']}]}
    result = ResearchAgent(model=ScriptedResearch([{'query': 'college forum'}, choice]),
                           retriever=Sources([sentence])).run(
        {'query': 'Find a recent event.', 'event_window': WINDOW})
    assert _successful(result)
    assert result['metadata']['verified_event']['date'] == '2026-10-03'
    assert result['metadata']['verified_event']['quote'] == sentence


def test_editor_cannot_deliver_an_outdated_file(tmp_path):
    from camel.messages import BaseMessage
    from camel.responses import ChatAgentResponse

    from mas.agents.filer import build_filer
    from mas.core import AgentRuntime
    from mas.core.task_context import TaskIdentity, worker_task
    from mas.llm import create_model

    url = 'https://example.org/forum'
    proof = {'title': 'Annual technology forum', 'date': '2026-06-18', 'source_url': url}
    token = worker_task.set(TaskIdentity('report', 'news', 'Write article.md', WINDOW, (proof,)))
    try:
        with AgentRuntime('filer', data_root=tmp_path, backend='local') as rt:
            agent = build_filer(rt, model=create_model('stub'))
            agent._request_text = 'Write article.md'
            msg = BaseMessage.make_assistant_message('editor', '文稿已写入')
            response = ChatAgentResponse(msgs=[msg], terminated=False, info={'tool_calls': [
                {'tool_name': 'write_file', 'args': {'path': 'article.md'}, 'result': '已创建 article.md'}]})
            rt.workspace.write_text('article.md', f'{OLD}\n{url}')
            assert agent.judge_success(response, None)[0] is False
            rt.workspace.write_text('article.md', f'{NEW}\n{url}')
            assert agent.judge_success(response, None)[0] is True
    finally:
        worker_task.reset(token)
