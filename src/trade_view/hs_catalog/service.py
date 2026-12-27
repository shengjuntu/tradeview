"""Build catalogs and answer scoped searches and tree queries."""

from .database import connection, init_db, upsert_codes
from .fetcher import fetch, normalize_version, read_local
from .parser import parse

STANDARD_CHAPTERS = {f"{code:02d}" for code in range(1, 98) if code != 77}


def _validate_snapshot(payload, version, rows, *, official):
    if isinstance(payload, dict):
        if payload.get("more") is True:
            raise ValueError("The source marks this file as incomplete (more=true)")
        declared = payload.get("classCode")
        if declared is not None and (not isinstance(declared, str) or declared.upper() != version):
            raise ValueError(f"Reference classCode {declared!r} does not match {version}")
    if not rows:
        raise ValueError("No HS code rows were recognized")
    if not official:
        return
    if (not isinstance(payload, dict) or payload.get("classCode") != version
            or payload.get("more") is not False or not isinstance(payload.get("results"), list)):
        raise ValueError("The official response is missing its catalog metadata")
    existing = {row[1] for row in rows}
    raw_codes = {item["id"] for item in payload["results"]
                 if isinstance(item, dict) and isinstance(item.get("id"), str)
                 and item["id"].isascii() and item["id"].isdigit()
                 and len(item["id"]) in (2, 4, 6)}
    missing = (raw_codes | STANDARD_CHAPTERS) - existing
    if missing:
        raise ValueError(f"Official reference has missing or invalid codes ({', '.join(sorted(missing)[:12])})")
    if any(code[:-2] not in existing for code in existing if len(code) > 2):
        raise ValueError("Official reference has missing parents")
    if not {2, 4, 6} <= {row[2] for row in rows}:
        raise ValueError("Official reference is missing one or more hierarchy levels")


def build(version="H6", *, file=None, source=None, official=False):
    version = normalize_version(version)
    init_db()
    snapshot = fetch(version) if file is None else read_local(file, version, source=source)
    path, payload, url, checksum, fetched_at = snapshot
    rows = parse(payload, version)
    official = official or file is None or (
        isinstance(payload, dict) and {"classCode", "minimumInputLength"} <= payload.keys()
    )
    try:
        _validate_snapshot(payload, version, rows, official=official)
    except ValueError as exc:
        raise ValueError(f"{exc}. Raw snapshot: {path}") from exc
    label = payload.get("className") if isinstance(payload, dict) else None
    name = label if isinstance(label, str) and label.strip() else f"HS reference {version}"
    removed = upsert_codes(version, rows, metadata=(name, url, fetched_at, checksum))
    return {"version": version, "count": len(rows), "removed": removed,
            "file": str(path), "checksum": checksum}


def _like_literal(value):
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def search_codes(q, version="H6", limit=100, offset=0):
    """Return one page and its full count from the same read snapshot."""
    query = q.strip()
    if not query:
        return [], 0
    pattern = _like_literal(query)
    numeric = query.isascii() and query.isdigit()
    params = {"version": version, "pattern": f"%{pattern}%", "query": query,
              "prefix": f"{pattern}%", "limit": limit, "offset": offset}
    match = """FROM hs_codes
               WHERE version=:version AND (code LIKE :pattern ESCAPE '!'
                                        OR description LIKE :pattern ESCAPE '!')"""
    order = "code"
    if numeric:
        order = ("CASE WHEN code = :query THEN 0 "
                 "WHEN code LIKE :prefix ESCAPE '!' THEN 1 ELSE 2 END, code")
    with connection() as db:
        db.execute("BEGIN")
        total = db.execute("SELECT COUNT(*) " + match, params).fetchone()[0]
        if offset >= total:
            return [], total
        rows = db.execute(f"SELECT * {match} ORDER BY {order} LIMIT :limit OFFSET :offset",
                          params).fetchall()
    return rows, total


def get_code(code, version="H6"):
    with connection() as db:
        return db.execute("SELECT * FROM hs_codes WHERE version=? AND code=?",
                          (version, code)).fetchone()


def children(code, version="H6"):
    with connection() as db:
        return db.execute(
            "SELECT * FROM hs_codes WHERE version=? AND parent_code=? ORDER BY code",
            (version, code),
        ).fetchall()


def roots(version="H6"):
    with connection() as db:
        return db.execute(
            "SELECT * FROM hs_codes WHERE version=? AND parent_code IS NULL ORDER BY code",
            (version,),
        ).fetchall()


def tree(code, version="H6", max_depth=3):
    """Fetch the requested subtree and child indicators in one SQL statement."""
    with connection() as db:
        rows = db.execute(
            """
            WITH RECURSIVE subtree(code, level, description, parent_code, is_leaf, depth) AS (
                SELECT code, level, description, parent_code, is_leaf, 0
                FROM hs_codes WHERE version=:version AND code=:code
                UNION ALL
                SELECT c.code, c.level, c.description, c.parent_code, c.is_leaf, s.depth+1
                -- Walk from the current node to its indexed children.
                FROM subtree s CROSS JOIN hs_codes c
                WHERE s.depth < :depth AND c.version=:version
                  AND c.parent_code=s.code AND c.level > s.level
            )
            SELECT s.*, EXISTS(SELECT 1 FROM hs_codes c
                                WHERE c.version=:version AND c.parent_code=s.code
                                  AND c.level > s.level) AS has_children
            FROM subtree s ORDER BY s.depth, s.code
            """,
            {"version": version, "code": code, "depth": max(0, max_depth)},
        ).fetchall()
    if not rows:
        return None
    nodes = {}
    for row in rows:
        item = dict(row)
        depth = item.pop("depth")
        item["version"] = version
        item["has_children"] = bool(item["has_children"])
        item["children"] = []
        nodes[item["code"]] = item
        if depth:
            nodes[item["parent_code"]]["children"].append(item)
    return nodes[code]
