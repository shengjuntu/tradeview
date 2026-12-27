"""Append-only revisions and original-file custody for controlled customs imports."""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from .parser import MAX_FILE_BYTES, Scope, parse


_SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY,
    scope_key TEXT NOT NULL,
    scope_version INTEGER NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    imported_at TEXT NOT NULL,
    metadata TEXT NOT NULL,
    UNIQUE(scope_key, scope_version)
);
CREATE INDEX IF NOT EXISTS revisions_scope ON revisions(scope_key, id DESC);
CREATE TABLE IF NOT EXISTS observed_cells (
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    scope_key TEXT NOT NULL,
    cmd_code TEXT NOT NULL,
    payload TEXT,
    PRIMARY KEY(revision_id, cmd_code)
);
CREATE INDEX IF NOT EXISTS cells_lookup ON observed_cells(scope_key, cmd_code, revision_id DESC);
"""


class RevisionConflict(ValueError):
    """The import scope changed after preview."""


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=format_decimal)


def format_decimal(value):
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("导入资料中的数值无效。")
    return format(value, "f")


def scope_key(scope):
    # Currency and classification are independent source dimensions.
    keys = ("period", "flow_code", "classification_code", "partner_code", "currency", "hs_level")
    return _json({key: getattr(scope, key) for key in keys})


def _source_url(value):
    if not value:
        return None
    parsed = urlsplit(value)
    if (len(value) > 2048 or any(ord(char) <= 32 for char in value) or "\\" in value
            or parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password):
        raise ValueError("请填写公开来源页面的 HTTP 或 HTTPS 地址。")
    return value


def _published_at(value):
    if not value:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value).isoformat()
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("发布时间须为日期或带时区的时间。")
    return parsed.astimezone(timezone.utc).isoformat()


def _public(row):
    return {**json.loads(row["metadata"]), "revision_id": row["id"],
            "scope_version": row["scope_version"], "fingerprint": row["fingerprint"],
            "sha256": row["sha256"], "filename": row["filename"], "size_bytes": row["size_bytes"],
            "imported_at": row["imported_at"]}


def _file_signature(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=256)
def _verified_digest(path, signature, expected):
    with path.open("rb") as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
        return digest.hexdigest() == expected and _file_signature(os.fstat(stream.fileno())) == signature


@lru_cache(maxsize=128)
def _legacy_scope_error(path, digest, filename, encoded_scope, mapping, sheet, header_row):
    # Old ledgers stored the exact scope and resolved column mapping, but could
    # silently ignore extra dimensions. Check the original rather than its derived rows.
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if sha256(data).hexdigest() != digest:
        # A concurrently replaced file can be retried. Never cache an I/O failure.
        raise OSError("原表内容发生变化")
    try:
        parse(data, filename, Scope(**json.loads(encoded_scope)), dict(mapping),
              sheet=sheet, header_row=header_row)
    except ValueError as exc:
        return f"旧版海关原表统计范围待核：{exc}"
    return None


class CustomsLedger:
    def __init__(self, root):
        self.root = Path(root)
        self.db_path = self.root / "ledger.sqlite3"

    @contextmanager
    def _connect(self, *, write=False):
        if write:
            self.root.mkdir(parents=True, exist_ok=True)
        with_connection = self.db_path if write else self.db_path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(with_connection, timeout=10, uri=not write)
        connection.row_factory = sqlite3.Row
        try:
            if write:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.executescript(_SCHEMA)
                connection.execute("BEGIN IMMEDIATE")
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _current(connection, key):
        return connection.execute("SELECT * FROM revisions WHERE scope_key = ? ORDER BY id DESC LIMIT 1",
                                  (key,)).fetchone()

    def current(self, scope):
        if not self.db_path.is_file():
            return None
        with self._connect() as connection:
            row = self._current(connection, scope_key(scope))
            return _public(row) if row else None

    def _path(self, digest):
        return self.root / "originals" / digest[:2] / digest

    def _save(self, data, digest):
        path = self._path(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size == len(data):
            with path.open("rb") as blob:
                if sha256(blob.read()).hexdigest() == digest:
                    return
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def commit(self, data, filename, parsed, *, expected_revision, source_url=None, published_at=None):
        scope = parsed.scope
        metadata = {"scope": asdict(scope), "mapping": parsed.mapping, "sheet": parsed.sheet,
                    "header_row": parsed.header_row, "warnings": parsed.warnings,
                    "row_count": len(parsed.rows), "covered_count": len(scope.covered_codes),
                    "source_url": _source_url(source_url), "published_at": _published_at(published_at)}
        records = {row.cmd_code: _json(asdict(row)) for row in parsed.rows}
        cells = {**dict.fromkeys(scope.covered_codes), **records}
        digest = sha256(data).hexdigest()
        fingerprint = sha256(_json([digest, metadata, cells]).encode()).hexdigest()
        # Keep the stable content fingerprint for safe historical duplicates.
        metadata["scope_check_version"] = 2
        name = Path(filename.replace("\\", "/")).name
        if not name or len(name) > 250 or any(ord(char) < 32 for char in name):
            raise ValueError("原表文件名无效。")
        key = scope_key(scope)
        with self._connect(write=True) as connection:
            duplicate = connection.execute("SELECT * FROM revisions WHERE fingerprint = ?",
                                           (fingerprint,)).fetchone()
            if duplicate:
                self._save(data, digest)
                return {**_public(duplicate), "duplicate": True}
            current = self._current(connection, key)
            if (current["id"] if current else None) != expected_revision:
                raise RevisionConflict("该统计范围在预览后已更新，请重新预览后确认。")
            self._save(data, digest)
            version = current["scope_version"] + 1 if current else 1
            stamp = datetime.now(timezone.utc).isoformat()
            cursor = connection.execute(
                """INSERT INTO revisions(scope_key, scope_version, fingerprint, sha256,
                                          filename, size_bytes, imported_at, metadata)
                   VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
                (key, version, fingerprint, digest, name, len(data), stamp, _json(metadata)),
            )
            revision = cursor.lastrowid
            connection.executemany("INSERT INTO observed_cells VALUES(?, ?, ?, ?)",
                                   ((revision, key, code, payload) for code, payload in sorted(cells.items())))
            row = connection.execute("SELECT * FROM revisions WHERE id = ?", (revision,)).fetchone()
            return {**_public(row), "duplicate": False}

    def list(self, limit=50, before=None):
        if not self.db_path.is_file():
            return []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM revisions WHERE id <= ? ORDER BY id DESC LIMIT ?",
                (before - 1 if before is not None else (1 << 63) - 1, limit),
            ).fetchall()
            return [_public(row) for row in rows]

    def detail(self, revision_id):
        if not self.db_path.is_file():
            return None
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM revisions WHERE id = ?", (revision_id,)).fetchone()
            if row is None:
                return None
            rows = connection.execute(
                """SELECT cmd_code, payload FROM observed_cells WHERE revision_id = ?
                   ORDER BY cmd_code LIMIT 30""", (revision_id,),
            ).fetchall()
        return {**_public(row), "rows": [json.loads(item["payload"]) if item["payload"] else
                                          {"cmd_code": item["cmd_code"], "source_row": None, "absent": True}
                                          for item in rows]}

    def file(self, revision_id):
        if not self.db_path.is_file():
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT sha256, filename, size_bytes FROM revisions WHERE id = ?", (revision_id,),
            ).fetchone()
        if row is None:
            return None
        path = self._path(row["sha256"])
        if not self.has_file(row):
            return None
        return path, row["filename"]

    def has_file(self, revision):
        path = self._path(revision["sha256"])
        try:
            stat = path.stat()
            if stat.st_size != revision["size_bytes"] or not 0 < stat.st_size <= MAX_FILE_BYTES:
                return False
            return _verified_digest(path, _file_signature(stat), revision["sha256"])
        except OSError:
            return False

    def scope_error(self, revision):
        if revision.get("scope_check_version") == 2:
            return None
        try:
            return _legacy_scope_error(self._path(revision["sha256"]), revision["sha256"],
                                       revision["filename"], _json(revision["scope"]),
                                       tuple(sorted(revision["mapping"].items())),
                                       revision["sheet"], revision["header_row"])
        except (KeyError, TypeError, ValueError, OSError):
            return "旧版海关原表无法按原文件和登记条件核对统计范围。"

    def observation(self, scope, cmd_code):
        """Latest revision with an explicit claim about this cell, plus scope presence."""
        if not self.db_path.is_file():
            return None, None, False
        key = scope_key(scope)
        with self._connect() as connection:
            row = connection.execute(
                """SELECT revisions.*, cells.payload FROM observed_cells AS cells
                   JOIN revisions ON revisions.id = cells.revision_id
                   WHERE cells.scope_key = ? AND cells.cmd_code = ?
                   ORDER BY cells.revision_id DESC LIMIT 1""",
                (key, cmd_code),
            ).fetchone()
            if row is None:
                return None, None, self._current(connection, key) is not None
        return _public(row), json.loads(row["payload"]) if row["payload"] else None, True
