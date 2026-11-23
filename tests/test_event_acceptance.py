from datetime import date
import json

import pytest

from agent2.research import ResearchAgent
from agent2.research_model import ModelError
from agent2.event_dates import occurrence_candidates, verified_occurrence
from mas.agents.searcher import _successful
from mas.orchestration.acceptance import current_request, recent_event_window
from mas.tools.deepseek_search import DeepSeekRetrieval


WINDOW = ('2025-11-21', '2026-11-21')
OLD = 'On October 30, 2025 the college held its annual technology forum.'
NEW = 'The college hosted the technology forum on 18 June 2026 in the main hall.'
PREVIEW = 'The college will host its annual forum on 18 June 2026 in the main hall.'
DATELINE = 'HONG KONG – Press Newswire – 18 June 2026 – The college concluded its annual forum, held recently.'


class ScriptedResearch:
    is_mock = False

    def __init__(self, replies):
        self.replies = iter(replies)

    def complete(self, system, user):
        reply = next(self.replies)
        if isinstance(reply, ModelError):
            raise reply
        return json.dumps(reply)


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


def test_news_search_leaves_a_course_announcement_for_a_different_completed_event():
    announcement = 'Published 3 March 2026. The university will launch a compulsory AI course next academic year.'
    retrieval = Sources([announcement, announcement, NEW])
    model = ScriptedResearch([{'query': 'university AI course announcement'},
                              {'event': None, 'evidence_summary': []},
                              {'query': 'university AI policy news', 'alternative_query': 'university AI workshop held'},
                              selection('2026-06-18', NEW)])
    result = ResearchAgent(model=model, retriever=retrieval).run(
        {'query': 'Find one recent campus AI event.', 'event_window': WINDOW})
    assert retrieval.queries == ['university AI course announcement', 'university AI policy news',
                                 'university AI workshop held']
    assert _successful(result) and result['metadata']['verified_event']['quote'] == NEW


def test_event_search_does_not_count_three_article_translations_separately():
    announcement = 'Published 3 March 2026. The university will launch a compulsory AI course next academic year.'
    rows = [
        {'title': 'AI course announcement', 'url': f'https://example.org{locale}/news/new-course#1',
         'content': announcement}
        for locale in ('/zh-hant', '/zh-hans', '')
    ]
    rows.append({'title': 'Another technology story', 'url': 'https://example.org/news/other',
                 'content': 'A different program was covered in an interview.'})
    pages = DeepSeekRetrieval._pages(rows, 2, event_window=WINDOW)
    assert [page['title'] for page in pages] == ['AI course announcement', 'Another technology story']


def test_chinese_dated_sentence_does_not_inherit_a_neighbouring_announcement():
    quote = '校方於 2026 年 10 月 21 日在校內舉行人工智能與設計創新講座。'
    text = f'下學期即將開設相關課程。{quote}與會師生交流人工智能設計工具。'
    source = {'source_id': 'S1', 'title': '創新講座', 'text': text, 'final_url': 'https://example.org/forum'}
    [row] = occurrence_candidates([source], WINDOW)
    event = {'title': source['title'], 'quote': row['quote'], 'date': row['date'], 'source_id': 'S1'}
    assert verified_occurrence(event, [source], WINDOW)['date'] == '2026-10-21'
    assert row['quote'] == quote


@pytest.mark.parametrize('date_line', ['2026-07-14', '14 July 2026', 'Published on July 14, 2026'])
def test_publication_date_is_labeled_and_does_not_date_the_rollout(date_line):
    headline = 'The university announces a compulsory AI course'
    source = {'source_id': 'S1', 'title': headline, 'final_url': 'https://example.org/announcement',
              'text': headline + f'\n{date_line}\nThe course will launch in the next academic year.'}
    [picked] = occurrence_candidates([source], WINDOW)
    proof = verified_occurrence({'title': headline, **{
        key: picked[key] for key in ('date', 'quote', 'source_id')
    }}, [source], WINDOW)
    assert proof['date_basis'] == 'publication'
    assert proof['date'] == '2026-07-14'
    future = dict(source, title='The course will launch in the next academic year.', text=(
        '2026-07-14\nThe course will launch in the next academic year.'
    ))
    assert not occurrence_candidates([future], WINDOW)


def test_dated_announcement_can_mention_a_future_plan():
    quote = 'On June 18, 2026 the university announced a new course, which will launch next year.'
    source = {'source_id': 'S1', 'title': 'Curriculum update', 'text': quote,
              'final_url': 'https://example.org/update'}
    [picked] = occurrence_candidates([source], WINDOW)
    assert picked['date'] == '2026-06-18' and 'date_basis' not in picked


def test_event_search_tries_second_index_after_primary_only_finds_announcements():
    announcement = 'Published 3 March 2026. The university will launch a compulsory AI course next academic year.'
    primary = Sources([announcement, announcement, announcement])
    secondary = Sources([NEW])
    primary.run_event_fallback = secondary.run
    model = ScriptedResearch([{'query': 'university AI course announcement'},
                              {'event': None, 'evidence_summary': []},
                              {'query': 'university AI policy news', 'alternative_query': 'university AI workshop held'},
                              selection('2026-06-18', NEW)])
    result = ResearchAgent(model=model, retriever=primary).run(
        {'query': 'Find one recent campus AI event.', 'event_window': WINDOW})
    assert len(primary.queries) == 3
    assert secondary.queries == ['university AI workshop held "held on"']
    assert _successful(result) and result['metadata']['verified_event']['quote'] == NEW


def test_dated_summary_retries_timeout_with_the_same_sources():
    retrieval = Sources([NEW])
    model = ScriptedResearch([{'query': 'college forum'},
                              ModelError('MODEL_TIMEOUT', 'The research model timed out.'),
                              selection('2026-06-18', NEW)])
    result = ResearchAgent(model=model, retriever=retrieval).run(
        {'query': 'Find a recent event.', 'event_window': WINDOW})
    assert retrieval.queries == ['college forum']
    assert result['metadata']['model_calls'] == 3
    assert _successful(result)
    assert result['metadata']['verified_event']['quote'] == NEW


def test_fact_check_preserves_upstream_dated_excerpt_when_fresh_excerpt_omits_date():
    reference = {'source_id': 'S4', 'title': 'College technology forum', 'url': 'https://example.org/forum',
                 'final_url': 'https://example.org/forum', 'text': NEW, 'truncated': False, 'relevance_score': .9}
    retrieval = Sources(['The technology forum welcomed participants in the main hall.'])
    selected = selection('2026-06-18', NEW)
    upstream = dict(selected['event'], source_id='S4', source_url=reference['final_url'])
    model = ScriptedResearch([{'query': 'college forum'}, {'evidence_summary': selected['evidence_summary']}])
    result = ResearchAgent(model=model, retriever=retrieval).run(
        {'query': 'Check the selected event.', 'event_window': WINDOW}, reference_sources=(reference,),
        reference_event=upstream)
    assert _successful(result)
    assert result['metadata']['verified_event']['quote'] == NEW
    assert result['metadata']['sources_used'] == 1 and result['sources'][0]['source_id'] == 'S1'
    assert reference['source_id'] == 'S4'


@pytest.mark.parametrize('page,quoted', [(OLD, NEW), (PREVIEW, PREVIEW), (DATELINE, DATELINE)])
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
