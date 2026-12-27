"""Query registered, complete Comtrade snapshots without contacting the upstream API."""

from collections import defaultdict
from functools import lru_cache
from math import isfinite
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import and_, select
from sqlalchemy.orm import Session, aliased

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.models import CollectionTask, DataFile
from trade_view.comtrade.services.partitions import LEVELS, includes_commodity


def registered_path(path: str) -> Path | None:
    """Find a registered file after a Docker volume or data directory moves."""
    original = Path(path)
    if original.is_file():
        return original.resolve()
    old_path = "/" + path.replace("\\", "/").strip("/")
    for kind in ("raw", "parquet"):
        prefix = f"/{kind}/un_comtrade/"
        if prefix in old_path:
            relative = Path(prefix.lstrip("/") + old_path.split(prefix, 1)[1])
            relocated = settings.data_dir / relative
            if ".." not in relative.parts and relocated.is_file():
                return relocated.resolve()
    if old_path.startswith("/app/data/"):
        relative = Path(old_path.removeprefix("/app/data/"))
        relocated = settings.data_dir / relative
        if ".." not in relative.parts and relocated.is_file():
            return relocated.resolve()
    return None


@lru_cache(maxsize=32_768)
def _parquet_count(path: Path, size: int, modified_ns: int) -> int:
    # Include file identity (size/mtime) in the key when a volume is restored.
    return pq.read_metadata(path).num_rows


def _scope(task: CollectionTask) -> tuple:
    return (task.flow_code or None, task.partner_code or None, task.cmd_code or None)


def _fallback_commodity(selector: str | None) -> str | None:
    if not selector or "," in selector or selector in LEVELS or selector == "ALL":
        return None
    return selector


def _catalog(db: Session, filters: dict) -> tuple[list[dict], dict]:
    child = aliased(CollectionTask)
    has_children = select(child.id).where(child.parent_id == CollectionTask.id).exists()
    statement = (
        select(CollectionTask, DataFile, has_children.label("has_children"))
        .outerjoin(DataFile, and_(DataFile.task_id == CollectionTask.id, DataFile.file_type == "parquet"))
        .order_by(DataFile.created_at.desc(), DataFile.id.desc())
    )
    for key in ("reporter_code", "partner_code", "flow_code", "cmd_code"):
        if key not in filters:
            continue
        column = getattr(CollectionTask, key)
        value = str(filters[key]) if key == "partner_code" else filters[key]
        condition = column == value
        # Broad tasks can contain records matching a narrower filter.
        if key != "reporter_code":
            condition = condition | column.is_(None) | (column == "")
        if key == "cmd_code":
            # A CSV or aggregation-level partition can contain the exact code.
            # The row predicate is authoritative after the partition is opened.
            condition = condition | column.like("%,%") | column.in_((*LEVELS, "ALL"))
        statement = statement.where(condition)
    if "period_from" in filters:
        statement = statement.where(CollectionTask.period >= filters["period_from"])
    if "period_to" in filters:
        statement = statement.where(CollectionTask.period <= filters["period_to"])
    # An HS collection task can contain concrete classifications such as H6 in its rows.
    if "classification_code" in filters:
        statement = statement.where(
            CollectionTask.classification_code.in_(("HS", filters["classification_code"]))
        )

    coverage = {"files": 0, "partial_files": 0, "missing_files": 0, "empty_tasks": 0}
    partial_tasks = set()
    complete_tasks = set()
    groups = defaultdict(dict)
    for task, file, has_children in db.execute(statement):
        if (
            "cmd_code" in filters and task.cmd_code and task.cmd_code != "ALL"
            and not includes_commodity(task.cmd_code, filters["cmd_code"])
        ):
            continue
        if has_children and task.status == "completed" and not task.file_path:
            # A reconciled parent counts its descendants and owns no canonical file.
            continue
        if file is None:
            if task.status in ("completed", "empty"):
                key = "missing_files" if task.returned_records else "empty_tasks"
                coverage[key] += 1
            continue
        if (
            not file.complete or task.status != "completed" or file.records <= 0
            or (task.returned_records and file.records != task.returned_records)
        ):
            partial_tasks.add(task.id)
            continue
        if task.file_path:
            json_name = task.file_path.replace("\\", "/").rsplit("/", 1)[-1]
            parquet_name = file.path.replace("\\", "/").rsplit("/", 1)[-1]
            if json_name.startswith("task_") and json_name.endswith(".json") and json_name[:-5] + ".parquet" != parquet_name:
                # A legacy retry could leave earlier files marked complete.
                partial_tasks.add(task.id)
                continue
        if task.id in complete_tasks:
            continue
        complete_tasks.add(task.id)
        group = (task.reporter_code, task.period, task.classification_code)
        # Statement order makes the first complete file for an identical scope the newest.
        groups[group].setdefault(_scope(task), (task, file))
    coverage["partial_files"] = len(partial_tasks - complete_tasks)

    snapshots = {}
    for scopes in groups.values():
        available = []
        for scope, (task, file) in sorted(scopes.items(), key=lambda entry: sum(part is not None for part in entry[0])):
            if any(all(a is None or a == b for a, b in zip(parent, scope)) for parent in available):
                continue
            path = registered_path(file.path)
            if path is None:
                coverage["missing_files"] += 1
                continue
            try:
                stat = path.stat()
                stored_rows = _parquet_count(path, stat.st_size, stat.st_mtime_ns)
            except (OSError, pa.ArrowInvalid):
                coverage["partial_files"] += 1
                continue
            if stored_rows != file.records:
                coverage["partial_files"] += 1
                continue
            available.append(scope)
            snapshots.setdefault(str(path), {
                "filename": str(path),
                "task_id": task.id,
                "file_id": file.id,
                "period": task.period,
                "reporter_code": task.reporter_code,
                "reporter_desc": task.reporter_desc,
                "classification_code": task.classification_code,
                "flow_code": task.flow_code or None,
                "partner_code": int(task.partner_code) if (task.partner_code or "").isdigit() else None,
                "cmd_code": _fallback_commodity(task.cmd_code),
            })
    coverage["files"] = len(snapshots)
    return list(snapshots.values()), coverage


