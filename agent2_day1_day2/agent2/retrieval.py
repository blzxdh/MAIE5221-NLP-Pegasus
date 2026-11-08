"""Search, read public pages, deduplicate, and rank within a soft time budget."""

from collections.abc import Mapping
import math
from time import perf_counter
from urllib.parse import urlsplit

from .models import SearchRequest
from .pages import PageFetcher
from .providers import ProviderError
from .ranking import canonical_url, deduplicate_results, rank_results
from .search import WebSearchAgent


_RETRYABLE_PAGE_ERRORS = {"TIMEOUT", "DNS_ERROR", "HTTP_TRANSIENT_ERROR"}
_BUDGET_ERROR = {"code": "BUDGET_EXHAUSTED", "message": "The retrieval time budget was exhausted."}


class _BudgetedProvider:
    """Bound each provider attempt without mutating a shared search adapter."""

    def __init__(self, provider, deadline):
        self.provider = provider
        self.deadline = deadline
        self.name, self.backend, self.is_mock = provider.name, provider.backend, provider.is_mock

    def search(self, query, top_k, timeout):
        remaining = self.deadline - perf_counter()
        if remaining <= 0:
            raise ProviderError(**_BUDGET_ERROR)
        return self.provider.search(query, top_k, min(timeout, remaining))


def _page_error(page):
    error = page.get("error") if isinstance(page, Mapping) else None
    code = error.get("code") if isinstance(error, Mapping) else None
    if not isinstance(code, str) or not code.isidentifier() or len(code) > 80:
        return "FETCH_ERROR"
    return code


def _history_order(query, candidates, plan):
    """Historical readability only breaks ties in lexical relevance."""
    if not isinstance(plan, Mapping):
        raise ValueError("Invalid history plan")
    preferred, deprioritized = plan.get("preferred_domains", []), plan.get("deprioritized_domains", [])
    if any(not isinstance(values, list) or len(values) > 100
           or any(not isinstance(value, str) or len(value) > 253 for value in values)
           for values in (preferred, deprioritized)):
        raise ValueError("Invalid history domains")
    preferred, deprioritized = set(preferred), set(deprioritized)
    if not candidates or not (preferred or deprioritized):
        return candidates
    ranked = rank_results(query, candidates, len(candidates))

    def order(row):
        host = (urlsplit(row["url"]).hostname or "").rstrip(".").lower()
        priority = 1 if host in deprioritized else (-1 if host in preferred else 0)
        return -row["relevance_score"], priority

    return sorted(ranked, key=order)


