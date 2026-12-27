"""Keep the remote cursor and the mirrored trade needs in one local transaction."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    stream_id TEXT,
    cursor INTEGER NOT NULL DEFAULT 0,
    last_success TEXT,
    last_error TEXT,
    next_attempt REAL NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    has_more INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO sync_state(id) VALUES (1);
CREATE TABLE IF NOT EXISTS needs (
    need_id TEXT PRIMARY KEY,
    active INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    query_json TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT NOT NULL,
    checked_at TEXT,
    next_check REAL NOT NULL DEFAULT 0,
    dataset_code TEXT,
    task_id INTEGER,
    observation_json TEXT
);
CREATE INDEX IF NOT EXISTS needs_due ON needs(active, next_check, need_id);
CREATE INDEX IF NOT EXISTS needs_list ON needs(active, state, seq DESC, need_id);
"""

_EMPTY = dict(stream_id=None, cursor=0, last_success=None, last_error=None, next_attempt=0,
              failures=0, has_more=False)


def _iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def _record(row):
    return {
        "contract_version": 1, "need_id": row["need_id"], "active": bool(row["active"]),
        "query": json.loads(row["query_json"]), "state": row["state"], "reason": row["reason"],
        "checked_at": row["checked_at"], "dataset_code": row["dataset_code"], "task_id": row["task_id"],
        "observation": json.loads(row["observation_json"]) if row["observation_json"] else None,
    }


class Mirror:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "trade_needs" / "mirror.sqlite3"

    @contextmanager
    def _connection(self, *, write=False):
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            target = self.path
        elif not self.path.is_file():
            yield None
            return
        else:
            target = self.path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(target, timeout=8, uri=not write)
        db.row_factory = sqlite3.Row
        try:
            if write:
                db.executescript(_SCHEMA)
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _sync(db):
        if db is None:
            return dict(_EMPTY)
        row = db.execute("SELECT * FROM sync_state WHERE id = 1").fetchone()
        return {key: row[key] for key in _EMPTY}

    def status(self):
        with self._connection() as db:
            result = self._sync(db)
            counts = {} if db is None else dict(db.execute(
                "SELECT state, COUNT(*) FROM needs GROUP BY state"
            ).fetchall())
        return {**result, "has_more": bool(result["has_more"]), "counts": counts}

    def failed(self, expected, reason, now):
        with self._connection(write=True) as db:
            current = self._sync(db)
            if any(current[key] != expected[key] for key in ("stream_id", "cursor", "last_success")):
                return
            failures = min(current["failures"] + 1, 12)
            wait = min(3600, 30 * 2 ** (failures - 1))
            db.execute("""UPDATE sync_state SET failures = ?, last_error = ?, next_attempt = ? WHERE id = 1""",
                       (failures, reason, now + wait))

    def apply(self, expected, after, page, now):
        stream = page["stream_id"]
        with self._connection(write=True) as db:
            current = self._sync(db)
            if any(current[key] != expected[key] for key in ("stream_id", "cursor")):
                return False
            if stream != current["stream_id"]:
                if after != 0:
                    return False
                db.execute("""UPDATE needs SET active = 0, state = 'withdrawn',
                           reason = '已停用原需求来源，等待对端重新登记。' WHERE active = 1""")
            elif after != current["cursor"]:
                return False
            for item in page["items"]:
                active = item["active"]
                db.execute("""INSERT INTO needs(need_id, active, seq, query_json, state, reason)
                           VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(need_id) DO UPDATE SET
                           active = excluded.active, seq = excluded.seq,
                           state = excluded.state, reason = excluded.reason,
                           checked_at = NULL, next_check = 0, dataset_code = NULL, task_id = NULL,
                           observation_json = CASE WHEN excluded.active=1 THEN NULL ELSE needs.observation_json END""",
                           (item["need_id"], active, item["seq"], json.dumps(item["query"], sort_keys=True),
                            "pending_check" if active else "withdrawn",
                            "等待核对本地覆盖。" if active else "研究端已撤销此需求。"))
            db.execute("""UPDATE sync_state SET stream_id = ?, cursor = ?, last_success = ?, last_error = NULL,
                       failures = 0, next_attempt = 0, has_more = ? WHERE id = 1""",
                       (stream, page["next_cursor"], _iso(now), page["has_more"]))
        return True

    def get(self, need_id):
        with self._connection() as db:
            row = db.execute("SELECT * FROM needs WHERE need_id = ?", (need_id,)).fetchone() if db else None
            return _record(row) if row else None

    def list(self, limit=50, offset=0, active=None, state=None):
        conditions = []
        values = []
        if active is not None:
            conditions.append("active = ?")
            values.append(bool(active))
        if state is not None:
            conditions.append("state = ?")
            values.append(state)
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        with self._connection() as db:
            if db is None:
                return []
            rows = db.execute(f"SELECT * FROM needs {where} ORDER BY seq DESC, need_id LIMIT ? OFFSET ?",
                              (*values, limit, offset)).fetchall()
        return [_record(row) for row in rows]

    def due(self, now, limit, force):
        with self._connection() as db:
            if db is None:
                return []
            stream = self._sync(db)["stream_id"]
            rows = db.execute("""SELECT * FROM needs WHERE active = 1 AND (? OR next_check <= ?)
                              ORDER BY next_check, seq LIMIT ?""", (force, now, limit)).fetchall()
        return [{**_record(row), "stream_seq": row["seq"], "stream_id": stream} for row in rows]

    def update(self, item, status, now, *, wait):
        with self._connection(write=True) as db:
            previous = db.execute("SELECT * FROM needs WHERE need_id = ?", (item["need_id"],)).fetchone()
            if (not previous or not previous["active"] or previous["seq"] != item["stream_seq"]
                    or self._sync(db)["stream_id"] != item["stream_id"]):
                return
            observation = status.get("observation")
            if observation is not None:
                observation = {"contract_version": 1, **observation, "checked_at": _iso(now)}
            if status["state"] == "error":
                old_observation = json.loads(previous["observation_json"]) if previous["observation_json"] else None
                if old_observation and old_observation.get("value") is not None:
                    observation = old_observation
            db.execute("""UPDATE needs SET state = ?, reason = ?, checked_at = ?, next_check = ?,
                       dataset_code = ?, task_id = ?, observation_json = ? WHERE need_id = ?""",
                       (status["state"], status["reason"], _iso(now), now + wait,
                        status.get("dataset_code"), status.get("task_id"),
                        json.dumps(observation, ensure_ascii=False) if observation is not None else None, item["need_id"]))
