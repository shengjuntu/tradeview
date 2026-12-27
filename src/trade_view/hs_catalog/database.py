from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from time import monotonic, sleep
import os
import sqlite3

# Keeping data outside the installed package lets it survive package upgrades.
DATA_DIR = Path(os.environ.get("HS_CATALOG_HOME") or (Path.cwd() / "data"))
DB_PATH = DATA_DIR / "hs_catalog.db"
BUSY_TIMEOUT = 30
_configured_directory = ContextVar("hs_catalog_data_dir", default=None)


@contextmanager
def use_data_dir(directory):
    """Scope the catalog files to the current embedded app request or startup."""
    token = _configured_directory.set(directory)
    try:
        yield
    finally:
        _configured_directory.reset(token)


def data_dir():
    return _configured_directory.get() or DATA_DIR


def connect():
    directory = _configured_directory.get()
    path = directory / "hs_catalog.db" if directory is not None else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=BUSY_TIMEOUT)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def connection():
    """Commit or roll back a transaction and close its connection."""
    with closing(connect()) as db, db:
        yield db


def _enable_wal(db):
    deadline = monotonic() + BUSY_TIMEOUT
    while True:
        try:
            db.execute("PRAGMA journal_mode=WAL").fetchone()
            return
        except sqlite3.OperationalError as exc:
            # Concurrent journal-mode transitions can return BUSY immediately.
            if "locked" not in str(exc) or monotonic() >= deadline:
                raise
            sleep(0.05)


def init_db():
    with connection() as db:
        _enable_wal(db)
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS hs_codes (
            version TEXT NOT NULL, code TEXT NOT NULL, level INTEGER NOT NULL,
            description TEXT NOT NULL, parent_code TEXT, is_leaf INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(version, code)
        );
        CREATE TABLE IF NOT EXISTS hs_versions (
            version TEXT PRIMARY KEY, name TEXT, source_url TEXT, fetched_at TEXT, checksum TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_hs_children ON hs_codes(version, parent_code, code);
        DROP INDEX IF EXISTS idx_hs_desc;
        DROP INDEX IF EXISTS idx_hs_parent;
        COMMIT;
        """)


def _stage_rows(version, rows):
    for row_version, code, level, description, parent_code, _ in rows:
        if row_version != version:
            raise ValueError(f"Code {code!r} belongs to {row_version!r}, expected {version!r}")
        yield code, level, description, parent_code


def upsert_codes(version, rows, *, metadata=None):
    """Replace a snapshot and optionally save (name, source URL, fetched time, checksum)."""
    with connection() as db:
        db.execute("""
            CREATE TEMP TABLE incoming (
                code TEXT NOT NULL PRIMARY KEY,
                level INTEGER NOT NULL,
                description TEXT NOT NULL,
                parent_code TEXT
            )
        """)
        db.executemany("""
            INSERT OR REPLACE INTO incoming(code, level, description, parent_code)
            VALUES (?, ?, ?, ?)
        """, _stage_rows(version, rows))
        if db.execute("SELECT 1 FROM incoming LIMIT 1").fetchone() is None:
            raise ValueError(f"Cannot replace {version!r} with an empty snapshot")

        db.execute("CREATE INDEX incoming_parent ON incoming(parent_code)")
        removed = db.execute("""
            DELETE FROM hs_codes WHERE version = ? AND NOT EXISTS (
                SELECT 1 FROM incoming WHERE incoming.code = hs_codes.code
            )
        """, (version,)).rowcount
        db.execute("""
            INSERT INTO hs_codes(version, code, level, description, parent_code, is_leaf)
            SELECT ?, source.code, source.level, source.description, source.parent_code,
                   NOT EXISTS (
                       SELECT 1 FROM incoming AS child WHERE child.parent_code = source.code
                   )
            FROM incoming AS source WHERE 1
            ON CONFLICT(version, code) DO UPDATE SET
                level = excluded.level,
                description = excluded.description,
                parent_code = excluded.parent_code,
                is_leaf = excluded.is_leaf
            WHERE hs_codes.level IS NOT excluded.level
               OR hs_codes.description IS NOT excluded.description
               OR hs_codes.parent_code IS NOT excluded.parent_code
               OR hs_codes.is_leaf IS NOT excluded.is_leaf
        """, (version,))
        if metadata is not None:
            db.execute("""
                INSERT INTO hs_versions(version, name, source_url, fetched_at, checksum)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(version) DO UPDATE SET
                    name = excluded.name,
                    source_url = excluded.source_url,
                    fetched_at = excluded.fetched_at,
                    checksum = excluded.checksum
            """, (version, *metadata))
        return removed


def stats():
    with connection() as db:
        db.execute("BEGIN")
        versions = db.execute(
            "SELECT version, name, source_url, fetched_at, checksum FROM hs_versions ORDER BY version"
        ).fetchall()
        counts = db.execute("SELECT version, count(*) n FROM hs_codes GROUP BY version").fetchall()
    return versions, {row["version"]: row["n"] for row in counts}
