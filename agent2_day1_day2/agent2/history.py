"""Bounded research history and conservative domain-ordering hints.

History changes candidate order only within a relevance tie. It is neither a
source-trust score nor permission to visit a URL. Page validation still applies.
Only origins are retained for sources; page text, URL paths and error messages
are not stored. Recognisable credentials in queries are redacted as a precaution.
"""

from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import ipaddress
from itertools import islice
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid
from urllib.parse import urlsplit

from .ranking import _terms, canonical_url


class HistoryError(Exception):
    """History is unavailable; callers may continue without learned hints."""


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
_FILENAME = 'agent2_history.json'
_MAX_BYTES = 2_000_000
_STATUSES = {'success', 'partial_success', 'no_results', 'error'}


def _origin(value):
    if not isinstance(value, str) or len(value) > 4096 or canonical_url(value) is None:
        return None
    parts = urlsplit(value)
    host = parts.hostname.rstrip('.').encode('idna').decode('ascii').lower()
    try:
        address = ipaddress.ip_address(host)
        if not address.is_global or address.is_multicast:
            return None
    except ValueError:
        if '.' not in host or host.endswith(('.localhost', '.local', '.internal')):
            return None
    authority = f'[{host}]' if ':' in host else host
    port = parts.port
    if port not in (None, 80, 443):
        return None
    if port is not None and port != (443 if parts.scheme == 'https' else 80):
        authority += f':{port}'
    return {'domain': host, 'origin': f'{parts.scheme}://{authority}/'}


def _query(value):
    if not isinstance(value, str):
        return ''
    value = re.sub(r'https?://[^\s]+', lambda m: (_origin(m.group()) or {}).get('origin', '[URL]'), value, flags=re.I)
    value = re.sub(r'(?i)\b(?:bearer\s+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;]+',
                   '[REDACTED]', value)
    value = re.sub(r'\b(?:sk|ghp|github_pat)[-_][A-Za-z0-9_-]{8,}\b', '[REDACTED]', value)
    return ' '.join(value.split())[:500]


