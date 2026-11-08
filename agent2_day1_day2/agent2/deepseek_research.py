"""Explicit local research using provider-returned DeepSeek page content.

The remote service does not report a verified redirect destination. This v1.3
mode retains its reported source URL and an explicitly unknown final_url;
the original v1.2 direct-fetch and Docker paths remain separate.
"""

from collections.abc import Mapping
import math

from .ranking import canonical_url
from .research import QUERY_SYSTEM, ResearchAgent


_PROVENANCE = {
    'provider': 'deepseek',
    'content_field': 'search.content',
    'url_kind': 'provider_reported',
    'final_url_verified': False,
}


def _valid_provenance(value):
    # Equality alone would also accept numeric zero as the boolean marker.
    return (isinstance(value, dict) and set(value) == set(_PROVENANCE)
            and value.get('final_url_verified') is False
            and all(type(value.get(key)) is str and value[key] == expected
                    for key, expected in _PROVENANCE.items()
                    if key != 'final_url_verified'))


class DeepSeekResearchAgent(ResearchAgent):
    """Reuse the bounded two-call research loop in explicitly local mode.

    Only search.content evidence from the DeepSeek retriever is accepted.
    History is deliberately not configured: remotely obtained content does
    not establish whether the user's local page fetcher can reach a domain.
    """

    schema_version = '1.3'
    query_system = QUERY_SYSTEM.replace('500 characters', '128 characters')
    query_max_chars = 128

    def __init__(self, model=None, retriever=None):
        if retriever is None:
            from .deepseek_retrieval import DeepSeekRetrievalAgent
            retriever = DeepSeekRetrievalAgent()
        super().__init__(model=model, retriever=retriever, history=None)

    @staticmethod
    def _accept_retrieval(retrieved, response, limit):
        if not isinstance(retrieved, Mapping):
            raise ValueError('Invalid retrieval response')
        status = retrieved.get('status')
        if status not in {'success', 'partial_success', 'no_results', 'error'}:
            raise ValueError('Invalid retrieval status')
        response['metadata']['retrieval_status'] = status
        metadata = retrieved.get('metadata')
        if not isinstance(metadata, Mapping) or metadata.get('is_mock') is not False:
            response['errors'].append({
                'code': 'MOCK_EVIDENCE_REJECTED',
                'message': 'Research requires non-mock provider-returned page content.'})
            return
        if metadata.get('provider') != 'deepseek':
            response['errors'].append({
                'code': 'RETRIEVAL_PROVIDER_MISMATCH',
                'message': 'This local research mode requires the DeepSeek retrieval provider.'})
            return
        rows, errors = retrieved.get('results'), retrieved.get('errors')
        if not isinstance(rows, list) or len(rows) > 20 or not isinstance(errors, list):
            raise ValueError('Invalid retrieval fields')
        for error in errors[:40]:
            code = error.get('code') if isinstance(error, Mapping) else None
            if not isinstance(code, str) or not code.isidentifier() or len(code) > 80:
                code = 'RETRIEVAL_ERROR'
            response['errors'].append({
                'code': code, 'message': 'The DeepSeek retrieval stage reported an error.'})
        if status in {'error', 'no_results'}:
            if status == 'error' and not response['errors']:
                response['errors'].append({
                    'code': 'RETRIEVAL_ERROR', 'message': 'The retrieval stage failed.'})
            return
        if status == 'partial_success' and not response['errors']:
            response['errors'].append({
                'code': 'PARTIAL_RETRIEVAL', 'message': 'Only part of the retrieval stage succeeded.'})
        seen = set()
        for row in rows:
            if len(response['sources']) >= limit:
                break
            if not isinstance(row, Mapping):
                response['errors'].append({
                    'code': 'INVALID_SOURCE', 'message': 'Skipped invalid provider-returned content.'})
                continue
            valid = all(isinstance(row.get(key), str) for key in ('title', 'url', 'text'))
            valid = valid and len(row['url']) <= 4096
            valid = valid and 'final_url' in row and row['final_url'] is None
            valid = valid and _valid_provenance(row.get('provenance'))
            score = row.get('relevance_score')
            valid = valid and type(row.get('truncated')) is bool and type(score) in (int, float)
            valid = valid and math.isfinite(score) and 0 <= score <= 1
            key = canonical_url(row.get('url')) if valid else None
            valid = valid and bool(row['title'].strip()) and bool(row['text'].strip()) and key is not None
            if not valid:
                response['errors'].append({
                    'code': 'INVALID_SOURCE', 'message': 'Skipped invalid provider-returned content.'})
                continue
            if key in seen:
                continue
            seen.add(key)
            text = row['text'].strip()
            response['sources'].append({
                'source_id': f"S{len(response['sources']) + 1}",
                'title': row['title'].strip()[:500], 'url': row['url'],
                'final_url': None, 'text': text[:4000],
                'truncated': row['truncated'] or len(text) > 4000,
                'relevance_score': score, 'provenance': dict(_PROVENANCE)})
        response['metadata']['sources_used'] = len(response['sources'])
        if not response['sources'] and not response['errors']:
            response['errors'].append({
                'code': 'NO_READABLE_SOURCES',
                'message': 'Search returned no readable provider page content.'})

    def _finish(self, response, started, observations):
        response['metadata']['retrieval_provider'] = 'deepseek'
        response['metadata']['execution_mode'] = 'local'
        return super()._finish(response, started, observations)
