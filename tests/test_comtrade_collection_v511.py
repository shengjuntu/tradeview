from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from time import sleep

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from test_comtrade_continuous_acceptance import API, FIXTURE_KEY, call, config, upstream, wait_status
from test_comtrade_global_queue import store
from trade_view.comtrade.api.continuous import _active_task
from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import SessionLocal
from trade_view.comtrade.db.migrations import initialize_database
from trade_view.comtrade.db.models import ApiUsage, Availability, CollectionTask, DataFile, utcnow
from trade_view.comtrade.reporter_order import REPORTER_RANKS
from trade_view.comtrade.services.comtrade_client import ComtradeAPIError, ComtradeClient
from trade_view.comtrade.services.partitions import FLOW_CODES
from trade_view.comtrade.services.tasks import generate_missing_tasks
from trade_view.comtrade.services.worker import CollectorWorker
from trade_view.server.app import create_app


def _task(reporter, month, status="pending", retry=None):
    return CollectionTask(task_key=f"{reporter}-{month}", reporter_code=reporter, period=month,
                          classification_code="H6", status=status, retry_at=retry)


def test_existing_queue_upgrade_country_priority_and_due_retry(store):
    db, engine = store
    initialize_database(engine, settings.max_task_attempts)
    now = utcnow()
    db.add_all([
        _task(392, "202612"),
        _task(842, "202511"),
        _task(156, "202406"),
        _task(276, "202410"),
        _task(156, "202511"),
        _task(840, "202512"),
        _task(9999, "202612"),
        _task(704, "202510", "retry", now - timedelta(seconds=1)),
        _task(156, "202412", "retry", now + timedelta(hours=1)),
        _task(156, "202401", "completed"),
    ])
    db.commit()
    db.close()
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX ix_task_queue_reporter_rank")
        conn.exec_driver_sql("ALTER TABLE collection_tasks DROP COLUMN reporter_rank")
        conn.exec_driver_sql("DELETE FROM settings WHERE key = 'migration.comtrade.reporter_order.2025'")
    initialize_database(engine, settings.max_task_attempts)
    worker = CollectorWorker()
    seen = []
    for _ in range(8):
        ahead = worker.peek_next(db, utcnow())
        got = worker._next_task(db)
        assert ahead.id == got.id
        seen.append((got.reporter_code, got.period))
    assert seen == [
        (156, "202511"), (156, "202406"), (840, "202512"), (842, "202511"),
        (276, "202410"), (392, "202612"), (704, "202510"), (9999, "202612"),
    ]
    assert worker._next_task(db) is None
    assert db.scalar(select(CollectionTask.status).where(CollectionTask.task_key == "156-202401")) == "completed"
    assert REPORTER_RANKS[156] == 1 and REPORTER_RANKS[840] == REPORTER_RANKS[842] == 2


def test_due_retry_and_first_attempt_share_the_same_country_rank(store):
    db, _ = store
    db.add_all([
        _task(156, "202612"),
        _task(156, "202610", "retry", utcnow() - timedelta(seconds=1)),
        _task(156, "202611", "retry", utcnow() - timedelta(seconds=1)),
        _task(842, "202612", "retry", utcnow() - timedelta(seconds=1)),
    ])
    db.commit()
    worker = CollectorWorker()
    assert [worker._next_task(db).period for _ in range(4)] == ["202611", "202612", "202610", "202612"]


def test_catalogue_over_cap_splits_before_request_and_reconciles_verified_children(store, monkeypatch):
    db, _ = store
    db.add(Availability(dataset_code="georgia", reporter_code=268, reporter_desc="Georgia",
                        period="202610", classification_code="H6", total_records=234244))
    db.commit()
    generate_missing_tasks(db)
    worker = CollectorWorker()
    root = worker._next_task(db)
    requested = []

    def request(_, reporter, period, classification, flow, partner, commodity, *, breakdown_mode):
        requested.append((flow, breakdown_mode))
        count = {"M": 49000, "X": 49500, "RX": 49900, "RM": 49844, "MIP": 36000}.get(flow, 0)
        row = dict(reporterCode=reporter, period=period, classificationCode="H6", flowCode=flow, cmdCode="850152")
        return {"count": count, "data": [row] * count}

    monkeypatch.setattr(ComtradeClient, "get_trade_data", request)
    with worker.activity.tracking(root):
        worker._process(db, root)
    assert root.status == "split" and root.attempts == 0
    assert root.returned_records == 0 and not requested and db.scalar(select(ApiUsage.calls)) is None
    assert any(event["stage"] == "split" for event in worker.activity.snapshot()["events"])
    children = list(db.scalars(select(CollectionTask).where(CollectionTask.parent_id == root.id)))
    assert {task.flow_code for task in children} == set(FLOW_CODES)
    # Keep the actual file-writing checks fast while preserving the original screenshot's count and row cap proof.
    for task in children[:-1]:
        worker._process(db, task)
    last = worker._next_task(db, children[-1].id)
    with worker.activity.tracking(last):
        state = _active_task(db, worker.activity.snapshot()["current"])
        assert state["parts_done"] == len(children) - 1
        assert state["parts_total"] == len(children)
        assert state["root_task_id"] == root.id and "lease_token" not in state
        worker._process(db, last)
    assert root.status == "completed", root.last_error
    assert root.returned_records == 234244
    assert db.scalar(select(ApiUsage.calls)) == len(FLOW_CODES)
    assert all(flow and mode == "plus" for flow, mode in requested)
    assert sum(db.scalars(select(DataFile.records).where(DataFile.file_type == "parquet")).all()) == 234244


