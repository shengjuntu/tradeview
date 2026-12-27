from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.migrations import initialize_database
from trade_view.comtrade.db.models import Availability, CollectionTask, Setting, utcnow
from trade_view.comtrade.services.comtrade_client import ComtradeAPIError, ComtradeClient
from trade_view.comtrade.services.secrets import encrypt_secret
from trade_view.comtrade.services.tasks import generate_missing_tasks
from trade_view.comtrade.services.worker import CollectorWorker, queue_gate, retry_schedule


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'global.sqlite'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "app_secret_key", "local-test-secret")
    monkeypatch.setattr(settings, "max_task_attempts", 2)
    with sessionmaker(engine, expire_on_commit=False)() as db:
        yield db, engine
    engine.dispose()


def catalog(db, country, period):
    db.add(Availability(dataset_code=f"{country}-{period}", reporter_code=country, period=period,
                        classification_code="H6", total_records=1))


def test_existing_backlog_and_new_releases_follow_country_then_reverse_month(store):
    db, _ = store
    catalog(db, 156, "201602")
    catalog(db, 694, "201603")
    db.commit()
    assert generate_missing_tasks(db)["created"] == 2
    oldest = db.scalar(select(CollectionTask).where(CollectionTask.period == "201602"))
    oldest.priority = 1
    catalog(db, 694, "202610")
    catalog(db, 156, "202610")
    catalog(db, 156, "202611")
    db.commit()
    assert generate_missing_tasks(db, max_new_tasks=1)["created"] == 1
    assert db.scalar(select(CollectionTask).where(CollectionTask.period == "202611"))
    assert generate_missing_tasks(db)["created"] == 2
    assert generate_missing_tasks(db)["created"] == 0
    worker = CollectorWorker()
    first = worker._next_task(db)
    assert (first.period, first.reporter_code) == ("202611", 156)
    # China's months stay ahead of the other reporting areas, even if those publish fresher data.
    catalog(db, 76, "202612")
    db.commit()
    assert generate_missing_tasks(db)["created"] == 1
    assert [(task.reporter_code, task.period) for task in (worker._next_task(db) for _ in range(5))] == [
        (156, "202610"), (156, "201602"), (76, "202612"), (694, "202610"), (694, "201603"),
    ]


def test_reuses_manually_repaired_whole_dataset_with_legacy_blank_filters(store):
    db, _ = store
    catalog(db, 694, "201602")
    db.add(CollectionTask(
        task_key="legacy-hs-repair", availability_dataset_code="694-201602",
        reporter_code=694, period="201602", classification_code="HS",
        flow_code="", partner_code="", cmd_code="", status="completed", returned_records=1,
    ))
    db.commit()
    assert generate_missing_tasks(db)["created"] == 0


@pytest.mark.parametrize("code", [429, 503])
def test_exhausted_transient_resumes_after_cooldown_even_across_startup(store, monkeypatch, code):
    db, engine = store
    catalog(db, 694, "202611")
    db.commit()
    generate_missing_tasks(db)
    worker = CollectorWorker()
    task = worker._next_task(db)

    def outage(*args, **kwargs):
        raise ComtradeAPIError("temporary", status_code=code, retry_after=300)
    monkeypatch.setattr(ComtradeClient, "get_trade_data", outage)
    worker._process(db, task)
    assert task.status == "retry" and task.attempts == 1
    reason, gate_until = queue_gate(db)
    assert reason == "rate_limit" and gate_until >= utcnow() + timedelta(seconds=298)
    assert worker._next_task(db) is None
    task.retry_at = utcnow() - timedelta(seconds=1)
    db.commit()
    worker._process(db, worker._next_task(db))
    assert task.status == "retry" and task.attempts == 2
    assert task.retry_at >= utcnow() + timedelta(hours=23, minutes=59)
    initialize_database(engine, 2)
    db.refresh(task)
    assert task.status == "retry" and retry_schedule(db, utcnow())[:2] == (0, 1)
    assert worker._next_task(db) is None
    task.retry_at = utcnow() - timedelta(seconds=1)
    db.commit()
    monkeypatch.setattr(ComtradeClient, "get_trade_data", lambda *_a, **_k: {
        "data": [{"reporterCode": 694, "period": "202611", "flowCode":"X", "cmdCode":"TOTAL"}], "count":1})
    worker._process(db, worker._next_task(db))
    assert task.status == "completed" and task.returned_records == 1


