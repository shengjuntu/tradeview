"""Simulate Shanghai trading days without a Tushare subscription or live network."""
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from test_stock_smart_sync import Job, Source, fetched

from trade_view.collection import repository
from trade_view.collection.service import CollectionService
from trade_view.collection.stock_sync import CHINA_TIME, run_stock_sync
from trade_view.server.app import create_app
from trade_view.server.jobs import ActiveJobConflict
from trade_view.server.stock_auto import StockAutoSync, plan
from trade_view.server.stock_live import StockSnapshot, snapshot_rows


def clock(hour, minute=0, second=0, day=8):
    return datetime(2026, 5, day, hour, minute, second, tzinfo=CHINA_TIME)


@pytest.fixture
def market(tmp_path, monkeypatch):
    feed = Source()
    service = CollectionService(tmp_path, {"request_interval": 0, "retries": 0}, client=feed)
    try:
        def execute(now, indicators=False):
            monkeypatch.setattr(repository, "utc_now", lambda: now.astimezone(timezone.utc).isoformat())
            feed.calls.clear()
            payload, _ = plan(service, now, 30, indicators)
            if payload:
                return run_stock_sync(service, Job(), "auto-test", payload, now=now)
            return None

        yield service, feed, execute
    finally:
        service.close()


def test_opening_refresh_post_close_retries_and_confirmation(market):
    service, feed, execute = market
    assert execute(clock(8, 45))["status"] == "success"
    assert fetched(feed) == ["20260507", "20260506"]
    assert sum(api == "stock_basic" for api, _ in feed.calls) == 3
    assert execute(clock(9, 24)) is None
    assert execute(clock(9, 25))["status"] == "success"
    assert [api for api, _ in feed.calls] == ["stock_basic"] * 3
    assert execute(clock(14, 59, 59)) is None
    assert plan(service, clock(14, 59, 59), 30, False)[1] == 1
    feed.empty.add("20260508")
    assert execute(clock(15))["empty_days"] == 1
    assert fetched(feed) == ["20260508"]
    assert execute(clock(15, 0, 29)) is None
    feed.empty.clear()
    assert execute(clock(15, 0, 30))["downloaded_days"] == 1
    assert fetched(feed) == ["20260508"]
    assert execute(clock(15, 1)) is None
    assert execute(clock(17, 5))["downloaded_days"] == 1
    assert fetched(feed) == ["20260508"]
    assert execute(clock(17, 6)) is None
    assert execute(clock(15, day=9))["status"] == "success"
    assert not fetched(feed)
    assert service.query("daily")["total"] == 6


def test_indicators_are_optional_and_not_allowed_to_hold_up_prices(market):
    service, feed, execute = market
    feed.denied_metrics = True
    result = execute(clock(15, 5), indicators=True)
    assert result["status"] == "partial"
    assert fetched(feed)[0] == "20260508"
    assert service.query("daily")["total"] == 6
    assert service.query("daily_basic")["total"] == 0
    assert execute(clock(15, 6), indicators=True) is None


def test_incomplete_stock_master_retries_only_the_due_exchange(market):
    service, feed, execute = market
    feed.denied_exchange = "BSE"
    assert execute(clock(8, 45))["status"] == "partial"
    assert service.query("stock_basic")["total"] == 2
    assert execute(clock(8, 50)) is None
    feed.denied_exchange = None
    assert execute(clock(10))["status"] == "success"
    assert service.query("stock_basic")["total"] == 3
    assert not fetched(feed)


