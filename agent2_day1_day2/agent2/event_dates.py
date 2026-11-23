"""Validate the occurrence date of a selected event against its fetched quotation."""
import re
from datetime import date
from urllib.parse import urlsplit, urlunsplit

from .ranking import canonical_url

_DATE_PATTERNS = (
    r'(?<!\d)(20\d{2})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})(?:\s*日)?(?!\d)',
)
_MONTH = r'Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?'
_ANNOUNCEMENT = re.compile(
    r'\b(?:will (?:be held|take place|hold|host|open|launch|sign|start)|upcoming|scheduled to|registration opens|open for sign-ups)\b'
    r'|[将將](?:于|於|在|会|會|推出|發布|发布|新增|成立|举办|舉辦)|即将|即將|拟于|擬於', re.IGNORECASE)
_OCCURRENCE = re.compile(
    r'\b(?:held|hosted|took place|opened|launched|participated|signed|welcomed|gathered|concluded|'
    r'announced|introduced|unveiled|established)\b'
    r'|舉辦|举办|举行|舉行|簽署|签署|開幕|开幕|閉幕|闭幕|揭幕|推出|新增|發布|发布|成立', re.IGNORECASE)
_RELEASE = re.compile(r'\b(?:announc(?:ed|es)|launch(?:ed|es)|introduc(?:ed|es)|unveil(?:ed|s)|'
                      r'establish(?:ed|es))\b|宣布|新增|推出|發布|发布|成立', re.IGNORECASE)
_DATE_LINE = re.compile(r'(?:published(?:\s+on)?|发布日期|發布日期|發佈日期)?\s*[:：]?\s*'
                        rf'(?:20\d{{2}}\s*[-/年]\s*\d{{1,2}}\s*[-/月]\s*\d{{1,2}}\s*日?|'
                        rf'(?:{_MONTH})\.?\s+\d{{1,2}},?\s+20\d{{2}}|'
                        rf'\d{{1,2}}\s+(?:{_MONTH})\.?,?\s+20\d{{2}})', re.IGNORECASE)
_MONTHS = 'jan feb mar apr may jun jul aug sep oct nov dec'.split()
_SENTENCE = re.compile(r'(?<=[。！？])\s*|(?<=[.!?])\s+|\n')
_NEWS_LOCALE = re.compile(r'^/(?:en|zh|zh-hans|zh-hant|zh-cn|zh-hk|zh-tw)(?=/)', re.IGNORECASE)


def event_source_key(url):
    """Translations on the same site and article path count as one source."""
    canonical = canonical_url(url)
    if canonical is None:
        return None
    parts = urlsplit(canonical)
    path = _NEWS_LOCALE.sub('', parts.path).rstrip('/') or '/'
    return urlunsplit(parts._replace(path=path))


def dates_in(text):
    dates = set()

    def add(year, month, day):
        try:
            dates.add(date(int(year), int(month), int(day)).isoformat())
        except ValueError:
            pass

    for pattern in _DATE_PATTERNS:
        for year, month, day in re.findall(pattern, text):
            add(year, month, day)
    for month, day, year in re.findall(rf'\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(20\d{{2}})\b', text, re.I):
        add(year, _MONTHS.index(month[:3].lower()) + 1, day)
    for day, month, year in re.findall(rf'\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\.?[,]?\s+(20\d{{2}})\b', text, re.I):
        add(year, _MONTHS.index(month[:3].lower()) + 1, day)
    for month, first, last, year in re.findall(
            rf'\b({_MONTH})\.?\s+(\d{{1,2}})\s*(?:[-–—]|to|and)\s*(\d{{1,2}}),?\s+(20\d{{2}})\b', text, re.I):
        add(year, _MONTHS.index(month[:3].lower()) + 1, first)
        add(year, _MONTHS.index(month[:3].lower()) + 1, last)
    for first, last, month, year in re.findall(
            rf'\b(\d{{1,2}})\s*(?:[-–—]|to|and)\s*(\d{{1,2}})\s+({_MONTH})\.?,?\s+(20\d{{2}})\b', text, re.I):
        add(year, _MONTHS.index(month[:3].lower()) + 1, first)
        add(year, _MONTHS.index(month[:3].lower()) + 1, last)
    # Headlines frequently put the edition year before a day/month span.
    # Use an in-sentence year only when there is exactly one candidate year.
    for sentence in _SENTENCE.split(text):
        years = set(re.findall(r'\b20\d{2}\b', sentence))
        if len(years) == 1:
            for day, month in re.findall(rf'\b(\d{{1,2}})\s+({_MONTH})\b', sentence, re.I):
                add(next(iter(years)), _MONTHS.index(month[:3].lower()) + 1, day)
            for first, last, month in re.findall(
                    rf'\b(\d{{1,2}})\s+(?:and|to)\s+(\d{{1,2}})\s+({_MONTH})\b', sentence, re.I):
                add(next(iter(years)), _MONTHS.index(month[:3].lower()) + 1, first)
                add(next(iter(years)), _MONTHS.index(month[:3].lower()) + 1, last)
    return dates


