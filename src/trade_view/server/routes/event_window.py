"""Read-only analysis of already collected daily market observations."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request

from trade_view.common.symbols import normalize_ts_code
from trade_view.market.event_window import Anchor, Session, WindowSeries, build_event_window, calendar_bounds, parse_anchor
from trade_view.market.overseas import OverseasSeriesStore, get_series, series_sessions
from trade_view.server.routes.interop import _local_market_items
from trade_view.server.utils import ok_response


router = APIRouter()
_CHINA_ZONE = ZoneInfo('Asia/Shanghai')
_CHINA_EXCHANGES = {'SH': 'SSE', 'SZ': 'SZSE', 'BJ': 'BSE'}


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _overseas(state, series_id: str, anchor: Anchor, now: datetime) -> WindowSeries:
    spec = get_series(series_id)
    start, end = calendar_bounds(anchor, ZoneInfo(spec.timezone))
    result = OverseasSeriesStore(state.cfg.data_dir).read(spec.series_id, start, end, now=now)
    expected = series_sessions(spec.series_id, start, end)
    calendar = {}
    if expected is not None:
        calendar = {start + timedelta(days=offset): None for offset in range((end - start).days + 1)}
        calendar.update({day: Session(day, close) for day, close in expected.items()})
    issues = {date.fromisoformat(day): 'pending' for day in result['coverage'].get('pending_dates') or ()}
    adjusted = spec.kind == 'etf'
    price_field = 'adjusted_close' if adjusted else 'close'
    closes = {}
    vintages = {}
    for row in result['items']:
        day = date.fromisoformat(row['date'])
        close = _number(row[price_field])
        if close is not None:
            closes[day] = close
            if adjusted:
                vintages[day] = row['data_version']
        elif adjusted:
            issues.setdefault(day, 'missing_adjustment')
    return WindowSeries({**result['metadata'], 'coverage': result['coverage'], 'price_field': price_field,
                         'return_basis': 'adjusted' if adjusted else 'provider_quote',
                         'adjustment': 'yahoo_adjusted_close' if adjusted else spec.adjustment},
                        closes, calendar, issues, vintages)


def _ashare(state, code: str, anchor: Anchor) -> WindowSeries:
    exchange = _CHINA_EXCHANGES[code.rsplit('.', 1)[1]]
    start, end = calendar_bounds(anchor, _CHINA_ZONE)
    service = state.collection_service
    filters = {'start_date': start.isoformat(), 'end_date': end.isoformat()}
    calendar = {}
    for row in service.export_frame('trade_cal', exchange=exchange, **filters).to_dict(orient='records'):
        opened = _number(row.get('is_open'))
        day = datetime.strptime(row['cal_date'], '%Y%m%d').date()
        if opened in (0, 1):
            calendar[day] = Session(day, datetime.combine(day, time(15), _CHINA_ZONE)) if opened else None

    bars = service.export_frame('daily', ts_code=code, **filters).to_dict(orient='records')
    issues = {}
    if bars:
        source = 'collection.daily'
        factor_rows = service.export_frame('adj_factor', ts_code=code, **filters).to_dict(orient='records')
        factors = {}
        for row in factor_rows:
            factor = _number(row.get('adj_factor'))
            if factor is not None and factor > 0:
                factors[datetime.strptime(row['trade_date'], '%Y%m%d').date()] = factor
        adjustment = 'tushare_adj_factor' if factor_rows else 'unadjusted'
        closes = {}
        for row in bars:
            day = datetime.strptime(row['trade_date'], '%Y%m%d').date()
            close = _number(row.get('close'))
            if close is None:
                continue
            if factor_rows and day not in factors:
                issues[day] = 'missing_adjustment'
            else:
                closes[day] = close * factors.get(day, 1)
    else:
        source = 'observe.daily'
        legacy = _local_market_items(state.observe_service.market, code, start, end)
        adjustments = {str(row['adjustment']).lower() for row in legacy}
        sources = {str(row['source']) for row in legacy}
        adjustment = next(iter(adjustments)) if len(adjustments) == len(sources) == 1 else 'unknown'
        closes = {}
        for row in legacy:
            if adjustment not in {'unadjusted', 'qfq', 'hfq'}:
                issues[row['date']] = 'missing_adjustment'
            elif (close := _number(row['close'])) is not None:
                closes[row['date']] = close

    return WindowSeries({
        'series_id': code, 'label': code, 'kind': 'ashare', 'timezone': _CHINA_ZONE.key, 'calendar_id': exchange,
        'currency': 'CNY', 'value_unit': 'adjusted_price' if adjustment == 'tushare_adj_factor' else 'CNY',
        'change_unit': 'percent', 'adjustment': adjustment, 'roll_policy': None, 'provider': source,
        'frequency': '1d', 'price_field': 'adjusted_close' if adjustment == 'tushare_adj_factor' else 'close',
        'return_basis': 'adjusted' if adjustment in {'tushare_adj_factor', 'qfq', 'hfq'} else 'price_only',
        'close_timing': 'exchange_close',
    }, closes, calendar, issues)


def _series_id(value: str) -> str:
    try:
        return get_series(value).series_id
    except KeyError:
        try:
            return normalize_ts_code(value)
        except ValueError as exc:
            raise HTTPException(422, '请输入已登记的行情系列或有效的 A 股代码。') from exc


def _read(state, series_id: str, anchor: Anchor, now: datetime) -> WindowSeries:
    if '.' in series_id:
        return _ashare(state, series_id, anchor)
    return _overseas(state, series_id, anchor, now)


@router.get('/event-window')
def event_window(
    request: Request,
    series_id: Annotated[str, Query(min_length=1, max_length=12)],
    anchor_at: Annotated[str, Query(min_length=10, max_length=40)],
    precision: Literal['timestamp', 'date'],
    benchmark_id: Annotated[str | None, Query(min_length=1, max_length=12)] = None,
):
    try:
        anchor = parse_anchor(anchor_at, precision)
    except ValueError as exc:
        raise HTTPException(422, '请输入明确日期或带时区的时间戳。') from exc
    code = _series_id(series_id)
    benchmark_code = _series_id(benchmark_id) if benchmark_id else None
    state = request.app.state
    now = datetime.now(timezone.utc)
    series = _read(state, code, anchor, now)
    benchmark = None
    if benchmark_code is not None:
        # An identical series can refresh between two cache reads.
        benchmark = series if benchmark_code == code else _read(state, benchmark_code, anchor, now)
    return ok_response(build_event_window(series, anchor, benchmark=benchmark, now=now))