class RetrievalAgent:
    """Return v1.1 fetched evidence; v1.0 search remains unchanged.

    At most 20 candidates are read sequentially, with bounded retries for
    transient failures. ``total_timeout`` is a scheduling deadline, not a host
    process kill: an OS DNS lookup or an injected provider may overrun it.
    The sandbox worker supplies the separate hard execution timeout.
    """

    def __init__(self, provider=None, *, fetcher=None, timeout=10,
                 max_retries=1, max_chars=4000, candidate_limit=20,
                 page_retries=1, total_timeout=60, history=None):
        self.searcher = WebSearchAgent(provider, timeout, max_retries)
        self.fetcher = fetcher if fetcher is not None else PageFetcher(
            timeout=timeout, max_chars=max_chars)
        self.candidate_limit = candidate_limit
        self.max_chars = max_chars
        self.page_retries = page_retries
        self.total_timeout = total_timeout
        self.history = history

    def run(self, task: Mapping, *, observations=None) -> dict:
        """Append actual candidate outcomes to a caller-owned list if supplied.

        Retries produce one final observation per candidate. Unattempted pages
        do not count as site failures; raw transport messages never enter it.
        """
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
                or type(self.searcher.max_retries) is not int or not 0 <= self.searcher.max_retries <= 2
                or type(self.page_retries) is not int or not 0 <= self.page_retries <= 2
                or type(self.total_timeout) not in (int, float)
                or not math.isfinite(self.total_timeout) or not 0 < self.total_timeout <= 300
                or (observations is not None and not isinstance(observations, list))):
            response = self.searcher.run({})
            response.update(task_id=request.task_id, query=request.query)
            response['errors'] = [{'code': 'INVALID_CONFIG', 'message':
                'Invalid candidate, text, retry, timeout, or observation configuration.'}]
            return self._finish(response, started)
        if self.searcher.provider.is_mock:
            response = self.searcher.run({})
            response.update(task_id=request.task_id, query=request.query)
            response['errors'] = [{'code': 'MOCK_FETCH_DISABLED', 'message':
                'Demo search URLs are fixtures and must not be fetched.'}]
            return self._finish(response, started)
        deadline = started + self.total_timeout
        candidate_count = min(self.candidate_limit, request.top_k * 2)
        # A local wrapper rechecks the remaining budget on every search retry.
        searcher = WebSearchAgent(_BudgetedProvider(self.searcher.provider, deadline),
                                 self.searcher.timeout, self.searcher.max_retries)
        response = searcher.run({
            'task_id': request.task_id, 'query': request.query,
            'context': request.context, 'top_k': candidate_count})
        response['metadata']['requested_top_k'] = request.top_k
        self._extend_metadata(response)
        response['metadata']['candidate_limit'] = candidate_count
        if perf_counter() >= deadline:
            self._budget_error(response)
        candidates, stats = deduplicate_results(response['results'])
        response['metadata'].update(stats)
        if self.history is not None:
            try:
                candidates = _history_order(request.query, candidates, self.history.plan(request.query))
            except Exception:
                response['errors'].append({'code': 'HISTORY_READ_ERROR', 'message':
                    'Search history could not be used; default candidate order was retained.'})
        pages = []
        for candidate in candidates:
            if perf_counter() >= deadline:
                self._budget_error(response)
                break
            response['metadata']['pages_attempted'] += 1
            code, succeeded, final_url = 'FETCH_ERROR', False, candidate['url']
            try:
                page = self._fetch(candidate['url'], deadline)
                if not isinstance(page, Mapping):
                    raise ValueError('Invalid page response')
                if page.get('status') != 'success':
                    code = _page_error(page)
                    response['errors'].append({'code': code, 'message':
                        f"Could not read search candidate {response['metadata']['pages_attempted']}."})
                else:
                    text = page.get('text')
                    if not isinstance(text, str) or not text.strip():
                        code = 'EMPTY_PAGE'
                        response['errors'].append({'code': code, 'message': 'Skipped an empty page.'})
                    else:
                        title = page.get('title')
                        final_url = page.get('final_url')
                        if not isinstance(final_url, str) or type(page.get('truncated')) is not bool:
                            raise ValueError('Invalid page fields')
                        if canonical_url(final_url) is None:
                            code = 'INVALID_RESULT'
                            response['metadata']['invalid_removed'] += 1
                        else:
                            pages.append({**candidate,
                                'title': title.strip() if isinstance(title, str) and title.strip() else candidate['title'],
                                'final_url': final_url, 'text': text.strip()[:self.max_chars],
                                'truncated': page['truncated'] or len(text.strip()) > self.max_chars})
                            response['metadata']['pages_succeeded'] += 1
                            succeeded, code = True, ''
            except Exception:
                response['errors'].append({'code': 'FETCH_ERROR', 'message': 'Page reader failed unexpectedly.'})
            if observations is not None and code != 'BUDGET_EXHAUSTED':
                observations.append({'url': candidate['url'], 'success': succeeded, 'error_code': code})
                # A redirect's actual domain is useful history too, but never
                # label an invalid destination or a failed request as success.
                if succeeded and canonical_url(final_url) != canonical_url(candidate['url']):
                    observations.append({'url': final_url, 'success': True, 'error_code': ''})
            if perf_counter() >= deadline:
                self._budget_error(response)
                break
        pages, post_stats = deduplicate_results(pages)
        for key, value in post_stats.items():
            response['metadata'][key] += value
        if response['metadata']['invalid_removed']:
            response['errors'].append({'code': 'INVALID_RESULT', 'message': 'Skipped invalid result URLs or fields.'})
        response['results'] = rank_results(request.query, pages, request.top_k)
        response['status'] = ('partial_success' if response['errors'] else 'success') if response['results'] else (
            'error' if response['errors'] else 'no_results')
        return self._finish(response, started)

    def _fetch(self, url, deadline):
        for attempt in range(self.page_retries + 1):
            if perf_counter() >= deadline:
                return {'status': 'error', 'error': dict(_BUDGET_ERROR)}
            try:
                page = (self.fetcher.fetch(url, deadline=deadline) if isinstance(self.fetcher, PageFetcher)
                        else self.fetcher.fetch(url))
            except TimeoutError:
                page = {'status': 'error', 'error': {'code': 'TIMEOUT'}}
            except Exception:
                # Unknown transport failures are not retried blindly.
                page = {'status': 'error', 'error': {'code': 'FETCH_ERROR'}}
            if (not isinstance(page, Mapping) or page.get('status') == 'success'
                    or _page_error(page) not in _RETRYABLE_PAGE_ERRORS
                    or attempt == self.page_retries or perf_counter() >= deadline):
                return page
        raise AssertionError('Unreachable retry state')

    @staticmethod
    def _budget_error(response):
        if not any(error['code'] == 'BUDGET_EXHAUSTED' for error in response['errors']):
            response['errors'].append(dict(_BUDGET_ERROR))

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