def _occurrence_dates(sentence):
    # A press-release dateline dates the publication; "held recently" after
    # the dateline does not establish a calendar day for the event.
    parts = re.split(r'\s+[–—-]\s+', sentence)
    for index, part in enumerate(parts[:-1]):
        if dates_in(part) and not _OCCURRENCE.search(part):
            sentence = ' '.join(parts[index + 1:])
            break
    if not _ANNOUNCEMENT.search(sentence):
        return dates_in(sentence) if _OCCURRENCE.search(sentence) else set()
    # A separate sentence fragment about a future plan cannot invalidate an
    # explicitly dated completed action before it or establish its own date.
    clauses = re.split(r'[；;。！？]|\b(?:while|whereas|but)\b', sentence, flags=re.IGNORECASE)
    dated = set()
    for clause in clauses:
        if _ANNOUNCEMENT.search(clause):
            clause = re.split(r'[，,]\s*(?=(?:and\s+)?(?:\w+\s+)?will\b|[将將拟擬]|即[将將])',
                              clause, maxsplit=1, flags=re.IGNORECASE)[0]
        if _OCCURRENCE.search(clause) and not _ANNOUNCEMENT.search(clause):
            dated.update(dates_in(clause))
    return dated


def _publication_quotes(source):
    """Use a printed date for the act of announcing, never a later rollout."""
    lines = [line.strip() for line in source['text'].splitlines() if line.strip()][:12]
    for i, line in enumerate(lines):
        if not _DATE_LINE.fullmatch(line):
            continue
        days = dates_in(line)
        if len(days) != 1:
            continue
        for excerpt in (lines[max(0, i - 1):i + 1], lines[i:i + 2]):
            action = next((part for part in excerpt if part != line), '')
            quote = ' '.join(' '.join(excerpt).split())
            if (_RELEASE.search(action) and not _ANNOUNCEMENT.search(action)
                    and 20 <= len(quote) <= 360):
                yield next(iter(days)), quote


def event_window(value):
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or not all(isinstance(day, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', day) for day in value)):
        raise ValueError('event_window must contain two ISO dates.')
    start, end = map(date.fromisoformat, value)
    if start > end:
        raise ValueError('event_window is reversed.')
    return start.isoformat(), end.isoformat()


def verified_occurrence(event, sources, window):
    if not isinstance(event, dict) or set(event) != {'title', 'date', 'quote', 'source_id'}:
        raise ValueError('Missing selected event or occurrence evidence')
    title, day, quote, source_id = (event[key] for key in ('title', 'date', 'quote', 'source_id'))
    if not all(isinstance(v, str) and v.strip() for v in (title, day, quote, source_id)):
        raise ValueError('Invalid event evidence')
    source = next((row for row in sources if row['source_id'] == source_id), None)
    quote = ' '.join(quote.split())
    occurrence = any(day in _occurrence_dates(s) for s in _SENTENCE.split(quote))
    published = source is not None and (day, quote) in _publication_quotes(source)
    if (not window[0] <= day <= window[1] or day != date.fromisoformat(day).isoformat()
            or len(title) > 240 or not 20 <= len(quote) <= 360
            or not (occurrence or published)
            or source is None or not any(quote in ' '.join(source[key].split()) for key in ('title', 'text'))):
        raise ValueError('No dated source quotation inside the requested interval')
    proof = {'title': title.strip(), 'date': day, 'source_id': source_id,
             'source_url': source['final_url'], 'quote': quote}
    if published:
        proof['date_basis'] = 'publication'
    return proof


def occurrence_candidates(sources, window):
    """Surface dated sentences already in the sources; the model selects the event."""
    rows = []
    for source in sources:
        seen = set()
        for sentence in _SENTENCE.split(f"{source.get('title', '')}\n{source['text']}"):
            quote = ' '.join(sentence.split())
            if quote in seen or not 20 <= len(quote) <= 360:
                continue
            seen.add(quote)
            days = sorted(day for day in _occurrence_dates(quote) if window[0] <= day <= window[1])
            if days:
                rows.append({'id': f'E{len(rows) + 1}', 'source_id': source['source_id'],
                             'date': days[0], 'quote': quote})
                if len(rows) == 10:
                    return rows
    for source in sources:
        for day, quote in _publication_quotes(source):
            if window[0] <= day <= window[1]:
                rows.append({'id': f'E{len(rows) + 1}', 'source_id': source['source_id'],
                             'date': day, 'quote': quote, 'date_basis': 'publication'})
                if len(rows) == 10:
                    return rows
    return rows
