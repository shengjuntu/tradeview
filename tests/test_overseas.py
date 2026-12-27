from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from threading import Event
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.market import overseas
from trade_view.market.overseas import OverseasSeriesStore, ProviderQueryError, YFinanceDailyProvider
from trade_view.server.routes.overseas import router


DAY_1 = date(2025, 11, 24)
DAY_2 = date(2025, 11, 25)
DAY_3 = date(2025, 11, 26)


def _history(days, *, closes=None):
    index = pd.DatetimeIndex(days, tz="America/New_York")
    closes = closes if closes is not None else [100 + n for n in range(len(index))]
    return pd.DataFrame({"Open": closes, "Close": closes, "Adj Close": [99.0] * len(index)}, index=index)


@pytest.fixture
def calendar(monkeypatch):
    sessions = {day: datetime(day.year, day.month, day.day, 21, tzinfo=timezone.utc)
                for day in (DAY_1, DAY_2, DAY_3)}
    monkeypatch.setattr(overseas, "series_sessions", lambda id, start, end: {
        day: close for day, close in sessions.items() if start <= day <= end
    })


def test_cache_does_not_write_while_reading_or_assume_calendar(tmp_path, monkeypatch):
    monkeypatch.setattr(overseas, "series_sessions", lambda *args: None)
    store = OverseasSeriesStore(tmp_path)
    result = store.read("SPY", DAY_1, DAY_3)
    assert not store.path.exists()
    assert result["availability"] == "no_data"
    assert result["coverage"]["status"] == "unknown"
    assert result["coverage"]["expected_sessions"] is None
    assert result["coverage"]["missing_dates"] is None


def test_cache_reports_and_retries_only_missing_days(tmp_path, calendar):
    store = OverseasSeriesStore(tmp_path)
    calls = []

    class Provider:
        def history(self, spec, start, end):
            calls.append((spec.series_id, start, end))
            # First result is missing the last session. A retry uses its own
            # attempted window and must keep the first successful bars.
            return _history([DAY_1, DAY_2] if len(calls) == 1 else [DAY_3])

    result = store.refresh("SPY", DAY_1, DAY_3, provider=Provider())
    assert result["coverage"]["status"] == "partial"
    assert result["coverage"]["missing_dates"] == ["2025-11-26"]
    assert result["items"][0]["adjusted_close"] == 99.0
    assert result["items"][0]["close"] == 100.0
    result = store.refresh("SPY", DAY_1, DAY_3, provider=Provider())
    assert result["coverage"]["status"] == "complete"
    assert result["coverage"]["missing_dates"] == []
    assert len(result["items"]) == 3
    assert result["items"][0]["data_version"] != result["items"][-1]["data_version"]
    result = store.refresh("SPY", DAY_1, DAY_3, provider=Provider())
    assert result["refresh"]["status"] == "already_cached"
    assert calls == [("SPY", DAY_1, DAY_3), ("SPY", DAY_3, DAY_3)]


def test_gap_refresh_preserves_cached_session_inside_provider_window(tmp_path, calendar):
    store = OverseasSeriesStore(tmp_path)
    store.refresh("SPY", DAY_2, DAY_2, provider=SimpleNamespace(history=lambda *args: _history([DAY_2])))
    saved = store.read("SPY", DAY_2, DAY_2)["items"][0]
    frame = _history([DAY_1, DAY_2, DAY_3], closes=[101, 102, 103])
    frame["Adj Close"] = [100.0, None, 102.0]
    provider = SimpleNamespace(history=lambda *args: frame)
    filled = store.refresh("SPY", DAY_1, DAY_3, provider=provider)
    assert filled["coverage"]["missing_dates"] == []
    assert filled["refresh"]["rows_received"] == 2
    assert filled["items"][1] == saved

    refreshed = store.refresh("SPY", DAY_1, DAY_3, force=True, provider=provider)
    assert refreshed["refresh"]["rows_received"] == 3
    assert refreshed["items"][1]["close"] == 102
    assert refreshed["items"][1]["data_version"] != saved["data_version"]


def test_cache_retains_bars_when_refetch_fails_or_returns_empty(tmp_path, calendar):
    store = OverseasSeriesStore(tmp_path)

    provider = SimpleNamespace(history=lambda *args: _history([DAY_1], closes=[-37.63]))
    original = store.refresh("WTI", DAY_1, DAY_1, provider=provider)["items"]
    assert original[0]["close"] == -37.63
    empty = store.refresh("WTI", DAY_1, DAY_1, force=True,
                          provider=SimpleNamespace(history=lambda *args: pd.DataFrame()))
    assert empty["refresh"]["status"] == "empty_response"
    assert empty["items"] == original

    def fail(*args):
        raise ProviderQueryError("upstream unavailable")

    with pytest.raises(ProviderQueryError):
        store.refresh("WTI", DAY_1, DAY_1, force=True, provider=SimpleNamespace(history=fail))
    snapshot = store.read("WTI", DAY_1, DAY_1)
    assert snapshot["items"] == original
    assert snapshot["coverage"]["last_attempt_status"] == "failed"
    assert snapshot["metadata"]["roll_policy"] == "unknown"
    assert snapshot["metadata"]["quote_type"] == "near_month_rolling"
    assert snapshot["metadata"]["close_timing"] == "provider_cutoff_unverified"


def test_pending_session_is_not_marked_missing(tmp_path, calendar):
    store = OverseasSeriesStore(tmp_path)
    snapshot = store.read("SPY", DAY_1, DAY_3, now=datetime(2025, 11, 25, 16, tzinfo=timezone.utc))
    assert snapshot["coverage"]["pending_dates"] == ["2025-11-25", "2025-11-26"]
    assert snapshot["coverage"]["missing_dates"] == ["2025-11-24"]


