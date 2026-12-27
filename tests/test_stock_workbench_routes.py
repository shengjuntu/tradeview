import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
from fastapi.testclient import TestClient

from trade_view.server.app import create_app
from trade_view.server.routes import stock_workbench
from trade_view.server.stock_retries import retry_items, retry_payload, StockRetryRequest


def write_settings(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text(
        f"paths:\n  data_dir: {tmp_path / 'stock'}\n  outputs_dir: {tmp_path / 'out'}\n"
        "collection:\n  retries: 0\n  request_interval: 0\n  token_env: TEST_STOCK_SYNC_TOKEN\n",
        encoding="utf-8",
    )
    return str(path)


def wait_job(client, job_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = client.get("/api/v1/jobs/" + job_id).json()["data"]
        if job["terminal"]:
            return job
        time.sleep(.02)
    raise AssertionError("worker did not reach terminal status")


def test_stock_job_attaches_from_two_tabs_and_recovers_after_restart(tmp_path, monkeypatch):
    settings = write_settings(tmp_path)
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "test-stock-access")
    monkeypatch.delenv("TEST_STOCK_SYNC_TOKEN", raising=False)
    entered, released = threading.Event(), threading.Event()
    ran = []

    def run(collection, jobs, job_id, payload):
        ran.append(job_id)
        entered.set()
        assert released.wait(timeout=10)
        return {"status": "success", "rows": 3}

    monkeypatch.setattr(stock_workbench, "run_stock_sync", run)
    url = "/api/v1/stocks"
    headers = {"X-API-Key": "test-stock-access"}
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get(url + "/overview").status_code == 401
        assert client.post(url + "/sync").status_code == 401
        client.headers.update(headers)
        initial = client.get(url + "/overview").json()["data"]
        assert initial["latest_job"] is None
        assert initial["total_rows"] == 0
        assert initial["tushare_configured"] is False
        assert initial["token_env"] == "TEST_STOCK_SYNC_TOKEN"
        assert initial["window"]["start_date"] <= initial["window"]["end_date"]
        assert client.get(url + "/symbols").json()["data"]["items"] == []
        assert client.get(url + "/candles", params={"ts_code": "000001", "limit": 250}).json()["data"]["items"] == []
        assert client.get(url + "/candles", params={"ts_code": "000001", "limit": "0"}).status_code == 422
        assert client.post(url + "/sync", json={"start_date": "yesterday"}).status_code == 422

        def submit(_):
            r = client.post(url + "/sync")
            assert r.status_code == 202, r.text
            return r.json()["data"]["job"]["job_id"]

        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                ids = list(pool.map(submit, range(3)))
            assert len(set(ids)) == 1
            assert entered.wait(timeout=3)
            job_id = ids[0]
            assert client.get(url + "/overview").json()["data"]["latest_job"]["job_id"] == job_id
            assert client.post(url + "/sync", json={"include_daily_basic": True}).status_code == 409
        finally:
            released.set()
        assert wait_job(client, job_id)["result"]["rows"] == 3
        assert ran == [job_id]
        replacement = client.post(url + "/sync", json={}).json()["data"]["job"]["job_id"]
        assert replacement != job_id
        wait_job(client, replacement)
        job_db = app.state.job_db.db_path

    # A crashed process leaves an active row in SQLite; restart exposes the
    # interruption on the stock page and a new click can resume the day's work.
    with sqlite3.connect(job_db) as conn:
        conn.execute("UPDATE system_job SET status='running', finished_at=NULL WHERE job_id=?", [replacement])
    with TestClient(create_app(settings), headers=headers) as client:
        recovered = client.get(url + "/overview").json()["data"]["latest_job"]
        assert recovered["job_id"] == replacement and recovered["status"] == "interrupted"
        resumed = client.post(url + "/sync").json()["data"]["job"]["job_id"]
        assert resumed != replacement
        wait_job(client, resumed)
        assert client.get(url + "/overview").json()["data"]["latest_job"]["job_id"] == resumed


def test_partial_sync_retries_missing_day_and_serves_committed_candles(tmp_path, monkeypatch):
    class MarketFeed:
        def __init__(self):
            self.days = []
            self.requests = []
            self.ready = False

        def query(self, api_name, **params):
            if api_name == "trade_cal":
                dates = pd.date_range(params["start_date"], params["end_date"])
                if not self.days:
                    self.days = [d.strftime("%Y%m%d") for d in dates if d.weekday() < 5][-3:]
                return pd.DataFrame([
                    {"exchange": params.get("exchange", "SSE"), "cal_date": d.strftime("%Y%m%d"),
                     "is_open": int(d.strftime("%Y%m%d") in self.days)} for d in dates
                ])
            if api_name == "stock_basic":
                exchange = params["exchange"]
                code = {"SSE": "600000.SH", "SZSE": "000001.SZ", "BSE": "920000.BJ"}[exchange]
                return pd.DataFrame([{"ts_code": code, "symbol": code[:6], "name": "测试样本",
                                      "exchange": exchange, "list_status": "L"}])
            assert api_name == "daily"
            day = params["trade_date"]
            self.requests.append(day)
            if day in self.days[:2] and not self.ready:
                return pd.DataFrame()
            return pd.DataFrame([{"trade_date": day, "ts_code": "000001.SZ", "open": 10., "low": 9.,
                                  "high": 12., "close": 11., "pre_close": 10., "vol": 120., "amount": 1.2}])

    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    feed = MarketFeed()
    app = create_app(write_settings(tmp_path), collection_client=feed)
    with TestClient(app) as client:
        def sync(retry=None):
            submitted = (client.post("/api/v1/stocks/sync/retry", json=retry) if retry
                         else client.post("/api/v1/stocks/sync"))
            assert submitted.status_code == 202, submitted.text
            job_id = submitted.json()["data"]["job"]["job_id"]
            return wait_job(client, job_id)

        first = sync()
        assert first["status"] == "partial", first
        snapshot = client.get("/api/v1/stocks/overview").json()["data"]
        assert snapshot["total_rows"] == 1
        assert snapshot["latest_date"] == feed.days[2]
        assert sorted(item["trade_date"] for item in snapshot["retry_items"]) == feed.days[:2]
        quotes = client.get("/api/v1/stocks/quotes").json()["data"]
        assert quotes["trade_date"] == feed.days[2] and quotes["total"] == 1
        assert quotes["items"][0]["close"] == 11. and quotes["items"][0]["volume"] == 12000
        assert client.get("/api/v1/stocks/quotes", params={"date": feed.days[0]}).json()["data"]["total"] == 0
        feed.ready = True
        def request_for(day):
            return {"job_id": first["job_id"], "stage": "daily", "trade_date": day}
        assert client.post("/api/v1/stocks/sync/retry", json=request_for(feed.days[2])).status_code == 409
        assert sync(request_for(feed.days[0]))["status"] == "success"
        recap = client.get("/api/v1/stocks/overview").json()["data"]
        assert [item["trade_date"] for item in recap["retry_items"]] == [feed.days[1]]
        assert recap["last_full_job"]["job_id"] == first["job_id"]
        assert client.post("/api/v1/stocks/sync/retry", json=request_for(feed.days[0])).status_code == 409
        assert sync(request_for(feed.days[1]))["status"] == "success"
        assert [feed.requests.count(d) for d in feed.days] == [2, 2, 1]
        snapshot = client.get("/api/v1/stocks/overview").json()["data"]
        assert snapshot["total_rows"] == 3 and snapshot["stock_count"] == 1
        assert snapshot["retry_items"] == []
        assert snapshot["latest_stock_count"] == 1
        assert client.get("/api/v1/stocks/symbols", params={"q": "测试样本"}).json()["data"]["items"][0]["ts_code"] == "000001.SZ"
        series = client.get("/api/v1/stocks/candles", params={"ts_code": "000001", "limit": 60}).json()["data"]
        assert [r["trade_date"] for r in series["items"]] == feed.days
        assert all(r["close"] == 11. and r["volume"] == 12000 for r in series["items"])


def test_stage_repairs_keep_unrelated_calendar_exchange_and_metric_failures():
    def job(identifier, payload, stages):
        return {"job_id": identifier, "terminal": True, "payload": payload,
                "result": {"start_date": "20261101", "end_date": "20261120", "stages": stages}}

    def stage(name, status, scopes=()):
        return {"stage": name, "status": status, "message": "fixture", "failed_items": list(scopes)}

    ranges = [{"start_date": "20261101", "end_date": "20261105"},
              {"start_date": "20261112", "end_date": "20261120"}]
    original = job("A", {"include_daily_basic": True}, [
        stage("stock_basic", "partial", [{"exchange": "BSE"}, {"exchange": "SZSE"}]),
        stage("calendar", "partial", ranges), stage("daily", "blocked"), stage("daily_basic", "blocked")])
    calendar = retry_payload(StockRetryRequest(job_id="A", stage="calendar", **ranges[1]), [original])
    assert calendar == {"stage": "calendar", **ranges[1]}
    assert retry_payload(StockRetryRequest(job_id="A", stage="calendar", start_date="20261001", end_date="20261130"),
                         [original]) is None
    recovered = job("B", calendar, [stage("calendar", "success")])
    names = retry_payload(StockRetryRequest(job_id="A", stage="stock_basic", exchange="BSE"), [original, recovered])
    assert names["exchanges"] == ["BSE"]
    fixed_names = job("C", names, [stage("stock_basic", "success")])
    history = [original, recovered, fixed_names]
    actual = retry_items(history)
    assert [(i["stage"], i.get("exchange"), i.get("start_date")) for i in actual] == [
        ("stock_basic", "SZSE", None), ("calendar", None, "20261101"),
        ("daily", None, None), ("daily_basic", None, None)]
    # After fixing the dependency, recalculate only metrics in the original window.
    metrics = retry_payload(StockRetryRequest(job_id="A", stage="daily_basic"), history)
    history.append(job("D", metrics, [stage("daily_basic", "failed", [{"trade_date": "20261112"}])]))
    failures = retry_items(history)
    assert failures[-1]["job_id"] == "D" and failures[-1]["trade_date"] == "20261112"
    assert retry_payload(StockRetryRequest(job_id="A", stage="daily_basic"), history) is None
    assert retry_payload(StockRetryRequest(job_id="D", stage="daily_basic", trade_date="20261112"), history) == {
        **metrics, "trade_date": "20261112"}
