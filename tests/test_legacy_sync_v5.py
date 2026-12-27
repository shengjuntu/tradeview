from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from trade_view.data.providers import TushareProvider, AkshareProvider
from trade_view.data.storage import standardize_daily_bar, atomic_write_parquet
from trade_view.data.sync import DailySyncService
from trade_view.stocklang.adapters.market_data import TushareMarketDataAdapter


def _native(date="20260105", close=10, volume=2, amount=3):
    return pd.DataFrame([dict(trade_date=date, open=close, high=close, low=close, close=close,
                             pre_close=close, vol=volume, amount=amount)])


def _bars(date="20260105", close=10, source="tushare", adjustment="unadjusted"):
    return standardize_daily_bar(_native(date, close), "920001", "测试", source,
                                 adjustment=adjustment, volume_unit="shares", amount_unit="CNY")


def test_tushare_units_and_bj_identifier_are_normalized():
    calls = []
    def daily(**params):
        calls.append(params)
        return _native()
    provider = TushareProvider.__new__(TushareProvider)
    provider.pro = SimpleNamespace(daily=daily)
    result = provider.fetch_daily("920001", "测试", "20260101", "20260106")
    assert calls[0]["ts_code"] == "920001.BJ"
    assert result.iloc[0]["volume"] == 200
    assert result.iloc[0]["amount"] == 3000
    assert result.iloc[0]["volume_unit"] == "shares"
    assert result.iloc[0]["amount_unit"] == "CNY"
    assert result.iloc[0]["adjustment"] == "unadjusted"
    adapter = TushareMarketDataAdapter.__new__(TushareMarketDataAdapter)
    adapter.pro = provider.pro
    second = adapter.get_daily_bars("920001", "20260101", "20260106")
    assert second.iloc[0]["volume"] == 200
    assert second.iloc[0]["amount"] == 3000


def test_akshare_hist_lots_convert_to_shares():
    provider = AkshareProvider.__new__(AkshareProvider)
    provider.ak = SimpleNamespace(stock_zh_a_hist=lambda **kw: pd.DataFrame([
        {"日期": "2026-01-05", "开盘": 10, "最高": 10, "最低": 10, "收盘": 10,
         "成交量": 12, "成交额": 12000}]))
    result = provider.fetch_daily("920001", "测试", "20260101", "20260106")
    assert result.iloc[0]["volume"] == 1200
    assert result.iloc[0]["amount"] == 12000
    assert result.iloc[0]["adjustment"] == "qfq"


def test_incremental_overlap_repairs_old_rows(tmp_path):
    service = DailySyncService(tmp_path, "tushare", req_interval=0)
    path = tmp_path / "daily" / "920001.parquet"
    old = pd.concat([_bars("20260105", 10), _bars("20260106", 11)], ignore_index=True)
    atomic_write_parquet(old, path)
    calls = []
    def fetch(**params):
        calls.append(params)
        return pd.concat([_bars("20260105", 12), _bars("20260106", 13), _bars("20260107", 14)], ignore_index=True)
    service._provider = SimpleNamespace(fetch_daily=fetch)
    result = service._download_incremental("920001", "测试", "20260107")
    assert result.success
    assert calls[0]["start_date"] == "20260105"
    assert pd.read_parquet(path)["close"].tolist() == [12, 13, 14]


@pytest.mark.parametrize("column,value", [("provider", "akshare"), ("adjustment", "qfq"), ("volume_unit", "lots"), ("amount_unit", "thousand_CNY")])
def test_incompatible_history_is_preserved(tmp_path, column, value):
    service = DailySyncService(tmp_path, "tushare", req_interval=0)
    old = _bars()
    new = _bars("20260106")
    new[column] = value
    path = tmp_path / "daily" / "920001.parquet"
    atomic_write_parquet(old, path)
    original = path.read_bytes()
    service._provider = SimpleNamespace(fetch_daily=lambda **kw: new)
    result = service._download_incremental("920001", "测试", "20260106")
    assert not result.success
    assert "metadata mismatch" in result.message
    assert path.read_bytes() == original


def test_legacy_unknown_units_not_guessed(tmp_path):
    service = DailySyncService(tmp_path, "tushare", req_interval=0)
    path = tmp_path / "daily" / "920001.parquet"
    atomic_write_parquet(_bars().drop(columns=["volume_unit", "amount_unit", "bar_schema_version"]), path)
    before = path.read_bytes()
    service._provider = SimpleNamespace(fetch_daily=lambda **kw: (_ for _ in ()).throw(AssertionError("must not request")))
    result = service._download_incremental("920001", "测试", "20260106")
    assert not result.success
    assert "metadata mismatch" in result.message
    assert path.read_bytes() == before


def test_unreadable_history_never_overwritten(tmp_path):
    service = DailySyncService(tmp_path, "tushare", req_interval=0)
    path = tmp_path / "daily" / "920001.parquet"
    path.write_bytes(b"preserve-corrupt-file-for-recovery")
    service._provider = SimpleNamespace(fetch_daily=lambda **kw: _bars())
    result = service._download_incremental("920001", "测试", "20260106")
    assert not result.success
    assert "unreadable" in result.message
    assert path.read_bytes() == b"preserve-corrupt-file-for-recovery"


def test_adjusted_series_refresh_covers_existing_span(tmp_path):
    service = DailySyncService(tmp_path, "akshare", req_interval=0)
    path = tmp_path / "daily" / "920001.parquet"
    old = pd.concat([_bars("20200106", source="akshare", adjustment="qfq"), _bars("20260105", source="akshare", adjustment="qfq")], ignore_index=True)
    atomic_write_parquet(old, path)
    calls = []
    def fetch(**params):
        calls.append(params)
        return _bars("20260106", source="akshare", adjustment="qfq")
    service._provider = SimpleNamespace(fetch_daily=fetch)
    original = path.read_bytes()
    result = service._download_incremental("920001", "测试", "20260106")
    assert not result.success
    assert calls[0]["start_date"] == "20200106"
    assert path.read_bytes() == original


def test_atomic_write_has_unique_temp_and_no_leftovers(tmp_path):
    path = tmp_path / "daily.parquet"
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: atomic_write_parquet(_bars(close=i + 10), path), range(12)))
    assert len(pd.read_parquet(path)) == 1
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize('mode', ['incremental', 'full'])
def test_legacy_sync_without_dates_persists_daily_bars(tmp_path, monkeypatch, mode):
    from datetime import date
    from unittest.mock import Mock
    from trade_view.server.routes import market

    calls = []

    def fetch(**params):
        calls.append(params)
        return _bars(params['end_date'])

    provider = SimpleNamespace(fetch_daily=fetch, get_stock_list=lambda: pd.DataFrame([
        {'symbol': '920001', 'name': '测试'}]))
    monkeypatch.setattr('trade_view.data.sync.build_provider', lambda *args, **kwargs: provider)
    monkeypatch.setattr(market, 'stock_publication_date', lambda: date(2026, 1, 7))
    cfg = SimpleNamespace(data_dir=tmp_path, raw={'providers': {'default': 'tushare'}},
                          sync_settings=lambda: {'workers': 1, 'req_interval': 0})
    run = market._run_sync_daily_job(Mock(), 'old-client', {'mode': mode}, cfg)
    assert run['status'] == 'success' and calls[0]['end_date'] == '20260107'
    assert pd.read_parquet(tmp_path / 'daily' / '920001.parquet').iloc[0]['trade_date'] == pd.Timestamp('2026-01-07')
