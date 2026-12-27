"""In-process collection progress. Only committed outcomes reach the activity log."""

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import monotonic

from trade_view.comtrade.db.models import utcnow


_active = ContextVar("comtrade_activity", default=None)


def report(stage, **fields):
    activity = _active.get()
    if activity is not None:
        activity.advance(stage, **fields)


class CollectionActivity:
    def __init__(self):
        self._lock = Lock()
        self._current = None
        self._events = deque(maxlen=50)
        self._last_loop = None

    def reset(self):
        with self._lock:
            self._current = self._last_loop = None
            self._events.clear()

    def loop(self):
        with self._lock:
            self._last_loop = utcnow().isoformat()

    @contextmanager
    def tracking(self, task):
        with self._lock:
            clock = monotonic()
            now = utcnow().isoformat()
            self._started = self._stage_started = self._progress = clock
            self._current = {
                "task_id": task.id, "parent_id": task.parent_id, "lease_token": task.lease_token,
                "reporter_code": task.reporter_code, "reporter_desc": task.reporter_desc,
                "period": task.period, "flow_code": task.flow_code, "cmd_code": task.cmd_code,
                "breakdown_mode": task.breakdown_mode, "attempt": task.attempts,
                "expected_records": task.expected_records, "started_at": now,
                "last_progress_at": now, "received_bytes": None, "rows": None,
            }
        token = _active.set(self)
        try:
            self.advance("claimed")
            yield
        finally:
            _active.reset(token)
            with self._lock:
                self._current = None

    def advance(self, stage, **fields):
        with self._lock:
            current = self._current
            if current is None:
                return
            now, clock = utcnow().isoformat(), monotonic()
            changed = current.get("stage") != stage
            current.update(fields)
            if changed:
                self._stage_started = clock
                current.update(stage=stage, stage_started_at=now)
                self._events.appendleft({
                    "at": now,
                    **{key: current.get(key) for key in ("task_id", "reporter_desc", "reporter_code", "period",
                                                        "stage", "attempt", "rows", "message", "retry_at")},
                })
            self._progress = clock
            current["last_progress_at"] = now

    def snapshot(self):
        with self._lock:
            current = dict(self._current) if self._current else None
            if current:
                clock = monotonic()
                current.update(elapsed_seconds=int(clock - self._started),
                               stage_elapsed_seconds=int(clock - self._stage_started),
                               idle_seconds=int(clock - self._progress))
            return {"current": current, "last_loop_at": self._last_loop,
                    "events": [dict(item) for item in self._events]}