# Each entry declares the output type and accepted source fields. A missing
# optional column is represented as typed NULL, including across older files.
_FIELDS = (
    ("period", "VARCHAR", ("period",), True),
    ("reporter_code", "BIGINT", ("reporterCode", "reporter_code"), True),
    ("reporter_desc", "VARCHAR", ("reporterDesc", "reporter_desc"), True),
    ("partner_code", "BIGINT", ("partnerCode", "partner_code"), True),
    ("partner_desc", "VARCHAR", ("partnerDesc", "partner_desc"), False),
    ("flow_code", "VARCHAR", ("flowCode", "flow_code"), True),
    ("classification_code", "VARCHAR", ("classificationCode", "classification_code"), True),
    ("cmd_code", "VARCHAR", ("cmdCode", "cmd_code"), True),
    ("cmd_desc", "VARCHAR", ("cmdDesc", "cmd_desc"), False),
    ("primary_value", "DOUBLE", ("primaryValue", "primary_value"), False),
    ("net_weight", "DOUBLE", ("netWgt", "net_weight"), False),
    ("quantity", "DOUBLE", ("qty", "quantity"), False),
    ("quantity_unit", "VARCHAR", ("qtyUnitAbbr", "quantity_unit", "qtyUnitCode"), False),
    ("partner2_code", "BIGINT", ("partner2Code", "partner2_code"), False),
    ("customs_code", "VARCHAR", ("customsCode", "customs_code"), False),
    ("transport_mode_code", "BIGINT", ("motCode", "transport_mode_code"), False),
    ("aggregation_level", "INTEGER", ("aggrLevel", "aggregation_level"), False),
    ("is_reported", "BOOLEAN", ("isReported", "is_reported"), False),
    ("is_aggregate", "BOOLEAN", ("isAggregate", "is_aggregate"), False),
)


def _projection(columns: list[str]) -> str:
    physical = {name.lower(): name for name in columns}
    output = []
    for name, datatype, aliases, use_catalog in _FIELDS:
        expressions = []
        for alias in aliases:
            column = physical.get(alias.lower())
            if column is None:
                continue
            identifier = '"' + column.replace('"', '""') + '"'
            cast = f"TRY_CAST(source.{identifier} AS {datatype})"
            expressions.append(f"NULLIF(TRIM({cast}), '')" if datatype == "VARCHAR" else cast)
        if use_catalog:
            expressions.append(f"CAST(catalog.{name} AS {datatype})")
        if not expressions:
            expressions.append(f"CAST(NULL AS {datatype})")
        value = expressions[0] if len(expressions) == 1 else f"COALESCE({', '.join(expressions)})"
        output.append(f"{value} AS {name}")
    return ",\n".join(output)


