"""Trading-session alignment for descriptive event windows."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from math import isfinite
import re
from typing import Mapping
from zoneinfo import ZoneInfo


WINDOW_OFFSETS = (1, 3, 5)
SEARCH_DAYS = 21
DAY = timedelta(days=1)
_TIMESTAMP = re.compile(
    r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?'
    r'(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])'
)


@dataclass(frozen=True)
class Anchor:
    text: str
    precision: str
    value: date | datetime

    def local_time(self, market_zone: ZoneInfo) -> datetime:
        if isinstance(self.value, datetime):
            return self.value.astimezone(market_zone)
        return datetime.combine(self.value, datetime.min.time(), market_zone)


@dataclass(frozen=True)
class Session:
    day: date
    close_at: datetime | None


@dataclass(frozen=True)
class WindowSeries:
    metadata: dict
    closes: Mapping[date, float]
    # Missing key means unknown coverage. A None entry means a known closed day.
    calendar: Mapping[date, Session | None]
    issues: Mapping[date, str] = field(default_factory=dict)
    adjustment_vintages: Mapping[date, str] = field(default_factory=dict)

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.metadata['timezone'])


def parse_anchor(text: str, precision: str) -> Anchor:
    if precision == 'date':
        value = date.fromisoformat(text)
        if text != value.isoformat():
            raise ValueError('日期须为 YYYY-MM-DD。')
    elif precision == 'timestamp':
        if not _TIMESTAMP.fullmatch(text):
            raise ValueError('时间戳须包含时区或 UTC 偏移量。')
        value = datetime.fromisoformat(text.replace('Z', '+00:00'))
    else:
        raise ValueError('时间精度须为 timestamp 或 date。')
    if not 2 <= value.year <= 9998:
        raise ValueError('日期超出支持范围。')
    return Anchor(text, precision, value)


def calendar_bounds(anchor: Anchor, market_zone: ZoneInfo) -> tuple[date, date]:
    day = anchor.local_time(market_zone).date()
    padding = SEARCH_DAYS * DAY
    return day - padding, day + padding


def _sessions(
    series: WindowSeries, local_anchor: datetime, precision: str, *, forward: bool, limit: int,
) -> tuple[list[Session], str]:
    sessions = []
    day = local_anchor.date()
    if not forward and precision == 'date':
        day -= DAY
    step = DAY if forward else -DAY
    moment_utc = local_anchor.astimezone(timezone.utc)
    for _ in range(SEARCH_DAYS + 1):
        if day not in series.calendar:
            return sessions, 'unknown_calendar'
        session = series.calendar[day]
        if session is not None:
            if precision == 'date' or day != local_anchor.date():
                sessions.append(session)
            elif session.close_at is None:
                return sessions, 'unknown_cutoff'
            else:
                close = session.close_at.astimezone(timezone.utc)
                if (forward and close > moment_utc) or (not forward and close < moment_utc):
                    sessions.append(session)
            if len(sessions) == limit:
                return sessions, 'available'
        day += step
    return sessions, 'unknown_calendar'


def _close(series: WindowSeries, session: Session, now: datetime) -> tuple[float | None, str]:
    if session.close_at is None:
        complete = session.day < now.astimezone(series.zone).date()
    else:
        complete = session.close_at <= now
    if not complete:
        return None, 'pending'
    if session.day in series.issues:
        return None, series.issues[session.day]
    price = series.closes.get(session.day)
    if price is None or not isfinite(price):
        return None, 'missing_price'
    return price, 'available'


def _change(series: WindowSeries, baseline: dict, item: dict) -> tuple[float | None, str]:
    if series.adjustment_vintages and (
        series.adjustment_vintages.get(baseline['date']) != series.adjustment_vintages.get(item['date'])
    ):
        return None, 'mixed_adjustment_vintage'
    prior, current = baseline['close'], item['close']
    unit = series.metadata['change_unit']
    if unit == 'percent':
        if prior <= 0 or current <= 0:
            return None, 'unsupported_price_change'
        result = 100 * (current / prior - 1)
    elif unit == 'bps':
        result = 100 * (current - prior)
    else:
        result = current - prior
    if not isfinite(result):
        return None, 'unsupported_price_change'
    return round(result, 8), 'available'


def _matching_session(series: WindowSeries, session: Session) -> Session | None:
    other = series.calendar.get(session.day)
    if other is None or other.close_at is None or session.close_at is None:
        return None
    if other.close_at != session.close_at:
        return None
    return other


def _benchmark_basis(series: WindowSeries, benchmark: WindowSeries) -> str | None:
    if series.metadata['change_unit'] != 'percent' or benchmark.metadata['change_unit'] != 'percent':
        return 'incomparable_units'
    if series.metadata['currency'] != benchmark.metadata['currency']:
        return 'incomparable_currencies'
    if (series.metadata.get('kind') == 'futures_quote' or benchmark.metadata.get('kind') == 'futures_quote'
            or series.metadata.get('return_basis') != benchmark.metadata.get('return_basis')):
        return 'incomparable_price_basis'
    return None


def _observation(series: WindowSeries, session: Session | None, status: str, now: datetime) -> dict:
    if session is None:
        return {'date': None, 'close_at': None, 'close': None, 'status': status}
    close, status = _close(series, session, now)
    return {'date': session.day, 'close_at': session.close_at, 'close': close, 'status': status}


def build_event_window(
    series: WindowSeries, anchor: Anchor, *, benchmark: WindowSeries | None = None, now: datetime | None = None,
) -> dict:
    now = now if now is not None else datetime.now(timezone.utc)
    local_anchor = anchor.local_time(series.zone)
    before, before_status = _sessions(series, local_anchor, anchor.precision, forward=False, limit=4)
    after, after_status = _sessions(series, local_anchor, anchor.precision, forward=True, limit=max(WINDOW_OFFSETS))
    baseline_session = before[0] if before else None
    baseline = _observation(series, baseline_session, before_status, now)
    benchmark_baseline = None
    benchmark_reason = None
    if benchmark is not None:
        benchmark_reason = _benchmark_basis(series, benchmark)
        if benchmark_reason is None:
            matched = _matching_session(benchmark, baseline_session) if baseline_session is not None else None
            benchmark_baseline = _observation(benchmark, matched, 'incomparable_sessions', now)
            if benchmark_baseline['status'] != 'available':
                benchmark_reason = benchmark_baseline['status']

    def point(offset: int, session: Session | None, missing_status: str) -> dict:
        item = _observation(series, session, missing_status, now)
        value = benchmark_value = relative_value = None
        benchmark_status = benchmark_reason
        if item['status'] == 'available':
            if baseline['close'] is None:
                item['status'] = 'missing_baseline'
            else:
                value, item['status'] = _change(series, baseline, item)
        if benchmark_baseline is not None and benchmark_reason is None and session is not None:
            matched = _matching_session(benchmark, session)
            if matched is None:
                benchmark_status = 'incomparable_sessions'
            else:
                benchmark_point = _observation(benchmark, matched, 'incomparable_sessions', now)
                benchmark_status = benchmark_point['status']
                if benchmark_point['close'] is not None:
                    benchmark_value, benchmark_status = _change(benchmark, benchmark_baseline, benchmark_point)
                    if value is not None and benchmark_value is not None:
                        relative_value = round(value - benchmark_value, 8)
        return {**item, 'offset': offset, 'value': value, 'benchmark_value': benchmark_value,
                'benchmark_status': benchmark_status, 'relative_value': relative_value}

    plot = list(reversed([point(-index, session, before_status) for index, session in enumerate(before)]))
    periods = {offset: point(offset, after[offset - 1] if offset <= len(after) else None, after_status)
               for offset in range(1, max(WINDOW_OFFSETS) + 1)}
    plot.extend(periods[offset] for offset in periods if periods[offset]['date'] is not None)
    windows = [periods[offset] for offset in WINDOW_OFFSETS]
    statuses = {row['status'] for row in windows}
    status = next(iter(statuses)) if len(statuses) == 1 else 'partial'
    return {
        'schema_version': 1,
        'status': status,
        'anchor': {'input': anchor.text, 'precision': anchor.precision, 'effective_at': local_anchor,
                   'timezone': series.metadata['timezone'],
                   'policy': 'market_local_date' if anchor.precision == 'date' else 'strict_close_after_timestamp'},
        'series': series.metadata,
        'benchmark': None if benchmark is None else {**benchmark.metadata, 'comparable': benchmark_reason is None,
                                                      'reason': benchmark_reason, 'baseline': benchmark_baseline},
        'baseline': baseline,
        'sessions': plot,
        'windows': windows,
    }
