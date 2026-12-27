"""Continuous collection over real HTTP, SQLite and Parquet; no UN Comtrade account required."""
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from trade_view.comtrade.core.config import settings
from trade_view.server.app import create_app

API = "/api/v1/comtrade"
FIXTURE_KEY = "local-comtrade-fixture"


class MonthlyFeed:
    """Catalogue releases can be added or delayed while the collector is running."""

    def __init__(self):
        # The source deliberately returns old months first.
        self.releases = [(694, "201602"), (156, "202409"), (694, "202409")]
        self.data_calls = []
        self.catalog_calls = 0
        self.delay_first_data = False
        self.fail_first_data = False
        self.first_data_started = threading.Event()
        self.release_data = threading.Event()
        self.catalog_started = threading.Event()
        self.catalog_returned = threading.Event()
        self.release_catalog = threading.Event()
        self.release_catalog.set()

    def catalog(self):
        self.catalog_calls += 1
        self.catalog_started.set()
        assert self.release_catalog.wait(12), "fixture catalogue request never released"
        datasets = [
            {"datasetCode": f"{country}/{month}", "reporterCode": country, "period": month,
             "classificationCode": "H3", "classificationSearchCode": "HS", "totalRecords": 1}
            for country, month in self.releases.copy()
        ]
        self.catalog_returned.set()
        return datasets

    def trade(self, country, month):
        self.data_calls.append((country, month))
        return [{"reporterCode": country, "period": int(month), "classificationCode": "H3",
                 "cmdCode": "010110", "flowCode": "X", "partnerCode": 0, "primaryValue": 125}]