def test_background_worker_recovers_owned_claim_after_thread_failure(store, monkeypatch):
    db, engine = store
    db.add_all([_task(842, "202611"), _task(156, "202610")])
    db.commit()
    monkeypatch.setattr(SessionLocal, "kw", {"bind": engine, "expire_on_commit": False})
    reached = threading.Event()
    worker = CollectorWorker()
    calls = []

    def forced_failure(session, task):
        calls.append((task.reporter_code, task.lease_token))
        reached.set()
        if len(calls) == 1:
            raise RuntimeError("Injected unavailable task settlement")
        task.status, task.lease_token = "empty", None
        session.commit()
        worker.pause()

    monkeypatch.setattr(worker, "_process", forced_failure)
    try:
        worker.start()
        assert reached.wait(5)
        worker._thread.join(5)
        assert not worker.running
        assert db.scalar(select(CollectionTask.status).where(CollectionTask.reporter_code == 156)) == "running"
        reached.clear()
        worker.start()
        assert reached.wait(5)
        worker._thread.join(5)
        assert not worker.running
        assert [code for code, _ in calls] == [156, 156]
        assert calls[0][1] != calls[1][1]
        assert db.scalar(select(CollectionTask.attempts).where(CollectionTask.reporter_code == 156)) == 2
        assert db.scalar(select(CollectionTask.status).where(CollectionTask.reporter_code == 842)) == "pending"
    finally:
        worker.shutdown()


def test_api_reports_actual_waiting_then_durable_finish_and_next_country(upstream, config):
    upstream.releases = [(842, "202612"), (156, "202610")]
    upstream.delay_first_data = True
    with TestClient(create_app(config)) as client:
        call(client, "POST", "/settings/api-key", json={"api_key": FIXTURE_KEY})
        try:
            call(client, "POST", "/sync/start")
            assert upstream.first_data_started.wait(5)
            status = call(client, "GET", "/sync/status")
            assert status["phase"] == "syncing" and status["gdp_year"] == 2025
            current = status["current_task"]
            assert current["reporter_code"] == 156 and current["stage"] == "requesting"
            assert current["elapsed_seconds"] >= 0 and "parts_rows" not in current
            assert status["next_task"]["reporter_code"] == 842
            assert "lease_token" not in json.dumps(status)
            paused = call(client, "POST", "/sync/pause")
            assert paused["phase"] == "pausing" and paused["current_task"]["task_id"] == current["task_id"]
        finally:
            upstream.release_data.set()
        done = wait_status(client, lambda s: s["phase"] == "paused" and s["completed_records"] == 1)
        assert [item["stage"] for item in done["recent_events"] if item["task_id"] == current["task_id"]][:3] == [
            "completed", "committing", "checking_files",
        ]
        assert upstream.data_calls == [(156, "202610")]
        call(client, "POST", "/sync/start")
        wait_status(client, lambda s: s["completed_datasets"] == 2)
        assert upstream.data_calls[-1] == (842, "202612")


def test_streaming_reports_bytes_and_rejects_truncated_http_body(store, monkeypatch):
    db, _ = store
    task = _task(156, "202611")
    db.add(task)
    db.commit()
    body = json.dumps({"data": [], "count": 0, "padding": "x" * 17000}).encode()
    first_chunk = threading.Event()
    release = threading.Event()
    truncated = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[:8192])
            self.wfile.flush()
            first_chunk.set()
            assert release.wait(5)
            if not truncated.is_set():
                self.wfile.write(body[8192:])

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr(settings, "comtrade_base_url", f"http://127.0.0.1:{server.server_port}")
        serve = threading.Thread(target=server.serve_forever, daemon=True)
        serve.start()
        client = ComtradeClient("fixture")
        worker = CollectorWorker()
        outcome = []

        def receive():
            with worker.activity.tracking(task):
                outcome.append(client.get_trade_data(156, "202611", "HS"))

        fetch = threading.Thread(target=receive, daemon=True)
        fetch.start()
        try:
            assert first_chunk.wait(5)
            for _ in range(200):
                active = worker.activity.snapshot()["current"]
                if active and active["received_bytes"] == 8192:
                    break
                sleep(0.01)
            assert active and active["stage"] == "receiving" and active["received_bytes"] == 8192
        finally:
            release.set()
            fetch.join(5)
            truncated.set()
            try:
                with pytest.raises(ComtradeAPIError, match="网络请求失败") as error:
                    client.get_trade_data(156, "202611", "HS")
                assert error.value.retryable
            finally:
                server.shutdown()
                serve.join(5)
        assert outcome and outcome[0]["count"] == 0