def test_live_queue_stops_on_denied_key_and_resumes_after_replacement(store, monkeypatch):
    from importlib import import_module
    db, engine = store
    m = import_module("trade_view.comtrade.services.worker")
    monkeypatch.setattr(m, "SessionLocal", sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(settings, "worker_poll_seconds", .01)
    monkeypatch.setattr(settings, "comtrade_requests_per_second", 200)
    attempts = []
    second = Event()

    def request(client, *, reporter, period, **kwargs):
        attempts.append(client.api_key)
        if client.api_key == "old-fixture":
            raise ComtradeAPIError("unauthorized", retryable=False, status_code=401)
        second.set()
        return {"data": [{"reporterCode": reporter, "period": period}], "count": 1}

    monkeypatch.setattr(ComtradeClient, "get_trade_data", request)
    catalog(db, 156, "202611")
    catalog(db, 694, "202611")
    key = Setting(key="comtrade_api_key_enc", value=encrypt_secret("old-fixture"))
    db.add(key)
    db.commit()
    generate_missing_tasks(db)
    worker = CollectorWorker()
    worker.start()
    try:
        deadline = monotonic() + 5
        while queue_gate(db)[0] != "auth_error":
            assert monotonic() < deadline
            db.commit()
            sleep(.01)
        db.commit()
        sleep(.1)
        assert attempts == ["old-fixture"]
        key.value = encrypt_secret("new-fixture")
        worker.credentials_changed(db)
        db.commit()
        worker.wake()
        assert second.wait(5)
        deadline = monotonic() + 5
        while list(db.scalars(select(CollectionTask.status))) != ["completed", "completed"]:
            assert monotonic() < deadline
            db.commit()
            sleep(.01)
        assert queue_gate(db) == (None, None)
        assert attempts == ["old-fixture", "new-fixture", "new-fixture"]
    finally:
        worker.shutdown()


def test_migrate_historical_transient_only_without_touching_permanent_errors(store):
    db, engine = store
    for i, error in enumerate(("UN Comtrade 网络请求失败：Read timed out",
                              "UN Comtrade 返回 HTTP 503：upstream unavailable",
                              "UN Comtrade 返回 HTTP 403：forbidden", "API 响应记录数不一致")):
        db.add(CollectionTask(task_key=str(i), reporter_code=i, period="202611", classification_code="H6",
                              status="failed", last_error=error, attempts=5, updated_at=utcnow()-timedelta(days=2)))
    db.commit()
    initialize_database(engine, 5)
    assert list(db.scalars(select(CollectionTask.status).order_by(CollectionTask.id))) == [
        "retry", "retry", "failed", "failed"]
    assert retry_schedule(db, utcnow())[:2] == (2, 0)


def test_rate_limit_holds_other_countries_until_upstream_deadline(store, monkeypatch):
    from importlib import import_module
    db, engine = store
    m = import_module("trade_view.comtrade.services.worker")
    monkeypatch.setattr(m, "SessionLocal", sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(settings, "worker_poll_seconds", .01)
    monkeypatch.setattr(settings, "comtrade_requests_per_second", 200)
    clock = [utcnow()]
    monkeypatch.setattr(m, "utcnow", lambda: clock[0])
    gated = Event()
    resumed = Event()
    countries = []

    def gate(session):
        reason, until = queue_gate(session, clock[0])
        if reason == "rate_limit":
            gated.set()
        return reason, until

    def request(client, *, reporter, period, **kwargs):
        countries.append(reporter)
        if len(countries) == 1:
            raise ComtradeAPIError("rate limit", status_code=429, retry_after=600)
        if len(countries) == 3:
            resumed.set()
        return {"data": [{"reporterCode": reporter, "period": period}], "count": 1}

    monkeypatch.setattr(m, "queue_gate", gate)
    monkeypatch.setattr(ComtradeClient, "get_trade_data", request)
    for country in (156, 694):
        catalog(db, country, "202611")
    db.commit()
    generate_missing_tasks(db)
    worker = CollectorWorker()
    worker.start()
    try:
        assert gated.wait(5)
        assert countries == [156]
        gated.clear()
        clock[0] += timedelta(seconds=599)
        worker.wake()
        assert gated.wait(5)
        assert countries == [156]
        clock[0] += timedelta(seconds=2)
        worker.wake()
        assert resumed.wait(5)
        assert sorted(countries) == [156, 156, 694]
    finally:
        worker.shutdown()
