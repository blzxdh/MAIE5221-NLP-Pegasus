"""Bounded recovery of real-world model failure shapes, using offline fixtures."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent2.research import MAX_MODEL_CALLS, ResearchAgent
from agent2.research_model import CamelResearchModel, ModelError


QUERY = json.dumps({'query': 'retrieval augmented generation evidence'})
SUMMARY = json.dumps({'evidence_summary': [
    {'statement': 'The fetched source describes retrieval.', 'citations': ['S1']}]})


class Model:
    name = 'offline-recovery-fixture'
    is_mock = True

    def __init__(self, *outputs):
        self.outputs = iter(outputs)
        self.calls = []

    def complete(self, system, user):
        self.calls.append((system, user))
        output = next(self.outputs)
        if isinstance(output, Exception):
            raise output
        return output


def retriever(*, partial=False):
    reader = Mock()
    reader.run.return_value = {
        'status': 'partial_success' if partial else 'success',
        'metadata': {'is_mock': False},
        'results': [{'title': 'Offline fetched fixture', 'url': 'https://example.org/source',
                     'final_url': 'https://example.org/source',
                     'text': 'This offline source describes retrieval.',
                     'truncated': False, 'relevance_score': 0.8}],
        'errors': [{'code': 'HTTP_ERROR', 'message': 'A second page failed.'}] if partial else [],
    }
    return reader


def test_full_recovery_budget_retries_only_failed_stages_without_refetching():
    model = Model(json.dumps({'query': 'x' * 501}), QUERY,
                  ModelError('MODEL_TIMEOUT', 'The model timed out.'),
                  json.dumps({'evidence_summary': [{'statement': 'Wrong citation', 'citations': ['S99']}]}),
                  SUMMARY)
    reader = retriever()
    result = ResearchAgent(model, reader).run({'query': 'What does retrieval do?', 'top_k': 2})
    assert result['status'] == 'success' and result['errors'] == []
    assert result['evidence_summary'][0]['citations'] == ['S1']
    assert result['metadata']['model_calls'] == len(model.calls) == MAX_MODEL_CALLS == 5
    reader.run.assert_called_once()
    assert reader.run.call_args.args[0]['query'] == json.loads(QUERY)['query']
    assert model.calls[0][1] == model.calls[1][1]
    assert model.calls[2][1] == model.calls[3][1] == model.calls[4][1]
    assert 'INVALID_QUERY_OUTPUT' in model.calls[1][0]
    assert 'MODEL_TIMEOUT' in model.calls[3][0]
    assert 'INVALID_SUMMARY_OUTPUT' in model.calls[4][0]
    from jsonschema import Draft202012Validator
    schema = Path(__file__).resolve().parents[1] / 'schemas/research_response.schema.json'
    Draft202012Validator(json.loads(schema.read_text())).validate(result)


@pytest.mark.parametrize('code', ['MODEL_TIMEOUT', 'MODEL_CONNECTION_ERROR', 'MODEL_RESPONSE_ERROR'])
def test_transient_query_failure_can_recover_within_two_attempts(code):
    model = Model(ModelError(code, 'Temporary model failure.'), QUERY, SUMMARY)
    result = ResearchAgent(model, retriever()).run({'query': 'Find retrieval evidence'})
    assert result['status'] == 'success'
    assert result['metadata']['model_calls'] == 3


@pytest.mark.parametrize('code', ['MODEL_CONFIG_ERROR', 'MODEL_INPUT_ERROR', 'MODEL_CLEANUP_ERROR', 'MODEL_ERROR'])
@pytest.mark.parametrize('stage', ['query', 'summary'])
def test_nonrecoverable_errors_stop_immediately(code, stage):
    failure = ModelError(code, 'Nonrecoverable model error.')
    model = Model(failure, QUERY, SUMMARY) if stage == 'query' else Model(QUERY, failure, SUMMARY)
    reader = retriever()
    result = ResearchAgent(model, reader).run({'query': 'Find retrieval evidence'})
    assert result['status'] == 'error'
    assert result['errors'][-1]['code'] == code
    assert result['metadata']['model_calls'] == (1 if stage == 'query' else 2)
    assert reader.run.call_count == (0 if stage == 'query' else 1)


def test_exhausted_query_retries_never_send_invalid_query_to_retriever():
    model = Model('not json', json.dumps({'query': 'x' * 501}), QUERY)
    reader = retriever()
    result = ResearchAgent(model, reader).run({'query': 'Find retrieval evidence'})
    assert result['errors'][-1]['code'] == 'INVALID_QUERY_OUTPUT'
    assert result['metadata']['model_calls'] == 2
    assert result['status'] == 'error' and not result['generated_query']
    reader.run.assert_not_called()


@pytest.mark.parametrize('citations', [[], ['S99'], ['S1', 'S1'], ['https://example.org/source']])
def test_summary_repair_never_accepts_bad_citations(citations):
    invalid = json.dumps({'evidence_summary': [{'statement': 'Finding', 'citations': citations}]})
    model = Model(QUERY, invalid, invalid, invalid, SUMMARY)
    reader = retriever()
    result = ResearchAgent(model, reader).run({'query': 'Find retrieval evidence'})
    assert result['status'] == 'error' and result['evidence_summary'] == []
    assert result['sources'] and result['errors'][-1]['code'] == 'INVALID_SUMMARY_OUTPUT'
    assert result['metadata']['model_calls'] == 4
    reader.run.assert_called_once()


def test_recovered_summary_preserves_partial_retrieval_failure():
    model = Model(QUERY, ModelError('MODEL_TIMEOUT', 'Timed out.'), SUMMARY)
    result = ResearchAgent(model, retriever(partial=True)).run({'query': 'Find retrieval evidence'})
    assert result['status'] == 'partial_success'
    assert [error['code'] for error in result['errors']] == ['HTTP_ERROR']
    assert result['metadata']['model_calls'] == 3


@pytest.mark.parametrize('fenced', [
    '```JSON\r\n%s\r\n```', '```json\n%s\n```', '```\r\n%s\r\n```',
])
def test_single_json_fences_preserve_json_validation(fenced):
    model = Model(fenced % QUERY, fenced % SUMMARY)
    result = ResearchAgent(model, retriever()).run({'query': 'Find retrieval evidence'})
    assert result['status'] == 'success' and result['metadata']['model_calls'] == 2


@pytest.mark.parametrize('wrapped', [
    'Explanation: %s', '```json\n%s\n```\nExplanation',
    '```json\n%s\n```\n```json\n{}\n```',
])
def test_surrounding_prose_and_multiple_objects_remain_invalid(wrapped):
    model = Model(wrapped % QUERY, wrapped % QUERY)
    reader = retriever()
    result = ResearchAgent(model, reader).run({'query': 'Find retrieval evidence'})
    assert result['status'] == 'error' and result['errors'][-1]['code'] == 'INVALID_QUERY_OUTPUT'
    reader.run.assert_not_called()


def test_repair_prompt_does_not_replay_raw_model_text_or_exception_message():
    private_marker = 'DO_NOT_REPLAY_PRIVATE_MODEL_TEXT'
    model = Model(QUERY, ModelError('MODEL_TIMEOUT', private_marker), private_marker, SUMMARY)
    reader = retriever()
    reader.run.return_value['results'][0]['text'] = 'x' * 4000
    result = ResearchAgent(model, reader).run({'query': 'Find evidence', 'context': 'c' * 10000})
    assert result['status'] == 'success'
    assert private_marker not in json.dumps(model.calls)
    assert private_marker not in json.dumps(result)
    assert len({call[1] for call in model.calls[1:]}) == 1
    assert all(len(system) <= 5000 and len(user) <= 40000 for system, user in model.calls)


def test_recovery_state_and_call_budget_are_per_task():
    model = Model('invalid', QUERY, SUMMARY, QUERY, SUMMARY)
    agent = ResearchAgent(model, retriever())
    first = agent.run({'task_id': 'first', 'query': 'First retrieval task'})
    second = agent.run({'task_id': 'second', 'query': 'Second retrieval task'})
    assert first['status'] == second['status'] == 'success'
    assert first['metadata']['model_calls'] == 3 and second['metadata']['model_calls'] == 2
    assert 'previous attempt' not in model.calls[3][0]
    assert 'First retrieval task' not in model.calls[3][1]


def test_json_escaped_input_over_model_budget_fails_without_retry_or_fetch():
    # 10,000 input characters are legal context, but JSON escapes can expand
    # them beyond the model's 40,000-character transport budget.
    reader = retriever()
    model = CamelResearchModel()
    model._backend = Mock(side_effect=AssertionError('No backend should be created'))
    result = ResearchAgent(model, reader).run({'query': 'Find evidence', 'context': '\x00' * 10000})
    assert result['status'] == 'error'
    assert result['errors'][-1]['code'] == 'MODEL_INPUT_ERROR'
    assert result['metadata']['model_calls'] == 1
    model._backend.assert_not_called()
    reader.run.assert_not_called()


def test_local_deepseek_recovery_keeps_provenance_and_validates_expanded_budget():
    from agent2.deepseek_research import DeepSeekResearchAgent
    from jsonschema import Draft202012Validator
    reader = retriever()
    reader.run.return_value['metadata']['provider'] = 'deepseek'
    row = reader.run.return_value['results'][0]
    row['final_url'] = None
    row['provenance'] = {'provider': 'deepseek', 'content_field': 'search.content',
                         'url_kind': 'provider_reported', 'final_url_verified': False}
    model = Model(json.dumps({'query': 'x' * 129}), QUERY,
                  ModelError('MODEL_TIMEOUT', 'Timed out.'), '{}', SUMMARY)
    result = DeepSeekResearchAgent(model, reader).run({'query': 'Find retrieval evidence'})
    assert result['status'] == 'success' and result['schema_version'] == '1.3'
    assert result['metadata']['model_calls'] == 5
    assert result['sources'][0]['final_url'] is None
    reader.run.assert_called_once()
    schema = Path(__file__).resolve().parents[1] / 'schemas/research_deepseek_response.schema.json'
    Draft202012Validator(json.loads(schema.read_text())).validate(result)