def _register_rows(connection, snapshots: list[dict]) -> None:
    source = connection.from_parquet(
        [snapshot["filename"] for snapshot in snapshots],
        union_by_name=True, filename=True, file_row_number=True, hive_partitioning=False,
    )
    source.create_view("source")
    connection.register("catalog", pa.Table.from_pylist(snapshots))
    projection = _projection(source.columns)
    connection.execute(f"""
        CREATE TEMP VIEW trade_rows AS
        SELECT {projection}, catalog.task_id, catalog.file_id, source.file_row_number
        FROM source JOIN catalog USING (filename)
    """)


def _row_predicates(filters: dict) -> tuple[list[str], list]:
    conditions = []
    params = []
    for key, column, operator in (
        ("reporter_code", "reporter_code", "="), ("partner_code", "partner_code", "="),
        ("flow_code", "flow_code", "="), ("classification_code", "classification_code", "="),
        ("cmd_code", "cmd_code", "="), ("period_from", "period", ">="), ("period_to", "period", "<="),
    ):
        if key in filters:
            conditions.append(f"{column} {operator} ?")
            params.append(filters[key])
    return conditions, params


def query_observations(db: Session, filters: dict, page: int, page_size: int) -> dict:
    snapshots, coverage = _catalog(db, filters)
    payload = {"items": [], "total": 0, "page": page, "page_size": page_size, "coverage": coverage}
    if not snapshots:
        return payload

    with duckdb.connect(config={"threads": 2}) as connection:
        _register_rows(connection, snapshots)
        conditions, params = _row_predicates(filters)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        result = connection.execute(
            f"""SELECT * EXCLUDE (file_row_number), COUNT(*) OVER () AS total
            FROM trade_rows {where}
            ORDER BY period DESC, reporter_code, classification_code, cmd_code,
                     partner_code, flow_code, file_id, file_row_number
            LIMIT ? OFFSET ?""",
            [*params, page_size, (page - 1) * page_size],
        )
        names = [column[0] for column in result.description[:-1]]
        records = result.fetchall()
        if records:
            payload["total"] = records[0][-1]
            payload["items"] = [
                dict(zip(names, [None if isinstance(value, float) and not isfinite(value) else value for value in row[:-1]]))
                for row in records
            ]
        elif page > 1:
            payload["total"] = connection.execute(f"SELECT COUNT(*) FROM trade_rows {where}", params).fetchone()[0]
    return payload


def query_observed_codes(
    db: Session, filters: dict, q: str | None, page: int, page_size: int,
) -> dict:
    """List distinct commodity codes and editions present in the filtered local observations."""
    snapshots, coverage = _catalog(db, filters)
    payload = {"items": [], "total": 0, "page": page, "page_size": page_size, "coverage": coverage}
    if not snapshots:
        return payload

    conditions, params = _row_predicates(filters)
    conditions.extend(("classification_code IS NOT NULL", "cmd_code IS NOT NULL"))
    keyword = (q or "").strip()
    if keyword.isdigit():
        conditions.append("starts_with(cmd_code, ?)")
        params.append(keyword)
    elif keyword:
        conditions.append("(starts_with(upper(cmd_code), ?) OR contains(lower(cmd_desc), ?))")
        params.extend((keyword.upper(), keyword.lower()))
    where = " AND ".join(conditions)
    codes = f"""
        SELECT classification_code, cmd_code, MAX(cmd_desc) AS cmd_desc
        FROM trade_rows WHERE {where}
        GROUP BY classification_code, cmd_code
    """
    with duckdb.connect(config={"threads": 2}) as connection:
        _register_rows(connection, snapshots)
        records = connection.execute(
            f"""SELECT *, COUNT(*) OVER () AS total FROM ({codes}) AS codes
            ORDER BY cmd_code, classification_code LIMIT ? OFFSET ?""",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
        if records:
            payload["total"] = records[0][-1]
            payload["items"] = [
                {"classification_code": edition, "cmd_code": code, "cmd_desc": description}
                for edition, code, description, _ in records
            ]
        elif page > 1:
            payload["total"] = connection.execute(
                f"SELECT COUNT(*) FROM ({codes}) AS codes", params,
            ).fetchone()[0]
    return payload