def _code(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', value) else 'FETCH_ERROR'


def _metrics(records):
    count = len(records)
    completed = sum(record['success'] for record in records)
    return {'recorded_tasks': count, 'completed_tasks': completed,
            'task_completion_rate': completed / count if count else 0.0,
            'mean_execution_time': sum(record['execution_time'] for record in records) / count if count else 0.0,
            'mock_tasks': sum(record['is_mock'] for record in records)}


class HistoryStore:
    """Store at most ``max_entries`` research attempts under a trusted root.

    Each read/write takes a process lock as well as an in-process lock. POSIX
    paths are traversed with directory descriptors and O_NOFOLLOW. On Windows,
    existing links are rejected; the root must not be writable by untrusted
    processes. Corrupt/oversized history is left untouched and raises HistoryError.

    Completion means success/partial_success with sources and cited findings.
    Metrics describe the retained window, including model/setup failures. The
    planner ignores mock records and records older than 30 days; hints use only
    the 20 most recent records with overlapping query terms. No domain is banned.
    """

    def __init__(self, root, max_entries=100, *, clock=None):
        if type(max_entries) is not int or not 1 <= max_entries <= 200:
            raise ValueError('max_entries must be an integer from 1 to 200.')
        self.root = Path(os.path.abspath(os.fspath(root)))
        self.path = self.root / _FILENAME
        self.max_entries = max_entries
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        with _LOCKS_GUARD:
            self._thread_lock = _LOCKS.setdefault(str(self.root), threading.RLock())

    @contextmanager
    def _directory(self):
        """Anchor operations to a directory without following path components."""
        descriptor = None
        try:
            if os.name == 'posix':
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                descriptor = os.open(self.root.anchor, flags)
                for part in self.root.parts[1:]:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                    child = os.open(part, flags, dir_fd=descriptor)
                    os.close(descriptor)
                    descriptor = child
            else:
                for part in reversed((self.root, *self.root.parents)):
                    if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
                        raise HistoryError('History paths must not be symbolic links.')
                    part.mkdir(exist_ok=True, mode=0o700)
            yield descriptor
        except (OSError, ValueError):
            raise HistoryError('History storage is unavailable.') from None
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _open(self, name, flags, directory, mode=0o600):
        if directory is not None:
            descriptor = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode, dir_fd=directory)
        else:
            path = self.root / name
            if path.is_symlink():
                raise HistoryError('History paths must not be symbolic links.')
            descriptor = os.open(path, flags, mode)
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            os.close(descriptor)
            raise HistoryError('History files must be private regular files.')
        return descriptor

    @contextmanager
    def _locked(self):
        with self._thread_lock, self._directory() as directory:
            # macOS openat(O_CREAT) can report ENOENT when processes race to
            # create the same file. Split creation from opening an existing
            # lock, retaining the anchored path and all _open safety checks.
            # Never unlink the lock: every writer must lock the same inode.
            try:
                descriptor = self._open('.agent2_history.lock', os.O_CREAT | os.O_EXCL | os.O_RDWR, directory)
            except FileExistsError:
                descriptor = self._open('.agent2_history.lock', os.O_RDWR, directory)
            acquired = False
            try:
                deadline = time.monotonic() + 5
                if os.name == 'nt':
                    import msvcrt
                    if os.fstat(descriptor).st_size == 0:
                        os.write(descriptor, b'0')
                else:
                    import fcntl
                while not acquired:
                    try:
                        if os.name == 'nt':
                            os.lseek(descriptor, 0, os.SEEK_SET)
                            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                        else:
                            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        acquired = True
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise HistoryError('History is busy.') from None
                        time.sleep(0.01)
                yield directory
            finally:
                if acquired:
                    if os.name == 'nt':
                        os.lseek(descriptor, 0, os.SEEK_SET)
                        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)

    def _read(self, directory):
        try:
            descriptor = self._open(_FILENAME, os.O_RDONLY, directory)
        except FileNotFoundError:
            return []
        with os.fdopen(descriptor, 'r', encoding='utf-8') as stream:
            if os.fstat(stream.fileno()).st_size > _MAX_BYTES:
                raise HistoryError('History exceeds its size limit.')
            try:
                payload = stream.read(_MAX_BYTES + 1)
                if len(payload.encode('utf-8')) > _MAX_BYTES:
                    raise HistoryError('History exceeds its size limit.')
                value = json.loads(payload)
            except (ValueError, UnicodeError, RecursionError):
                raise HistoryError('History is not valid JSON.') from None
        if (not isinstance(value, dict) or value.get('schema_version') != '1.0'
                or not isinstance(value.get('records'), list) or len(value['records']) > 200):
            raise HistoryError('History has an unsupported format.')
        records = value['records']
        try:
            for row in records:
                if (not isinstance(row, dict) or row['status'] not in _STATUSES
                        or type(row['success']) is not bool or type(row['is_mock']) is not bool
                        or type(row['execution_time']) not in (int, float)
                        or not math.isfinite(row['execution_time']) or row['execution_time'] < 0
                        or not isinstance(row['query'], str) or len(row['query']) > 500
                        or not isinstance(row['generated_query'], str) or len(row['generated_query']) > 500
                        or not isinstance(row['outcomes'], list) or len(row['outcomes']) > 20):
                    raise ValueError
                stamp = datetime.fromisoformat(row['recorded_at'])
                if stamp.tzinfo is None:
                    raise ValueError
                for outcome in row['outcomes']:
                    origin = _origin(outcome['origin'])
                    if (not origin or origin['domain'] != outcome['domain']
                            or origin['origin'] != outcome['origin']
                            or type(outcome['success']) is not bool
                            or outcome['error_code'] != (None if outcome['success'] else _code(outcome['error_code']))):
                        raise ValueError
        except (KeyError, TypeError, ValueError):
            raise HistoryError('History contains invalid records.') from None
        return records[-self.max_entries:]

    def _write(self, records, directory):
        name = f'.agent2_history.{uuid.uuid4().hex}.tmp'
        payload = json.dumps({'schema_version': '1.0', 'records': records,
                              'metrics': _metrics(records)}, ensure_ascii=False,
                             allow_nan=False, indent=2).encode('utf-8')
        if len(payload) > _MAX_BYTES:
            raise HistoryError('History exceeds its size limit.')
        try:
            descriptor = self._open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, directory)
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if directory is None:
                os.replace(self.root / name, self.path)
            else:
                os.replace(name, _FILENAME, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
        finally:
            try:
                if directory is None:
                    (self.root / name).unlink()
                else:
                    os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass

    def record(self, response, observations=()):
        """Append one finished research attempt; never persist raw page bodies."""
        if not isinstance(response, Mapping):
            raise HistoryError('A research response is required.')
        status = response.get('status')
        elapsed = response.get('execution_time')
        if status not in _STATUSES or type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
            raise HistoryError('The research result is invalid.')
        sources = response.get('sources') or []
        summary = response.get('evidence_summary') or []
        valid_ids = {source.get('source_id') for source in sources if isinstance(source, Mapping)
                     and isinstance(source.get('source_id'), str)}
        cited = bool(summary) and all(isinstance(finding, Mapping)
                     and isinstance(finding.get('statement'), str) and finding['statement'].strip()
                     and isinstance(finding.get('citations'), list) and finding['citations']
                     and all(isinstance(item, str) and item in valid_ids for item in finding['citations'])
                     for finding in summary)
        completed = status in {'success', 'partial_success'} and bool(sources) and bool(cited)
        events = []
        for value in islice(observations, 20):
            if not isinstance(value, Mapping) or type(value.get('success')) is not bool:
                continue
            origin = _origin(value.get('url'))
            if origin:
                events.append({**origin, 'success': value['success'],
                               'error_code': None if value['success'] else _code(value.get('error_code'))})
        # Injected retrievers may not provide observations; source origins still
        # represent readable evidence, even when the later summary failed.
        observed = {event['origin'] for event in events if event['success']}
        for source in sources[:5]:
            if not isinstance(source, Mapping):
                continue
            origin = _origin(source.get('final_url') or source.get('url'))
            if origin and origin['origin'] not in observed and len(events) < 20:
                events.append({**origin, 'success': True, 'error_code': None})
                observed.add(origin['origin'])
        row = {'recorded_at': self.clock().astimezone(timezone.utc).isoformat(),
               'query': _query(response.get('query')), 'generated_query': _query(response.get('generated_query')),
               'status': status, 'success': completed, 'execution_time': float(elapsed),
               'is_mock': response.get('metadata', {}).get('is_mock') is not False,
               'error_codes': [_code(e.get('code')) for e in response.get('errors', [])[:40] if isinstance(e, Mapping)],
               'source_count': min(len(sources), 5), 'outcomes': events}
        with self._locked() as directory:
            records = self._read(directory)
            records.append(row)
            self._write(records[-self.max_entries:], directory)

    def plan(self, query):
        """Return temporary domain hints from recent, related non-mock attempts."""
        with self._locked() as directory:
            records = self._read(directory)
        terms = _terms(_query(query))
        now = self.clock().astimezone(timezone.utc)
        cutoff = now - timedelta(days=30)
        recent = []
        for row in reversed(records):
            timestamp = datetime.fromisoformat(row['recorded_at'])
            if row['is_mock'] or timestamp < cutoff or timestamp > now + timedelta(minutes=5):
                continue
            past = _terms(row['query']) | _terms(row['generated_query'])
            overlap = len(terms & past)
            if not terms or not past or overlap / len(terms | past) < 0.25:
                continue
            if overlap < min(2, len(terms)):
                continue
            recent.append(row)
            if len(recent) == 20:
                break
        domain_outcomes = {}
        for row in recent:
            per_domain = {}
            for event in row['outcomes']:
                # A readable page means this domain is accessible despite any
                # sibling URL failures; count each domain once per attempt.
                domain = event['domain']
                per_domain[domain] = per_domain.get(domain, False) or event['success']
            for domain, success in per_domain.items():
                seen = domain_outcomes.setdefault(domain, [])
                if len(seen) < 3:
                    seen.append(success)
        preferred, lowered = [], []
        for domain, outcomes in domain_outcomes.items():
            score = sum(1 if value else -1 for value in outcomes)
            if score > 0:
                preferred.append(domain)
            elif score < 0:
                lowered.append(domain)
        return {'preferred_domains': sorted(preferred)[:10],
                'deprioritized_domains': sorted(lowered)[:10], 'episodes_considered': len(recent)}

    def snapshot(self):
        """Read validated records and recomputed metrics for inspection/tests."""
        with self._locked() as directory:
            records = self._read(directory)
        return {'schema_version': '1.0', 'records': records, 'metrics': _metrics(records)}

    def metrics(self):
        return self.snapshot()['metrics']
