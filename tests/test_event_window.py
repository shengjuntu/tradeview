from dataclasses import asdict, replace
from datetime import date, datetime, time, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.collection.repository import CollectionRepository
from trade_view.market.event_window import Session, WindowSeries, build_event_window, parse_anchor
from trade_view.market.overseas import get_series
from trade_view.server.routes import event_window as window_route
from trade_view.server.routes.event_window import router


def day(number):
    return date(2024, 1, number)


NY = ZoneInfo('America/New_York')
AFTER_CLOSE = parse_anchor('2024-01-12T21:30:00Z', 'timestamp')
NOW = datetime(2024, 2, 1, tzinfo=timezone.utc)


@pytest.fixture
def traded_week():
    closed = {6, 7, 13, 14, 15, 20, 21}
    calendar = {day(n): None if n in closed else Session(day(n), datetime.combine(day(n), time(16), NY))
                for n in range(6, 24)}
    prices = {day(12): 100, day(16): 110, day(18): 95, day(22): 120}
    meta = {'series_id': 'XLE', 'timezone': NY.key, 'change_unit': 'percent', 'currency': 'USD',
            'kind': 'etf', 'return_basis': 'price_only'}
    return WindowSeries(meta, prices, calendar)


def test_friday_after_close_rolls_weekend_and_holiday_without_shifting_missing_prices(traded_week):
    benchmark = replace(traded_week, metadata={**traded_week.metadata, 'series_id': 'SPY'},
                        closes={day(12): 200, day(16): 210, day(18): 190, day(22): 222})
    result = build_event_window(traded_week, AFTER_CLOSE, benchmark=benchmark, now=NOW)
    assert result['baseline']['date'] == day(12)
    assert [row['date'] for row in result['windows']] == [day(16), day(18), day(22)]
    assert [row['value'] for row in result['windows']] == [10, -5, 20]
    assert [row['relative_value'] for row in result['windows']] == [5, 0, 9]
    gap = next(row for row in result['sessions'] if row['date'] == day(17))
    assert (gap['status'], gap['value']) == ('missing_price', None)


def test_unknown_calendar_and_missing_baseline_are_distinct(traded_week):
    unknown = replace(traded_week, calendar={key: value for key, value in traded_week.calendar.items()
                                             if key != day(18)})
    result = build_event_window(unknown, AFTER_CLOSE, now=NOW)
    assert [row['status'] for row in result['windows']] == ['available', 'unknown_calendar', 'unknown_calendar']
    assert result['windows'][1]['date'] is None
    no_base = replace(traded_week, closes={day(11): 98, day(16): 110})
    result = build_event_window(no_base, AFTER_CLOSE, now=NOW)
    assert result['baseline'] == {'date': day(12), 'close_at': datetime.combine(day(12), time(16), NY),
                                  'status': 'missing_price', 'close': None}
    assert result['windows'][0]['status'] == 'missing_baseline'
    assert result['windows'][0]['value'] is None


def test_date_precision_uses_previous_date_and_early_closes_use_exact_cutoff(traded_week):
    result = build_event_window(traded_week, parse_anchor('2024-01-12', 'date'), now=NOW)
    assert (result['baseline']['date'], result['windows'][0]['date']) == (day(11), day(12))
    early_close = Session(day(12), datetime.combine(day(12), time(13), NY))
    series = replace(traded_week, calendar={**traded_week.calendar, day(12): early_close})
    result = build_event_window(series, parse_anchor('2024-01-12T18:30:00Z', 'timestamp'), now=NOW)
    assert (result['baseline']['date'], result['windows'][0]['date']) == (day(12), day(16))


def test_percentage_point_and_basis_point_units_and_unverified_cutoff(traded_week):
    series = replace(traded_week, metadata={**traded_week.metadata, 'kind': 'yield', 'change_unit': 'bps'},
                     closes={day(11): 4.2, day(12): 4.4},
                     calendar={key: Session(key, None) if value else None
                               for key, value in traded_week.calendar.items()})
    exact = build_event_window(series, AFTER_CLOSE, now=NOW)
    assert [row['status'] for row in exact['windows']] == ['unknown_cutoff'] * 3
    dated = build_event_window(series, parse_anchor('2024-01-12', 'date'), benchmark=traded_week, now=NOW)
    assert dated['windows'][0]['value'] == 20
    assert dated['windows'][0]['relative_value'] is None
    assert dated['benchmark']['reason'] == 'incomparable_units'
    index = replace(series, metadata={**series.metadata, 'kind': 'index', 'change_unit': 'points'})
    assert build_event_window(index, parse_anchor('2024-01-12', 'date'), now=NOW)['windows'][0]['value'] == 0.2