def test_calendar_exchange_early_close_and_unverified_provider_cutoffs():
    pytest.importorskip("pandas_market_calendars")
    black_friday = date(2025, 11, 28)
    assert overseas.series_sessions("SPY", black_friday, black_friday) == {
        black_friday: datetime(2025, 11, 28, 18, tzinfo=timezone.utc)
    }
    assert overseas.series_sessions("VIX", black_friday, black_friday) == {
        black_friday: datetime(2025, 11, 28, 18, 15, tzinfo=timezone.utc)
    }
    assert overseas.series_sessions("WTI", DAY_1, DAY_1) == {DAY_1: None}
    assert overseas.series_sessions("US10Y", DAY_1, DAY_1) == {DAY_1: None}
    assert overseas.get_series("US10Y").calendar_basis == "underlying_market_reference"
    assert overseas.get_series("WTI").calendar_id != overseas.get_series("SPY").calendar_id


def test_yfinance_uses_inclusive_public_window_and_preserves_ohlc(monkeypatch):
    import sys

    calls = []

    class Ticker:
        def __init__(self, symbol):
            self.symbol = symbol

        def history(self, **options):
            calls.append((self.symbol, options))
            return _history([DAY_1, DAY_2], closes=[4.2, 4.44])

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(Ticker=Ticker))
    frame = YFinanceDailyProvider().history(overseas.get_series("US10Y"), DAY_1, DAY_2)
    assert len(frame) == 2
    assert calls[0][0] == "^TNX"
    assert calls[0][1]["start"] == "2025-11-24"
    assert calls[0][1]["end"] == "2025-11-26"
    assert calls[0][1]["interval"] == "1d"
    assert calls[0][1]["auto_adjust"] is False
    assert calls[0][1]["raise_errors"] is True
    assert overseas.get_series("US10Y").change_unit == "bps"
    assert overseas.get_series("VIX").change_unit == "points"


def test_api_uses_registered_identifiers_and_explicit_refresh(tmp_path, calendar, monkeypatch):
    app = FastAPI()
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.include_router(router, prefix="/api/v1/overseas")
    prefix = "/api/v1/overseas/series"
    calls = []

    def history(self, spec, start, end):
        calls.append((spec.ticker, start, end))
        return _history([DAY_1])

    monkeypatch.setattr(YFinanceDailyProvider, "history", history)
    monkeypatch.delenv("TRADE_VIEW_YFINANCE_ENABLED", raising=False)
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "configured-key")
    params = {"start": DAY_1.isoformat(), "end": DAY_1.isoformat()}
    with TestClient(app) as client:
        catalog = client.get(prefix).json()["data"]
        assert not catalog["collection_enabled"]
        assert [item["series_id"] for item in catalog["items"]] == ["SPY", "XLE", "VIX", "WTI", "US10Y"]
        assert client.get(f"{prefix}/SPY", params=params).json()["data"]["items"] == []
        assert client.get(f"{prefix}/UNREGISTERED", params=params).status_code == 404
        assert client.get(f"{prefix}/SPY", params={**params, "start": "2025-02-29"}).status_code == 422
        assert client.post(f"{prefix}/SPY/refresh", json=params).status_code == 503
        assert calls == []
        monkeypatch.setenv("TRADE_VIEW_YFINANCE_ENABLED", "1")
        collected = client.post(f"{prefix}/SPY/refresh", json=params).json()["data"]
        read = client.get(f"{prefix}/SPY", params=params).json()["data"]
        assert collected["items"] == read["items"]
        assert read["coverage"]["observed_dates"] == ["2025-11-24"]
        assert calls == [("SPY", DAY_1, DAY_1)]


def test_api_keeps_reading_during_refresh_and_reports_malformed_provider(tmp_path, calendar, monkeypatch):
    app = FastAPI()
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.include_router(router, prefix="/api/v1/overseas")
    prefix = "/api/v1/overseas/series"
    monkeypatch.setenv("TRADE_VIEW_YFINANCE_ENABLED", "1")
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "configured-key")
    store = OverseasSeriesStore(tmp_path)
    valid = SimpleNamespace(history=lambda *args: _history([DAY_1]))
    original = store.refresh("SPY", DAY_1, DAY_1, provider=valid)["items"]
    started = Event()
    finish = Event()

    def invalid(self, spec, start, end):
        started.set()
        assert finish.wait(timeout=5)
        return None

    monkeypatch.setattr(YFinanceDailyProvider, "history", invalid)
    params = {"start": DAY_1.isoformat(), "end": DAY_1.isoformat()}
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as executor:
        refresh = executor.submit(client.post, f"{prefix}/SPY/refresh", json={**params, "force": True})
        try:
            assert started.wait(timeout=5)
            assert client.get(f"{prefix}/SPY", params=params).json()["data"]["items"] == original
            assert client.post(f"{prefix}/SPY/refresh", json={**params, "force": True}).status_code == 409
        finally:
            finish.set()
        assert refresh.result(timeout=5).status_code == 502
        result = client.get(f"{prefix}/SPY", params=params).json()["data"]
        assert result["items"] == original
        assert result["coverage"]["last_attempt_status"] == "failed"
        monkeypatch.setattr(YFinanceDailyProvider, "history", lambda *args: _history([DAY_1], closes=[105]))
        retry = client.post(f"{prefix}/SPY/refresh", json={**params, "force": True})
        assert retry.status_code == 200
        assert retry.json()["data"]["items"][0]["close"] == 105
