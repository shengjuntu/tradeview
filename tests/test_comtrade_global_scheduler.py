import time
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import Base, SessionLocal
from trade_view.comtrade.db.models import Availability, CollectionTask, Setting
from trade_view.comtrade.services.global_sync import GlobalSync
from trade_view.comtrade.services.secrets import encrypt_secret


class Collector:
    def __init__(self):
        self.running = False
        self.starts = 0

    def start(self):
        self.starts += 1
        self.running = True

    def pause(self):
        self.running = False

    def wake(self):
        pass

    shutdown = pause


class CatalogJobs:
    def __init__(self):
        self.jobs = {}

    def submit(self):
        key = str(len(self.jobs) + 1)
        self.jobs[key] = {"status": "running", "message": "下载目录"}
        return key


def wait_for(condition, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(.01)
    assert condition()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "app_secret_key", "fixture-store-secret")
    monkeypatch.setattr(settings, "comtrade_scheduler_poll_seconds", .02)
    monkeypatch.setattr(settings, "comtrade_catalog_retry_seconds", .15)
    monkeypatch.setattr(settings, "comtrade_catalog_refresh_seconds", 10)
    engine = create_engine(f"sqlite:///{tmp_path / 'test.sqlite'}")
    Base.metadata.create_all(engine)
    collector, jobs = Collector(), CatalogJobs()

    @contextmanager
    def running():
        service = GlobalSync(collector)
        service.attach(engine, jobs.submit, jobs.jobs.get)
        try:
            yield service
        finally:
            service.shutdown()

    try:
        yield lambda: SessionLocal(bind=engine), collector, jobs, running
    finally:
        engine.dispose()


def available(code, reporter, period):
    return Availability(dataset_code=code, reporter_code=reporter, period=period,
                        classification_code="H6", api_classification="HS", total_records=80)


def test_cached_work_precedes_catalog_and_persisted_pause_survives_restart(setup):
    sessions, worker, jobs, running = setup
    with sessions() as db:
        db.add_all([available("older", 10, "202201"), available("latest", 11, "202501")])
        db.commit()
    with running() as service:
        with sessions() as db:
            assert not service.status(db)["enabled"]
            assert not service.status(db)["has_started"]
            with pytest.raises(HTTPException) as error:
                service.set_enabled(db, True)
            assert error.value.status_code == 409
            assert not jobs.jobs and not worker.running
            db.add(Setting(key="comtrade_api_key_enc", value=encrypt_secret("fixture-api-key")))
            db.commit()
            service.set_enabled(db, True)
            service.set_enabled(db, True)
        wait_for(lambda: len(jobs.jobs) == 1 and worker.running)
        with sessions() as db:
            assert [r.availability_dataset_code for r in db.scalars(
                select(CollectionTask).order_by(CollectionTask.id))] == ["latest", "older"]
            assert service.status(db)["catalog_refreshing"]
            service.set_enabled(db, False)
            assert not worker.running

    with running() as service, sessions() as db:
        assert not service.status(db)["enabled"]
        assert not worker.running
        stamp = datetime.now(timezone.utc).isoformat()
        jobs.jobs["1"] = {"status": "success", "result": {"received": 3}, "finished_at": stamp}
        paused = service.status(db)
        assert paused["has_started"] and not paused["catalog_refreshing"]
        assert paused["last_catalog_sync"] == stamp
        assert not paused["next_catalog_sync"] and paused["last_catalog_result"] == {"received": 3}
        db.add(available("new", 12, "202602"))
        db.commit()
        service.set_enabled(db, True)
        wait_for(lambda: bool(service.status(db)["last_catalog_sync"]))
        assert service.status(db)["last_catalog_result"] == {"received": 3}
        assert len(jobs.jobs) == 1
        assert len(db.scalars(select(CollectionTask)).all()) == 3

    with running() as service, sessions() as db:
        wait_for(lambda: worker.running)
        assert service.status(db)["enabled"]
        assert len(jobs.jobs) == 1
        assert len(db.scalars(select(CollectionTask)).all()) == 3


def test_unavailable_catalog_retries_locally_and_keeps_existing_queue(setup):
    sessions, worker, jobs, running = setup
    with running() as service, sessions() as db:
        db.add_all([Setting(key="comtrade_api_key_enc", value=encrypt_secret("fixture-api-key")),
                    available("old", 69, "201603")])
        db.commit()
        service.set_enabled(db, True)
        wait_for(lambda: bool(jobs.jobs))
        jobs.jobs["1"] = {"status": "failed", "message": "upstream timed out"}
        wait_for(lambda: service.status(db)["catalog_error"] == "upstream timed out")
        assert worker.running and db.scalar(select(CollectionTask)).availability_dataset_code == "old"
        assert service.status(db)["next_catalog_sync"].endswith("+00:00")
        wait_for(lambda: len(jobs.jobs) == 2)
        jobs.jobs["2"] = {"status": "success", "result": {"received": 1, "updated": 1}}
        wait_for(lambda: bool(service.status(db)["last_catalog_sync"]))
        assert service.status(db)["catalog_error"] is None
        assert len(db.scalars(select(CollectionTask)).all()) == 1


def test_replans_committed_catalog_before_starting_another_download(setup, monkeypatch):
    from trade_view.comtrade.services import global_sync as module
    sessions, worker, jobs, running = setup
    monkeypatch.setattr(settings, "comtrade_catalog_retry_seconds", .04)
    original = module.generate_missing_tasks
    calls = []

    def flaky(db):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("temporary lock during planning")
        return original(db)

    monkeypatch.setattr(module, "generate_missing_tasks", flaky)
    with running() as service, sessions() as db:
        db.add(Setting(key="comtrade_api_key_enc", value=encrypt_secret("fixture-api-key")))
        db.commit()
        service.set_enabled(db, True)
        wait_for(lambda: bool(jobs.jobs))
        db.add(available("newdata", 10, "202404"))
        db.commit()
        jobs.jobs["1"] = {"status": "success", "result": {"received": 1}}
        wait_for(lambda: bool(service.status(db)["last_catalog_sync"]))
        assert len(calls) == 3
        assert len(jobs.jobs) == 1
        assert db.scalar(select(CollectionTask)).availability_dataset_code == "newdata"


def test_catalog_sync_runs_during_slow_jobs(tmp_path):
    from threading import Event
    from trade_view.server.jobs import JobManager, SQLiteJobDatabase

    manager = JobManager(SQLiteJobDatabase(tmp_path / "jobs.sqlite"))
    occupied, release, refreshed = Event(), Event(), Event()

    def slow(*args):
        occupied.set()
        assert release.wait(5)

    try:
        manager.submit("specialized_sync", {}, slow)
        assert occupied.wait(2)
        manager.submit("comtrade_availability_sync", {}, lambda *args: refreshed.set())
        assert refreshed.wait(2)
    finally:
        release.set()
        manager.shutdown()