def test_unclosed_bar_and_incomparable_exchange_close_are_never_used(traded_week):
    shifted = Session(day(16), datetime.combine(day(16), time(16, 15), NY))
    benchmark = replace(traded_week, calendar={**traded_week.calendar, day(16): shifted})
    result = build_event_window(traded_week, AFTER_CLOSE, benchmark=benchmark, now=NOW)
    assert result['windows'][0]['benchmark_status'] == 'incomparable_sessions'
    assert result['windows'][0]['relative_value'] is None
    early_now = datetime.combine(day(16), time(15), NY)
    result = build_event_window(traded_week, AFTER_CLOSE, now=early_now)
    assert result['windows'][0]['status'] == 'pending'
    assert result['windows'][0]['close'] is None


def test_readonly_route_uses_exchange_calendar_and_factors(traded_week):
    class CollectionFixture:
        def export_frame(self, dataset, **filters):
            assert filters['start_date'] == '2023-12-22'
            assert filters['end_date'] == '2024-02-02'
            if dataset == 'trade_cal':
                assert filters['exchange'] == 'SZSE'
                return pd.DataFrame({'cal_date': [d.strftime('%Y%m%d') for d in traded_week.calendar],
                                     'is_open': [v is not None for v in traded_week.calendar.values()]})
            assert filters['ts_code'] == '000001.SZ'
            if dataset == 'daily':
                return pd.DataFrame({'trade_date': ['20240112', '20240116', '20240118'], 'close': [10, 5.5, 6]})
            assert dataset == 'adj_factor'
            return pd.DataFrame({'trade_date': ['20240112', '20240116'], 'adj_factor': [2, 4]})

    app = FastAPI()
    app.state.collection_service = CollectionFixture()
    app.include_router(router, prefix='/api/v1/interop')
    client = TestClient(app)
    path = '/api/v1/interop/event-window'
    params = {'series_id': '000001', 'anchor_at': '2024-01-12T16:00:00+08:00', 'precision': 'timestamp'}
    response = client.get(path, params=params)
    assert response.status_code == 200
    result = response.json()['data']
    assert result['series']['calendar_id'] == 'SZSE'
    assert (result['baseline']['date'], result['baseline']['close_at']) == ('2024-01-12', '2024-01-12T15:00:00+08:00')
    assert result['windows'][0]['value'] == 10
    assert result['windows'][1]['status'] == 'missing_adjustment'
    assert client.get(path, params={**params, 'anchor_at': '2024-01-12T16:00:00'}).status_code == 422
    assert client.get(path, params={**params, 'anchor_at': '2024-01-12T16:00:00+08:99'}).status_code == 422
    assert client.get(path, params={**params, 'precision': 'range'}).status_code == 422
    assert client.get(path, params={**params, 'series_id': '^NEW'}).status_code == 422


def test_reading_empty_overseas_cache_does_not_create_files(tmp_path):
    app = FastAPI()
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.include_router(router)
    params = {'series_id': 'SPY', 'anchor_at': '2024-01-12T21:30:00Z', 'precision': 'timestamp'}
    response = TestClient(app).get('/event-window', params=params)
    assert response.status_code == 200
    assert response.json()['data']['windows'][0]['value'] is None
    assert list(tmp_path.iterdir()) == []