def test_rt_session_units_staleness_and_isolation(market, monkeypatch):
    service, feed, execute = market
    rt = StockSnapshot(service, {"realtime": True}, True)
    assert rt.check(clock(10)) == 5 and not feed.calls
    execute(clock(9, 25))
    feed.calls.clear()

    def realtime(api, **params):
        feed.calls.append((api, params))
        return pd.DataFrame([
            {"ts_code": "600000.SH", "trade_time": "2026-05-08 10:00:00", "name": "浦发银行",
             "pre_close": 10, "open": 10, "close": 11, "vol": 105, "amount": 1100},
            {"ts_code": "000001.SZ", "trade_time": "20260507150000", "close": 9},
        ])

    monkeypatch.setattr(feed, "query", realtime)
    rt.check(clock(9, 29))
    rt.check(clock(11, 30))
    rt.check(clock(15))
    assert not feed.calls
    assert rt.check(clock(10)) == 5
    assert len(feed.calls) == 1 and feed.calls[0][0] == "rt_k"
    assert "trade_time" in feed.calls[0][1]["fields"]
    result = rt.quotes("浦发", 0, 30, now=clock(10, 0, 1))
    row = result["items"][0]
    assert result["total"] == 1 and row["pct_chg"] == 10
    assert row["volume"] == 105 and row["amount"] == 1100
    assert rt.quotes("", 0, 30, now=clock(10, 0, 20))["items"] == []
    assert not service.repo.verified_stock_days("daily", "20260508", "20260508")
    assert service.query("daily")["total"] == 4
    assert len(feed.calls) == 1
    with pytest.raises(ValueError):
        snapshot_rows(pd.DataFrame([{"ts_code": "000001.SZ", "close": 0}]), clock(10))

    def deny(*args, **kwargs):
        raise RuntimeError("权限不足")

    monkeypatch.setattr(feed, "query", deny)
    assert rt.check(clock(10, 1)) == 3600
    assert not rt.quotes("", 0, 10, now=clock(10, 1))["items"]


def test_missing_token_and_disabled_and_manual_conflict(market, tmp_path, monkeypatch):
    class Busy:
        def submit(self, *args, **kwargs):
            assert kwargs["reuse_active"]
            raise ActiveJobConflict("existing")

    service, feed, _ = market
    scheduler = StockAutoSync(service, Busy())
    assert scheduler.check(clock(15)) == 5 and not feed.calls
    service.settings["stock_auto"] = {"enabled": False, "realtime": True}
    disabled = StockAutoSync(service, Busy())
    disabled.start()
    assert not disabled.status()["running"] and not disabled.live.enabled
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    unconfigured = CollectionService(tmp_path / "offline")
    try:
        worker = StockAutoSync(unconfigured, Busy())
        worker.start()
        assert not worker.status()["running"]
    finally:
        unconfigured.close()


def test_server_starts_once_without_a_browser_and_reuses_ledger(tmp_path, monkeypatch):
    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    config = tmp_path / "test.yaml"
    config.write_text(f"paths:\n  data_dir: {tmp_path / 'data'}\n  outputs_dir: {tmp_path / 'out'}\n"
                      "collection:\n  request_interval: 0\n  retries: 0\n  stock_auto:\n    enabled: true\n")
    feed = Source()
    feed.open_days = {(datetime.now(CHINA_TIME).date() - timedelta(days=1)).strftime("%Y%m%d")}
    app = create_app(str(config), collection_client=feed)
    worker = app.state.stock_auto
    with TestClient(app) as client:
        for _ in range(500):
            if worker.last_job and app.state.job_manager.get_job(worker.last_job)["terminal"]:
                break
            time.sleep(.025)
        else:
            pytest.fail("No background sync")
        assert fetched(feed) == list(feed.open_days)
        overview = client.get("/api/v1/stocks/overview").json()["data"]
        assert overview["automation"]["running"]
        assert overview["latest_job"]["payload"]["automatic"]
        assert overview["total_rows"] == 2
        heartbeat = client.get("/api/v1/stocks/automation").json()["data"]
        assert heartbeat["latest_job"]["job_id"] == worker.last_job
        n = len(feed.calls)
        assert not client.get("/api/v1/stocks/realtime").json()["data"]["items"]
        assert plan(app.state.collection_service, datetime.now(CHINA_TIME), 30, False)[0] is None
        assert n == len(feed.calls)
    assert not worker.status()["running"]

    restarted = create_app(str(config), collection_client=feed)
    with TestClient(restarted) as client:
        for _ in range(400):
            if restarted.state.stock_auto.next_check:
                break
            time.sleep(.025)
        assert restarted.state.stock_auto.next_check
        assert not restarted.state.stock_auto.error
        assert restarted.state.stock_auto.last_job is None
        assert n == len(feed.calls)
        assert client.get("/api/v1/stocks/overview").json()["data"]["total_rows"] == 2
