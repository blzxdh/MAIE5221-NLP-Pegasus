"""Day 3–4 pipeline: search, read public pages, deduplicate, and rank."""

from collections.abc import Mapping
import math
from time import perf_counter

from .models import SearchRequest
from .pages import PageFetcher
from .ranking import deduplicate_results, rank_results
from .search import WebSearchAgent


class RetrievalAgent:
    """Return fetched evidence (v1.1); WebSearchAgent's v1.0 stays unchanged.

    At most 20 candidates are searched and read sequentially. Page text is
    untrusted source material, never an instruction to the calling agent.
    """

    def __init__(self, provider=None, *, fetcher=None, timeout=10,
                 max_retries=1, max_chars=4000, candidate_limit=20):
        self.searcher = WebSearchAgent(provider, timeout, max_retries)
        self.fetcher = fetcher if fetcher is not None else PageFetcher(
            timeout=timeout, max_chars=max_chars)
        self.candidate_limit = candidate_limit
        self.max_chars = max_chars

    def run(self, task: Mapping) -> dict:
        started = perf_counter()
        try:
            request = SearchRequest.from_mapping(task)
        except ValueError:
            response = self.searcher.run(task)
            return self._finish(response, started)
        if (type(self.candidate_limit) is not int or not request.top_k <= self.candidate_limit <= 20
                or type(self.max_chars) is not int or not 1 <= self.max_chars <= 100000
                or type(self.searcher.timeout) not in (int, float)
                or not math.isfinite(self.searcher.timeout) or not 0 < self.searcher.timeout <= 60
                or type(self.searcher.max_retries) is not int or not 0 <= self.searcher.max_retries <= 2):
            response = self.searcher.run({})
            response.update(task_id=request.task_id, query=request.query)
            response['errors'] = [{'code': 'INVALID_CONFIG', 'message':
                'Use candidate_limit in [top_k, 20], max_chars in [1, 100000], timeout in (0, 60], and max_retries in [0, 2].'}]
            return self._finish(response, started)
        if self.searcher.provider.is_mock:
            response = self.searcher.run({})
            response.update(task_id=request.task_id, query=request.query)
            response['errors'] = [{'code': 'MOCK_FETCH_DISABLED', 'message':
                'Demo search URLs are fixtures and must not be fetched.'}]
            return self._finish(response, started)
        # Request spare candidates so duplicates and failed pages can be removed.
        candidate_count = min(self.candidate_limit, request.top_k * 2)
        response = self.searcher.run({
            'task_id': request.task_id, 'query': request.query,
            'context': request.context, 'top_k': candidate_count})
        response['metadata']['requested_top_k'] = request.top_k
        self._extend_metadata(response)
        response['metadata']['candidate_limit'] = candidate_count
        candidates, stats = deduplicate_results(response['results'])
        response['metadata'].update(stats)
        pages = []
        for candidate in candidates:
            response['metadata']['pages_attempted'] += 1
            try:
                page = self.fetcher.fetch(candidate['url'])
                if not isinstance(page, Mapping):
                    raise ValueError('Invalid page response')
                if page.get('status') != 'success':
                    error = page.get('error') or {}
                    code = error.get('code', 'FETCH_ERROR')
                    # Codes are safe identifiers; raw transport messages stay private.
                    if not isinstance(code, str) or not code.isidentifier() or len(code) > 80:
                        code = 'FETCH_ERROR'
                    response['errors'].append({'code': code, 'message':
                        f"Could not read search candidate {response['metadata']['pages_attempted']}."})
                    continue
                text = page.get('text')
                if not isinstance(text, str) or not text.strip():
                    response['errors'].append({'code': 'EMPTY_PAGE', 'message': 'Skipped an empty page.'})
                    continue
                title = page.get('title')
                final_url = page.get('final_url')
                if not isinstance(final_url, str) or type(page.get('truncated')) is not bool:
                    raise ValueError('Invalid page fields')
                pages.append({**candidate,
                    'title': title.strip() if isinstance(title, str) and title.strip() else candidate['title'],
                    'final_url': final_url, 'text': text.strip()[:self.max_chars],
                    'truncated': page['truncated'] or len(text.strip()) > self.max_chars})
                response['metadata']['pages_succeeded'] += 1
            except Exception:
                response['errors'].append({'code': 'FETCH_ERROR', 'message': 'Page reader failed unexpectedly.'})
        pages, post_stats = deduplicate_results(pages)
        for key, value in post_stats.items():
            response['metadata'][key] += value
        if response['metadata']['invalid_removed']:
            response['errors'].append({'code': 'INVALID_RESULT', 'message': 'Skipped invalid result URLs or fields.'})
        response['results'] = rank_results(request.query, pages, request.top_k)
        response['status'] = ('partial_success' if response['errors'] else 'success') if response['results'] else (
            'error' if response['errors'] else 'no_results')
        return self._finish(response, started)

    @staticmethod
    def _extend_metadata(response):
        for key in ('candidate_limit', 'pages_attempted', 'pages_succeeded',
                    'duplicates_removed', 'invalid_removed'):
            response['metadata'].setdefault(key, 0)
        response['metadata'].update(ranking='weighted_term_coverage', content_is_untrusted=True)

    def _finish(self, response, started):
        response['schema_version'] = '1.1'
        self._extend_metadata(response)
        response['execution_time'] = perf_counter() - started
        return response


def retrieve_pages(query, top_k=5, **options):
    """Search and return ranked page text with source URLs and safe failures."""
    return RetrievalAgent(**options).run({'query': query, 'top_k': top_k})
