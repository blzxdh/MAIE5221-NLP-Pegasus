"""Validate the occurrence date of a selected event against its fetched quotation."""
from datetime import date
import re

_DATE_PATTERNS = (
    r'(?<!\d)(20\d{2})[-/年]\s*(\d{1,2})[-/月]\s*(\d{1,2})(?:日)?(?!\d)',
)
_MONTH = r'Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?'
_ANNOUNCEMENT = re.compile(
    r'\b(?:will (?:be |take |hold |host )|upcoming|scheduled to|registration opens|open for sign-ups)\b|将于|將於|即将|即將|拟于', re.I)
_OCCURRENCE = re.compile(
    r'\b(?:held|hosted|took place|opened|launched|participat\w*|signed|welcomed|gathered|from)\b'
    r'|舉辦|举办|举行|舉行|簽署|签署|開幕|开幕', re.I)
_MONTHS = 'jan feb mar apr may jun jul aug sep oct nov dec'.split()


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
    for sentence in re.split(r'(?<=[.!?。])\s+|\n', text):
        years = set(re.findall(r'\b20\d{2}\b', sentence))
        if len(years) == 1:
            for day, month in re.findall(rf'\b(\d{{1,2}})\s+({_MONTH})\b', sentence, re.I):
                add(next(iter(years)), _MONTHS.index(month[:3].lower()) + 1, day)
            for first, last, month in re.findall(
                    rf'\b(\d{{1,2}})\s+(?:and|to)\s+(\d{{1,2}})\s+({_MONTH})\b', sentence, re.I):
                add(next(iter(years)), _MONTHS.index(month[:3].lower()) + 1, first)
                add(next(iter(years)), _MONTHS.index(month[:3].lower()) + 1, last)
    return dates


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
    if (not window[0] <= day <= window[1] or day != date.fromisoformat(day).isoformat()
            or len(title) > 240 or not 20 <= len(quote) <= 360
            or not any(_OCCURRENCE.search(s) and day in dates_in(s)
                       for s in re.split(r'(?<=[.!?。])\s+', quote))
            or source is None or not any(quote in ' '.join(source[key].split()) for key in ('title', 'text'))):
        raise ValueError('No dated source quotation inside the requested interval')
    if _ANNOUNCEMENT.search(quote):
        raise ValueError('An announcement alone does not establish occurrence')
    return {'title': title.strip(), 'date': day, 'source_id': source_id,
            'source_url': source['final_url'], 'quote': quote}


def occurrence_candidates(sources, window):
    """Surface dated sentences already in the sources; the model selects the event."""
    rows = []
    for source in sources:
        for sentence in re.split(r'(?<=[.!?。])\s+|\n', source['text']):
            quote = ' '.join(sentence.split())
            if (not 32 <= len(quote) <= 360 or _ANNOUNCEMENT.search(quote)
                    or not _OCCURRENCE.search(quote)):
                continue
            days = sorted(day for day in dates_in(quote) if window[0] <= day <= window[1])
            if days:
                rows.append({'id': f'E{len(rows) + 1}', 'source_id': source['source_id'],
                             'date': days[0], 'quote': quote})
                if len(rows) == 10:
                    return rows
    return rows
