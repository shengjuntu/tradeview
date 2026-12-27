"""Resolve an exact commodity code against locally available catalogue snapshots."""

from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import re
import sqlite3

from trade_view.comtrade.services.hs_reference import REFERENCE_BASE, VALID_VERSIONS

from .fetcher import MAX_REFERENCE_BYTES
from .parser import clean_description, parse
from .service import STANDARD_CHAPTERS, _validate_snapshot

_HS_CODE = re.compile(r"(?:[0-9]{2}|[0-9]{4}|[0-9]{6})\Z")
_CN_CODE = re.compile(r"(?:[0-9]{8}|[0-9]{10})\Z")
_CN_EDITION = re.compile(r"CNHS([0-9]{4})\Z")
_CHECKSUM = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class _Snapshot:
    sha256: str
    descriptions: dict[str, frozenset[str]]


@lru_cache(maxsize=8)
def _official_snapshot(path, file_stamp, edition, expected_sha256):
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_REFERENCE_BYTES + 1)
        if len(raw) != file_stamp[-1] or len(raw) > MAX_REFERENCE_BYTES:
            return None
        checksum = sha256(raw).hexdigest()
        if expected_sha256 is not None and checksum != expected_sha256:
            return None
        payload = json.loads(raw)
        rows = parse(payload, edition)
        _validate_snapshot(payload, edition, rows, official=True)
    except (OSError, ValueError, RecursionError):
        return None

    exact = {}
    for item in payload["results"]:
        if not isinstance(item, dict):
            continue
        code = item.get("id")
        if isinstance(code, str) and _HS_CODE.fullmatch(code):
            description = clean_description(item.get("text"), code)
            if description:
                exact.setdefault(code, set()).add(description)
    if {row[1] for row in rows} != exact.keys():
        return None
    return _Snapshot(checksum, {code: frozenset(values) for code, values in exact.items()})


def _read_snapshot(path, edition, expected_sha256=None):
    try:
        stat = path.stat()
    except OSError:
        return None
    file_stamp = (stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size)
    return _official_snapshot(path, file_stamp, edition, expected_sha256)


def _local_entry(catalog_dir, edition, code):
    """Read the existing catalogue row and its snapshot metadata without writes."""
    database = catalog_dir / "hs_catalog.db"
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""
                SELECT v.source_url, v.checksum, c.description
                FROM hs_versions AS v
                LEFT JOIN hs_codes AS c ON c.version = v.version AND c.code = ?
                WHERE v.version = ?
            """, (code, edition)).fetchone()
    except (OSError, sqlite3.Error):
        return None
    return row


def resolve(catalog_dir, cache_dir, *, edition: str, code: str):
    national = _CN_EDITION.fullmatch(edition)
    scheme = "CNHS" if national else "HS"
    if national:
        if not _CN_CODE.fullmatch(code) or not 1900 <= int(national[1]) <= 2199:
            raise ValueError("中国年度税则须提供有效年份及完整 8 位或 10 位编码。")
        edition_year = int(national[1])
    else:
        if edition not in VALID_VERSIONS or not _HS_CODE.fullmatch(code):
            raise ValueError("国际 HS 目录须提供 H0 至 H6 及 2 位、4 位或 6 位编码。")
        if code[:2] not in STANDARD_CHAPTERS:
            raise ValueError("预留章及统计占位编码不能用于国际 HS 商品核验。")
        edition_year = int(VALID_VERSIONS[edition].rsplit(" ", 1)[-1])

    response = {
        "contract_version": 1, "scheme": scheme, "edition": edition, "edition_year": edition_year,
        "code": code, "status": "unsupported_national" if national else "catalog_unavailable",
        "reference": None,
    }
    if national:
        return response

    url = f"{REFERENCE_BASE}/{edition}.json"
    snapshot = _read_snapshot(cache_dir / f"{edition}.json", edition)
    if snapshot is None:
        row = _local_entry(catalog_dir, edition, code)
        if row is not None:
            checksum = row["checksum"]
            if row["source_url"] == url and isinstance(checksum, str) and _CHECKSUM.fullmatch(checksum):
                snapshot = _read_snapshot(catalog_dir / "raw" / edition / f"{checksum}.json", edition, checksum)
            if snapshot is None:
                response["status"] = "unverified_catalog"
                if row["description"]:
                    response["reference"] = {"description": row["description"], "source_url": None, "sha256": None}
                return response

    if snapshot is not None:
        descriptions = snapshot.descriptions.get(code, ())
        if len(descriptions) > 1:
            response["status"] = "ambiguous"
        elif descriptions:
            response["status"] = "exact"
            response["reference"] = {
                "description": next(iter(descriptions)), "source_url": url, "sha256": snapshot.sha256,
            }
        else:
            response["status"] = "not_found"
    return response
