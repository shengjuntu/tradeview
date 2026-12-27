"""Persistent, all-reporter synchronization for the embedded collector."""
import json
import logging
from datetime import datetime, timedelta, timezone
from threading import Event, Lock, Thread

from fastapi import HTTPException
from sqlalchemy import select

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import SessionLocal
from trade_view.comtrade.db.models import Setting
from trade_view.comtrade.services.secrets import credential_status
from trade_view.comtrade.services.tasks import generate_missing_tasks
from trade_view.comtrade.services.worker import worker

LOGGER = logging.getLogger(__name__)
ENABLED = "comtrade_global_sync_enabled"
CATALOG = "comtrade_global_sync_catalog"


def _catalog_state(db):
    row = db.get(Setting, CATALOG, populate_existing=True)
    return json.loads(row.value) if row else {}


def _save_catalog(db, state):
    db.merge(Setting(key=CATALOG, value=json.dumps(state, ensure_ascii=False)))
    db.commit()


def _finished_at(job, default):
    # The JobManager stores local wall time in SQLite. astimezone also accepts
    # timestamps with explicit UTC offsets from normalized job responses.
    value = (job or {}).get("finished_at")
    return datetime.fromisoformat(str(value)).astimezone(timezone.utc) if value else default


def _enabled(db):
    return db.scalar(select(Setting.value).where(Setting.key == ENABLED)) == "1"


class GlobalSync:
    def __init__(self, collector):
        self.worker = collector
        self._lock = Lock()
        self._wake = Event()
        self._thread = None
        self._read_job = None
        self._enabled = False
        self._stopping = False
        self._plan_needed = False
        self._error = None

    def attach(self, engine, submit_catalog, read_job):
        """Called by the app's lifespan. The desired state belongs to this database."""
        with self._lock, SessionLocal(bind=engine) as db:
            self._enabled = _enabled(db)
            self._plan_needed = True
            self._stopping = False
            self._error = None
            self._wake.clear()
            self._read_job = read_job
            self._thread = Thread(target=self._run, args=(engine, submit_catalog, read_job),
                                  name="comtrade-global-sync", daemon=True)
            self._thread.start()

    def shutdown(self):
        # Catalog HTTP runs in the application's background job manager. Our
        # thread only submits and checks its job and never waits on the network.
        with self._lock:
            self._stopping = True
            self.worker.pause()
            self._wake.set()
            thread = self._thread
        if thread:
            thread.join()
        self.worker.shutdown()

    def wake(self):
        self._wake.set()

    def set_enabled(self, db, enabled):
        with self._lock:
            if enabled and credential_status(db)["api_key_state"] != "saved":
                raise HTTPException(409, "请先保存可读取的 UN Comtrade 订阅密钥。")
            if _enabled(db) != enabled:
                db.merge(Setting(key=ENABLED, value="1" if enabled else "0"))
                db.commit()
            if self._enabled != enabled:
                self._plan_needed = True
            self._enabled = enabled
            if not enabled:
                # Stop accepting work immediately. A claimed HTTP request can finish.
                self.worker.pause()
            self._wake.set()
        return self.status(db)

    def status(self, db):
        preference = db.get(Setting, ENABLED, populate_existing=True)
        enabled = bool(preference and preference.value == "1")
        catalog = _catalog_state(db)
        refreshing = bool(catalog.get("job_id"))
        # Paused sync still allows an already-running catalogue download to
        # finish. Inspect its durable job state without scheduling any work.
        if refreshing and not enabled and self._read_job:
            job = self._read_job(catalog["job_id"])
            refreshing = bool(job and job["status"] in ("queued", "running", "cancelling"))
            if job and job["status"] == "success":
                catalog["result"] = job["result"]
                catalog["error"] = None
                if job.get("finished_at"):
                    catalog["last_success"] = _finished_at(job, None).isoformat()
            elif not refreshing:
                catalog["error"] = (job or {}).get("message") or "上次目录同步已中断。"
        return {
            "enabled": enabled,
            "has_started": preference is not None,
            "waiting_for_key": enabled and credential_status(db)["api_key_state"] != "saved",
            "catalog_refreshing": refreshing,
            "last_catalog_sync": catalog.get("last_success"),
            "next_catalog_sync": catalog.get("next_check") if enabled else None,
            "last_catalog_result": catalog.get("result"),
            "catalog_error": catalog.get("error"),
            "scheduler_error": self._error,
        }

    def _run(self, engine, submit_catalog, read_job):
        while True:
            self._wake.clear()
            with self._lock:
                if self._stopping:
                    return
                enabled = self._enabled
            delay = None
            if enabled:
                try:
                    with SessionLocal(bind=engine) as db:
                        delay = self._tick(db, submit_catalog, read_job)
                    self._error = None
                except Exception:
                    LOGGER.exception("Comtrade synchronization scheduler will retry")
                    self._error = "调度操作失败，将自动重试。"
                    delay = min(60., settings.comtrade_catalog_retry_seconds)
            self._wake.wait(delay)

    def _tick(self, db, submit_catalog, read_job):
        if credential_status(db)["api_key_state"] != "saved":
            self.worker.pause()
            return 60.0
        with self._lock:
            if self._stopping or not self._enabled:
                return None
            plan = self._plan_needed
            self._plan_needed = False
        if plan:
            try:
                # Seed from local availability before waiting for a fresh download.
                generate_missing_tasks(db)
            except Exception:
                with self._lock:
                    self._plan_needed = True
                raise
        with self._lock:
            if self._stopping or not self._enabled:
                return None
            if plan or not self.worker.running:
                self.worker.start()
        catalog = _catalog_state(db)
        now = datetime.now(timezone.utc)
        poll = settings.comtrade_scheduler_poll_seconds
        if catalog.get("job_id"):
            job = read_job(catalog["job_id"])
            if job and job["status"] in ("queued", "running", "cancelling"):
                return poll
            finished = _finished_at(job, now)
            if job and job["status"] == "success":
                # If planning fails the completed job remains referenced and its
                # catalogue will be retried locally without repeating the download.
                generate_missing_tasks(db)
                self.worker.wake()
                catalog.update(last_success=finished.isoformat(), result=job["result"],
                               failures=0, error=None)
                after = settings.comtrade_catalog_refresh_seconds
            else:
                failures = min(10, catalog.get("failures", 0) + 1)
                after = min(settings.comtrade_catalog_refresh_seconds,
                            settings.comtrade_catalog_retry_seconds * 2 ** (failures - 1))
                catalog.update(failures=failures, error=(job or {}).get("message") or "目录任务已中断，将重新下载。")
            catalog.update(job_id=None, next_check=(finished + timedelta(seconds=after)).isoformat())
            _save_catalog(db, catalog)

        due = datetime.fromisoformat(catalog["next_check"]) if catalog.get("next_check") else now
        if due > now:
            # No task-table scans between catalogue updates. Occasionally check
            # worker health so an unexpected worker exit does not strand the queue.
            return min(60.0, (due - now).total_seconds())
        with self._lock:
            if self._stopping or not self._enabled:
                return None
            catalog.update(job_id=submit_catalog(), next_check=None)
            _save_catalog(db, catalog)
        return poll


global_sync = GlobalSync(worker)