@pytest.fixture
def upstream(monkeypatch):
    feed = MonthlyFeed()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/public/v1/getDA/C/M/HS":
                rows = feed.catalog()
            elif url.path == "/data/v1/get/C/M/HS" and self.headers.get("Ocp-Apim-Subscription-Key") == FIXTURE_KEY:
                args = parse_qs(url.query)
                rows = feed.trade(int(args["reporterCode"][0]), args["period"][0])
                if len(feed.data_calls) == 1:
                    feed.first_data_started.set()
                    if feed.delay_first_data:
                        assert feed.release_data.wait(12), "fixture trade response never released"
                    if feed.fail_first_data:
                        self.send_error(503, "transient fixture outage")
                        return
            else:
                self.send_error(404)
                return
            body = json.dumps({"data": rows, "count": len(rows)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setattr(settings, "comtrade_base_url", f"http://127.0.0.1:{server.server_port}")
        try:
            yield feed
        finally:
            feed.release_catalog.set()
            feed.release_data.set()
            server.shutdown()
            thread.join()


@pytest.fixture
def config(tmp_path, monkeypatch):
    output = tmp_path / "data"
    path = tmp_path / "settings.yaml"
    path.write_text(f'paths:\n  data_dir: {output}\n  outputs_dir: {tmp_path / "out"}\n', encoding="utf-8")
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_DATA_DIR", str(output / "comtrade"))
    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    monkeypatch.delenv("TRADE_VIEW_COMTRADE_URL", raising=False)
    monkeypatch.setattr(settings, "app_secret_key", "acceptance-fixture-only")
    monkeypatch.setattr(settings, "database_url", "")
    monkeypatch.setattr(settings, "comtrade_safety_reserve", 0)
    monkeypatch.setattr(settings, "comtrade_requests_per_second", 80.0)
    monkeypatch.setattr(settings, "worker_poll_seconds", .02)
    monkeypatch.setattr(settings, "comtrade_catalog_refresh_seconds", .4)
    monkeypatch.setattr(settings, "comtrade_scheduler_poll_seconds", .04)
    return str(path)


def call(client, method, suffix, **kwargs):
    response = client.request(method, API + suffix, **kwargs)
    assert response.is_success, response.text
    return response.json()


def wait_status(client, predicate, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = call(client, "GET", "/sync/status")
        if predicate(status):
            return status
        time.sleep(.04)
    pytest.fail(f"Continuous collection did not reach expected state: {status!r}")


def test_existing_key_collects_all_countries_latest_first_and_discovers_new_month(upstream, config, tmp_path):
    # Simulate upgrading a deployment with an encrypted key already in collector.db.
    with TestClient(create_app(config)) as client:
        call(client, "POST", "/settings/api-key", json={"api_key": FIXTURE_KEY})
    with TestClient(create_app(config)) as client:
        assert call(client, "GET", "/sync/status")["enabled"] is False
        assert upstream.catalog_calls == 0
        assert call(client, "POST", "/sync/start")["enabled"]
        assert call(client, "POST", "/sync/start")["enabled"]
        status = wait_status(client, lambda state: state["completed_datasets"] == 3)
        assert (status["catalog_reporters"], status["catalog_datasets"], status["completed_records"]) == (2, 3, 3)
        assert sorted(upstream.data_calls) == sorted(upstream.releases)
        assert [month for _, month in upstream.data_calls] == ["202409", "202409", "201602"]
        # No UI sync or generate operation between the old history and the new release.
        upstream.releases.append((156, "202410"))
        wait_status(client, lambda state: state["completed_datasets"] == 4)
        assert upstream.data_calls[-1] == (156, "202410")
        assert len(upstream.data_calls) == 4
        assert call(client, "POST", "/sync/pause")["enabled"] is False
        items = call(client, "GET", "/files")
        confirmed = [it for it in items if it["file_type"] == "parquet" and it["complete"]]
        assert sum(pq.ParquetFile(it["path"]).metadata.num_rows for it in confirmed) == 4
    with sqlite3.connect(tmp_path / "data/comtrade/collector.db") as db:
        assert db.execute("SELECT COUNT(*) FROM collection_tasks WHERE parent_id IS NULL").fetchone() == (4,)
    with TestClient(create_app(config)) as client:
        status = call(client, "GET", "/sync/status")
        assert not status["enabled"] and status["completed_records"] == 4


def test_restart_resumes_verified_cache_with_slow_availability_feed(upstream, config, monkeypatch):
    with TestClient(create_app(config)) as client:
        assert client.post(API + "/sync/start").status_code == 409
        call(client, "POST", "/settings/api-key", json={"api_key": FIXTURE_KEY})
        call(client, "POST", "/metadata/availability/sync")
        # Prior deployments may have old, manually generated roots first in the queue.
        call(client, "POST", "/tasks/generate", json={})
        monkeypatch.setattr(settings, "comtrade_daily_limit", 1)
        upstream.catalog_started.clear()
        upstream.release_catalog.clear()
        try:
            call(client, "POST", "/sync/start")
            assert upstream.catalog_started.wait(5)
            status = wait_status(client, lambda state: state["completed_records"] == 1 and state["phase"] == "quota")
            assert status["api_calls_today"] == 1
            assert upstream.data_calls[0][1] == "202409"
        finally:
            upstream.release_catalog.set()
        assert call(client, "GET", "/sync/status")["enabled"]
    monkeypatch.setattr(settings, "comtrade_daily_limit", 100)
    with TestClient(create_app(config)) as client:
        # No click and no manual wake after restarting.
        status = wait_status(client, lambda state: state["completed_records"] == 3)
        assert status["enabled"] and sorted(upstream.data_calls) == sorted(upstream.releases)
        call(client, "POST", "/sync/pause")


def test_pause_while_directory_in_flight_cannot_restart_queue(upstream, config):
    with TestClient(create_app(config)) as client:
        call(client, "POST", "/settings/api-key", json={"api_key": FIXTURE_KEY})
        upstream.release_catalog.clear()
        try:
            call(client, "POST", "/sync/start")
            assert upstream.catalog_started.wait(5)
            assert call(client, "POST", "/sync/pause")["enabled"] is False
        finally:
            upstream.release_catalog.set()
        assert upstream.catalog_returned.wait(5)
    with TestClient(create_app(config)) as client:
        status = call(client, "GET", "/sync/status")
        assert not status["enabled"] and not upstream.data_calls
        # A fresh deliberate start can use any saved metadata from the previous request.
        call(client, "POST", "/sync/start")
        wait_status(client, lambda state: state["completed_records"] == 3)
        assert sorted(upstream.data_calls) == sorted(upstream.releases)
        call(client, "POST", "/sync/pause")


def test_new_release_preempts_older_backfill_and_transient_failure_retries_itself(upstream, config):
    upstream.delay_first_data = True
    upstream.fail_first_data = True
    with TestClient(create_app(config)) as client:
        call(client, "POST", "/settings/api-key", json={"api_key": FIXTURE_KEY})
        try:
            call(client, "POST", "/sync/start")
            assert upstream.first_data_started.wait(5)
            first = upstream.data_calls[0]
            assert first[1] == "202409"
            upstream.releases.append((156, "202410"))
            # Catalogue refresh and task generation must continue during a slow trade request.
            wait_status(client, lambda state: any(
                task["period"] == "202410" for task in call(client, "GET", "/tasks")["items"]))
        finally:
            upstream.release_data.set()
        wait_status(client, lambda state: state["completed_datasets"] == 4)
        assert upstream.data_calls[1] == (156, "202410")
        assert upstream.data_calls.count(first) == 2
        assert len(upstream.data_calls) == 5
        call(client, "POST", "/sync/pause")