def test_cached_etf_endpoint_uses_adjusted_prices_and_rejects_mixed_vintages(monkeypatch, tmp_path, traded_week):
    bars = [
        {'date': '2024-01-12', 'close': 100, 'adjusted_close': 80, 'data_version': 'one'},
        {'date': '2024-01-16', 'close': 100, 'adjusted_close': 88, 'data_version': 'one'},
        {'date': '2024-01-18', 'close': 100, 'adjusted_close': 99, 'data_version': 'two'},
        {'date': '2024-01-22', 'close': 105, 'adjusted_close': None, 'data_version': 'one'},
    ]
    monkeypatch.setattr(window_route, 'series_sessions', lambda *_: {
        day: session.close_at for day, session in traded_week.calendar.items() if session is not None
    })
    monkeypatch.setattr(window_route.OverseasSeriesStore, 'read', lambda *args, **kwargs: {
        'metadata': asdict(get_series('XLE')), 'items': bars, 'coverage': {},
    })
    app = FastAPI()
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.include_router(router)
    response = TestClient(app).get('/event-window', params={
        'series_id': 'XLE', 'anchor_at': AFTER_CLOSE.text, 'precision': 'timestamp',
    })
    result = response.json()['data']
    assert result['series']['adjustment'] == 'yahoo_adjusted_close'
    assert result['series']['price_field'] == 'adjusted_close'
    assert result['baseline']['close'] == 80
    assert [row['value'] for row in result['windows']] == [10, None, None]
    assert [row['status'] for row in result['windows']] == ['available', 'mixed_adjustment_vintage', 'missing_adjustment']


@pytest.mark.parametrize(('partial_field', 'expected'), [
    ('is_open', 'unknown_calendar'), ('close', 'missing_price'),
    ('adj_factor', 'missing_adjustment'), ('invalid_adj_factor', 'missing_adjustment'),
])
def test_ashare_partial_collection_rows_report_gaps(tmp_path, traded_week, partial_field, expected):
    repo = CollectionRepository(tmp_path)
    try:
        days = [day(12), day(16), day(18), day(22)]
        repo.merge_rows('trade_cal', pd.DataFrame([
            {'exchange': 'SZSE', 'cal_date': day.strftime('%Y%m%d'),
             **({'is_open': value is not None} if partial_field != 'is_open' else {})}
            for day, value in traded_week.calendar.items()
        ]), 'partial_calendar')
        repo.merge_rows('daily', pd.DataFrame([
            {'ts_code': '000001.SZ', 'trade_date': day.strftime('%Y%m%d'),
             **({'close': 10 + index} if partial_field != 'close' else {})}
            for index, day in enumerate(days)
        ]), 'partial_daily')
        if partial_field in {'adj_factor', 'invalid_adj_factor'}:
            repo.merge_rows('adj_factor', pd.DataFrame([
                {'ts_code': '000001.SZ', 'trade_date': day.strftime('%Y%m%d'),
                 **({'adj_factor': 0} if partial_field == 'invalid_adj_factor' else {})} for day in days
            ]), 'partial_factors')
        app = FastAPI()
        app.state.collection_service = repo
        app.include_router(router)
        response = TestClient(app).get('/event-window', params={
            'series_id': '000001.SZ', 'anchor_at': '2024-01-12T16:00:00+08:00', 'precision': 'timestamp',
        })
        assert response.status_code == 200
        result = response.json()['data']
        assert result['baseline']['status'] == expected
        assert [row['status'] for row in result['windows']] == [expected] * 3
        assert all(row['value'] is None for row in result['windows'])
    finally:
        repo.close()


def test_identical_benchmark_reuses_snapshot_if_provider_refreshes(monkeypatch, tmp_path, traded_week):
    reads = []

    def read(_store, series_id, _start, _end, *, now):
        reads.append((series_id, now))
        revision = len(reads)
        return {'metadata': asdict(get_series(series_id)), 'coverage': {}, 'items': [
            {'date': '2024-01-12', 'adjusted_close': 100, 'data_version': revision},
            {'date': '2024-01-16', 'adjusted_close': 100 + 10 * revision, 'data_version': revision},
        ]}

    monkeypatch.setattr(window_route, 'series_sessions', lambda *_: {
        day: session.close_at for day, session in traded_week.calendar.items() if session is not None
    })
    monkeypatch.setattr(window_route.OverseasSeriesStore, 'read', read)
    app = FastAPI()
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.include_router(router)
    client = TestClient(app)
    params = {'series_id': 'SPY', 'anchor_at': AFTER_CLOSE.text, 'precision': 'timestamp'}
    response = client.get('/event-window', params={**params, 'benchmark_id': 'spy'})
    first = response.json()['data']['windows'][0]
    assert (first['value'], first['benchmark_value'], first['relative_value']) == (10, 10, 0)
    assert len(reads) == 1

    reads.clear()
    response = client.get('/event-window', params={**params, 'benchmark_id': 'XLE'})
    assert response.status_code == 200
    assert [code for code, _ in reads] == ['SPY', 'XLE']
    assert reads[0][1] == reads[1][1]
