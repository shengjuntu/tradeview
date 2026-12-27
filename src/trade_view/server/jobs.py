from __future__ import annotations

import json
import hashlib
import queue
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import pandas as pd

from trade_view.server.utils import to_jsonable, redact_sensitive, redact_text, secret_values


JOB_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS system_job (
    job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    progress_current INTEGER DEFAULT 0,
    progress_total INTEGER DEFAULT 0,
    current_item TEXT,
    success_count INTEGER DEFAULT 0,
    failed_count INTEGER DEFAULT 0,
    skipped_count INTEGER DEFAULT 0,
    message TEXT,
    payload_json TEXT,
    result_json TEXT,
    error_json TEXT
);

CREATE TABLE IF NOT EXISTS system_job_item (
    job_id TEXT NOT NULL,
    seq_no INTEGER NOT NULL,
    item_key TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    rows INTEGER DEFAULT 0,
    message TEXT,
    detail_json TEXT,
    PRIMARY KEY(job_id, seq_no)
);

CREATE INDEX IF NOT EXISTS idx_system_job_type_status_created
ON system_job(job_type, status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_system_job_type
ON system_job(job_type);

CREATE INDEX IF NOT EXISTS idx_system_job_created
ON system_job(created_at DESC);

CREATE INDEX IF NOT EXISTS idx_system_job_item_job_seq
ON system_job_item(job_id, seq_no);
"""


def _ts() -> datetime:
    return datetime.now().replace(tzinfo=None)


def _json_dumps(obj: Any) -> str | None:
    if obj is None:
        return None
    return json.dumps(to_jsonable(redact_sensitive(obj)), ensure_ascii=False, default=str, allow_nan=False)


def _bind_value(value: Any) -> Any:
    """Convert pandas/numpy/datetime values into SQLite-friendly primitives."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, datetime):
        return value.isoformat(sep=' ', timespec='seconds')
    if hasattr(value, 'item'):
        try:
            return value.item()
        except Exception:
            pass
    return value


def _bind_params(params: Optional[Iterable[Any]]) -> list[Any] | None:
    if params is None:
        return None
    return [_bind_value(v) for v in params]


class SQLiteJobDatabase:
    """Small runtime database for job state.

    Job state is runtime/operational data, not observe business data.  Keeping it
    in SQLite avoids DuckDB file-lock contention on Windows when the job worker
    updates progress while the CLI/GUI polls /api/jobs/{job_id}.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.initialize()

    @contextmanager
    def connect(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute('PRAGMA busy_timeout=5000')
                conn.execute('PRAGMA journal_mode=WAL')
                conn.execute('PRAGMA synchronous=NORMAL')
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(JOB_SCHEMA_SQL)
            columns = {row[1] for row in conn.execute('PRAGMA table_info(system_job)')}
            for name, definition in [('idempotency_key', 'TEXT'), ('payload_hash', 'TEXT'), ('cancel_requested', 'INTEGER DEFAULT 0')]:
                if name not in columns:
                    conn.execute(f'ALTER TABLE system_job ADD COLUMN {name} {definition}')
            conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_job_idempotency ON system_job(job_type, idempotency_key) WHERE idempotency_key IS NOT NULL')

    def execute(self, sql: str, params: Optional[Iterable[Any]] = None) -> None:
        with self.connect() as conn:
            bound = _bind_params(params)
            if bound is None:
                conn.execute(sql)
            else:
                conn.execute(sql, bound)

    def execute_many(self, sql: str, params_list: Iterable[Iterable[Any]]) -> None:
        rows = [_bind_params(params) or [] for params in params_list]
        with self.connect() as conn:
            conn.executemany(sql, rows)

    def fetch_df(self, sql: str, params: Optional[Iterable[Any]] = None) -> pd.DataFrame:
        with self.connect() as conn:
            bound = _bind_params(params)
            if bound is None:
                return pd.read_sql_query(sql, conn)
            return pd.read_sql_query(sql, conn, params=bound)

    def fetch_one(self, sql: str, params: Optional[Iterable[Any]] = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            bound = _bind_params(params)
            cur = conn.execute(sql, bound or [])
            row = cur.fetchone()
            if row is None:
                return None
            return dict(row)

    def close(self) -> None:
        # Per-operation connections are closed immediately.  Method kept for
        # symmetric lifecycle management and future pooling support.
        return None


@dataclass
class JobTask:
    job_id: str
    job_type: str
    payload: dict[str, Any]
    runner: Callable[["JobManager", str, dict[str, Any]], Any]


TERMINAL_JOB_STATUSES = frozenset({'success', 'partial', 'failed', 'cancelled', 'interrupted'})


def normalize_job_status(status: str) -> str:
    value = str(status or 'success').lower()
    value = {'partial_failed': 'partial', 'completed': 'success', 'error': 'failed'}.get(value, value)
    if value not in TERMINAL_JOB_STATUSES | {'queued', 'running'}:
        raise ValueError(f'unsupported job status: {value}')
    return value


class JobCancelled(Exception):
    """Raised only when a running worker acknowledges cooperative cancellation."""


class ActiveJobConflict(Exception):
    """A different request for the same exclusive job type is already active."""


class JobManager:
    """Single-process executor with durable state and explicit restart semantics.

    Runners remain Python callables in memory. On restart unfinished jobs are
    marked interrupted; callers explicitly submit a new job after checking its
    partition manifests. This avoids silently replaying non-idempotent writes.
    """
    def __init__(self, db: SQLiteJobDatabase) -> None:
        self.db = db
        self.q: queue.Queue[Optional[JobTask]] = queue.Queue()
        self._quotes_queue: queue.Queue[Optional[JobTask]] = queue.Queue()
        self._catalog_queue: queue.Queue[Optional[JobTask]] = queue.Queue()
        self._stop = threading.Event()
        self._submit_lock = threading.RLock()
        self._job_secrets: dict[str, set[str]] = {}
        self.db.execute(
            "UPDATE system_job SET status='interrupted', finished_at=?, message=? WHERE status IN ('queued','running')",
            [_ts(), 'Server restarted before completion; review manifests and submit again.'],
        )
        self.db.execute("UPDATE system_job SET status='partial' WHERE status='partial_failed'")
        self._worker = threading.Thread(target=self._loop, args=(self.q,), name='tradeview-job-worker', daemon=True)
        self._quotes_worker = threading.Thread(target=self._loop, args=(self._quotes_queue,), name='tradeview-stock-daily', daemon=True)
        self._catalog_worker = threading.Thread(target=self._loop, args=(self._catalog_queue,), name='tradeview-comtrade-catalog', daemon=True)
        self._workers = (self._worker, self._quotes_worker, self._catalog_worker)
        for worker in self._workers:
            worker.start()

    def shutdown(self) -> None:
        with self._submit_lock:
            self._stop.set()
            self.db.execute("UPDATE system_job SET cancel_requested=1 WHERE status='running'")
            self.db.execute("UPDATE system_job SET status='interrupted', finished_at=?, message=? WHERE status='queued'", [_ts(), 'Server stopped before execution; submit again.'])
            self.q.put(None)
            self._quotes_queue.put(None)
            self._catalog_queue.put(None)
        for worker in self._workers:
            if worker.is_alive():
                worker.join(timeout=2.0)
        if any(worker.is_alive() for worker in self._workers):
            self.db.execute("UPDATE system_job SET status='interrupted', finished_at=?, message=? WHERE status='running'", [_ts(), 'Server shutdown interrupted the worker; review manifests.'])
        self.db.close()

    def submit(self, job_type: str, payload: dict[str, Any], runner: Callable[["JobManager", str, dict[str, Any]], Any],
               idempotency_key: str | None = None, *, reuse_active: bool = False) -> str:
        if idempotency_key is not None and (not idempotency_key.strip() or len(idempotency_key) > 200):
            raise ValueError('idempotency_key must have 1 to 200 characters')
        payload_hash = hashlib.sha256(json.dumps(to_jsonable(payload), sort_keys=True, default=str, allow_nan=False).encode()).hexdigest()
        with self._submit_lock:
            if self._stop.is_set():
                raise RuntimeError('Job executor is stopping')
            with self.db.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                if idempotency_key:
                    row = conn.execute('SELECT job_id, payload_hash FROM system_job WHERE job_type=? AND idempotency_key=?', [job_type, idempotency_key]).fetchone()
                    if row:
                        if row['payload_hash'] != payload_hash:
                            raise ValueError('idempotency_key already used with different parameters')
                        return str(row['job_id'])
                if reuse_active:
                    # Hold the write transaction across lookup and insert. Two tabs
                    # can attach to the same live run without suppressing later retries.
                    row = conn.execute(
                        "SELECT job_id, payload_hash FROM system_job WHERE job_type=? "
                        "AND status IN ('queued','running') ORDER BY rowid DESC LIMIT 1",
                        [job_type],
                    ).fetchone()
                    if row:
                        if row['payload_hash'] != payload_hash:
                            raise ActiveJobConflict(str(row['job_id']))
                        return str(row['job_id'])
                job_id = f"{job_type}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:10]}"
                secrets = secret_values(payload)
                conn.execute(
                    "INSERT INTO system_job(job_id, job_type, status, created_at, progress_current, progress_total, success_count, failed_count, skipped_count, message, payload_json, idempotency_key, payload_hash) VALUES (?, ?, ?, ?, 0, 0, 0, 0, 0, ?, ?, ?, ?)",
                    [job_id, job_type, 'queued', _bind_value(_ts()), 'queued', _json_dumps(redact_sensitive(payload, secrets)), idempotency_key, payload_hash],
                )
            self._job_secrets[job_id] = secrets
            # Daily market updates should remain available during multi-stock
            # announcements. All daily runs share one worker and collector lock.
            # A large Comtrade catalogue download and a slow announcement sync
            # must not prevent one another from discovering fresh data.
            destination = {'stock_daily_sync': self._quotes_queue,
                           'comtrade_availability_sync': self._catalog_queue}.get(job_type, self.q)
            destination.put(JobTask(job_id, job_type, dict(payload), runner))
            return job_id

    def _loop(self, tasks: queue.Queue) -> None:
        while not self._stop.is_set():
            task = tasks.get()
            if task is None:
                tasks.task_done()
                break
            try:
                row = self.get_job(task.job_id)
                if not row or row['status'] in TERMINAL_JOB_STATUSES:
                    continue
                if self._stop.is_set():
                    continue
                self.start_job(task.job_id, message='running')
                self.check_cancelled(task.job_id)
                result = task.runner(self, task.job_id, task.payload) or {}
                status = normalize_job_status(result.get('status', 'success')) if isinstance(result, dict) else 'success'
                if status in {'queued', 'running'}:
                    raise ValueError('Runner must return a terminal status')
                # A late cancel request is not proof the work was cancelled.
                self.finish_job(task.job_id, result=result if isinstance(result, dict) else {'result': str(result)}, status=status)
            except JobCancelled:
                self.finish_job(task.job_id, result={'cancelled': True}, status='cancelled')
            except Exception as exc:
                message = redact_text(str(exc), self._job_secrets.get(task.job_id, ()))
                self.fail_job(task.job_id, message=message, error={'type': type(exc).__name__, 'message': message})
            finally:
                self._job_secrets.pop(task.job_id, None)
                tasks.task_done()

    def start_job(self, job_id: str, total: int = 0, message: str | None = None) -> None:
        self.db.execute(
            "UPDATE system_job SET status='running', started_at=COALESCE(started_at, ?), progress_total=?, message=? WHERE job_id=? AND status IN ('queued','running')",
            [_ts(), max(0, int(total or 0)), self._clean(job_id, message or 'running'), job_id],
        )

    def _clean(self, job_id: str, value: Any) -> Any:
        return redact_sensitive(value, self._job_secrets.get(job_id, ()))

    def set_progress(self, job_id: str, current: int, total: Optional[int] = None, current_item: str | None = None,
                     success_count: Optional[int] = None, failed_count: Optional[int] = None,
                     skipped_count: Optional[int] = None, message: str | None = None) -> None:
        self.check_cancelled(job_id)
        row = self.get_job(job_id) or {}
        self.db.execute(
            "UPDATE system_job SET progress_current=?, progress_total=?, current_item=?, success_count=?, failed_count=?, skipped_count=?, message=? WHERE job_id=? AND status IN ('queued','running')",
            [max(0, int(current)), max(0, int(total if total is not None else row.get('progress_total') or 0)),
             self._clean(job_id, current_item), int(success_count if success_count is not None else row.get('success_count') or 0),
             int(failed_count if failed_count is not None else row.get('failed_count') or 0),
             int(skipped_count if skipped_count is not None else row.get('skipped_count') or 0),
             self._clean(job_id, message or row.get('message') or 'running'), job_id],
        )

    def record_item(self, job_id: str, seq_no: int, item_key: str, status: str, rows: int = 0,
                    message: str | None = None, detail: dict | None = None) -> None:
        now = _ts()
        status = {'partial_failed': 'partial'}.get(status, status)
        self.db.execute(
            "INSERT OR REPLACE INTO system_job_item(job_id, seq_no, item_key, status, started_at, finished_at, rows, message, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [job_id, int(seq_no), self._clean(job_id, item_key), status, now, now, int(rows or 0), self._clean(job_id, message), _json_dumps(self._clean(job_id, detail))],
        )

    def finish_job(self, job_id: str, result: dict | None = None, status: str = 'success') -> None:
        status = normalize_job_status(status)
        if status not in TERMINAL_JOB_STATUSES:
            raise ValueError('finish_job requires a terminal status')
        self.db.execute(
            "UPDATE system_job SET status=?, finished_at=?, result_json=?, message=? WHERE job_id=? AND status IN ('queued','running')",
            [status, _ts(), _json_dumps(self._clean(job_id, result)), status, job_id],
        )

    def fail_job(self, job_id: str, message: str, error: dict | None = None) -> None:
        self.db.execute(
            "UPDATE system_job SET status='failed', finished_at=?, message=?, error_json=? WHERE job_id=? AND status IN ('queued','running')",
            [_ts(), self._clean(job_id, message), _json_dumps(self._clean(job_id, error)), job_id],
        )

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        with self._submit_lock, self.db.connect() as conn:
            row = conn.execute('SELECT status FROM system_job WHERE job_id=?', [job_id]).fetchone()
            if row is None:
                return None
            if row['status'] == 'queued':
                conn.execute("UPDATE system_job SET status='cancelled', cancel_requested=1, finished_at=?, message='Cancelled before execution' WHERE job_id=? AND status='queued'", [_bind_value(_ts()), job_id])
            elif row['status'] == 'running':
                conn.execute("UPDATE system_job SET cancel_requested=1, message='Cancellation requested; waiting for worker acknowledgement' WHERE job_id=? AND status='running'", [job_id])
        return self.get_job(job_id)

    def cancellation_requested(self, job_id: str) -> bool:
        row = self.db.fetch_one('SELECT cancel_requested, status FROM system_job WHERE job_id=?', [job_id])
        return bool(row and (row.get('cancel_requested') or row.get('status') == 'cancelled'))

    def check_cancelled(self, job_id: str) -> None:
        if self.cancellation_requested(job_id):
            raise JobCancelled('Cancellation acknowledged by worker')

    @staticmethod
    def _enrich(row: dict[str, Any], *, include_raw: bool = True) -> dict[str, Any]:
        row = dict(row)
        parsed = {}
        for field in ('payload', 'result', 'error'):
            raw = row.get(field + '_json')
            try:
                parsed[field] = json.loads(raw) if isinstance(raw, str) else raw
            except (TypeError, ValueError):
                parsed[field] = None
        # Old DB rows may predate redaction. Derive secret values before masking
        # payload keys, so their copies in legacy messages/results are scrubbed.
        secrets = secret_values(parsed)
        for field, value in parsed.items():
            row[field] = redact_sensitive(value, secrets)
            if include_raw:
                row[field + '_json'] = _json_dumps(row[field])
            else:
                row.pop(field + '_json', None)
        row['message'] = redact_text(row.get('message') or '', secrets)
        row['terminal'] = row.get('status') in TERMINAL_JOB_STATUSES
        row['cancel_requested'] = bool(row.get('cancel_requested'))
        return row

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        row = self.db.fetch_one('SELECT * FROM system_job WHERE job_id=?', [job_id])
        return self._enrich(row) if row else None

    def last_job_cycle(self, job_type: str, scoped_field: str) -> list[dict[str, Any]]:
        """Latest full run and its subsequent repairs, in exact submission order."""
        rows = []
        with self.db.connect() as conn:
            for row in conn.execute("SELECT * FROM system_job WHERE job_type=? ORDER BY rowid DESC", [job_type]):
                rows.append(dict(row))
                if not json.loads(row["payload_json"] or "{}").get(scoped_field):
                    break
        return [self._enrich(row, include_raw=False) for row in reversed(rows)]

    def list_jobs(self, job_type: str | None = None, status: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        where, params = [], []
        if job_type:
            where.append('job_type=?'); params.append(job_type)
        if status:
            where.append('status=?'); params.append(normalize_job_status(status))
        sql = 'SELECT * FROM system_job' + (' WHERE ' + ' AND '.join(where) if where else '')
        sql += ' ORDER BY created_at DESC, job_id DESC LIMIT ? OFFSET ?'
        params.extend([max(1, min(1000, int(limit))), max(0, int(offset))])
        df = self.db.fetch_df(sql, params)
        return [self._enrich(row) for row in df.to_dict(orient='records')] if df is not None and not df.empty else []

    def get_job_items(self, job_id: str, limit: int = 1000, offset: int = 0) -> list[dict[str, Any]]:
        df = self.db.fetch_df('SELECT * FROM system_job_item WHERE job_id=? ORDER BY seq_no ASC LIMIT ? OFFSET ?', [job_id, max(1, min(10000, int(limit))), max(0, int(offset))])
        items = df.to_dict(orient='records') if df is not None and not df.empty else []
        job = self.db.fetch_one('SELECT payload_json FROM system_job WHERE job_id=?', [job_id]) or {}
        try:
            secrets = secret_values(json.loads(job.get('payload_json') or '{}'))
        except (TypeError, ValueError):
            secrets = secret_values()
        for item in items:
            try:
                detail = json.loads(item.get('detail_json') or 'null')
            except (TypeError, ValueError):
                detail = None
            item['detail'] = redact_sensitive(detail, secrets)
            item['detail_json'] = _json_dumps(item['detail'])
        return [redact_sensitive(item, secrets) for item in items]

    def health(self) -> dict[str, Any]:
        try:
            self.db.fetch_one('SELECT 1 AS healthy')
            database_ok = True
        except Exception:
            database_ok = False
        row = self.db.fetch_one("SELECT count(*) AS n FROM system_job WHERE status='interrupted'") if database_ok else None
        return {'worker_alive': any(worker.is_alive() for worker in self._workers),
                'daily_worker_alive': self._quotes_worker.is_alive(), 'database_ok': database_ok,
                'queue_size': self.q.qsize() + self._quotes_queue.qsize() + self._catalog_queue.qsize(),
                'interrupted_jobs': int((row or {}).get('n') or 0), 'accepting_jobs': not self._stop.is_set()}
