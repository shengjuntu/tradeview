"""Upgrade the embedded collector in place, without downloading its catalogue."""

import json

from datetime import timedelta, timezone
import re

from sqlalchemy import bindparam, case, func, inspect, or_, select, update

from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.models import Availability, CollectionTask, DataFile, Setting, latest_task_index, reporter_task_index, utcnow
from trade_view.comtrade.reporter_order import FALLBACK_RANK, GDP_YEAR, rank_expression
from trade_view.comtrade.services.availability import api_classification

_VERSION = "migration.comtrade.scope.v1"


def _upgrade_columns(conn):
    fields = {
        "availability": {"api_classification": "VARCHAR(12) DEFAULT 'HS' NOT NULL"},
        "collection_tasks": {
            "api_classification": "VARCHAR(12) DEFAULT 'HS' NOT NULL",
            "breakdown_mode": "VARCHAR(12) DEFAULT 'classic' NOT NULL",
            "lease_token": "VARCHAR(36)",
            "retry_at": "TIMESTAMP WITH TIME ZONE" if conn.dialect.name == "postgresql" else "DATETIME",
        },
    }
    for table, definitions in fields.items():
        columns = {col["name"]: col["type"] for col in inspect(conn).get_columns(table)}
        for field, definition in definitions.items():
            if field not in columns:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {field} {definition}")
        # SQLite does not enforce VARCHAR lengths. PostgreSQL does.
        if table == "collection_tasks" and conn.dialect.name == "postgresql":
            if getattr(columns["cmd_code"], "length", None) == 20:
                conn.exec_driver_sql("ALTER TABLE collection_tasks ALTER COLUMN cmd_code TYPE VARCHAR(160)")


def _restore_catalog(conn):
    table = Availability.__table__
    catalog = {}
    changes = []
    for row in conn.execute(select(
        table.c.id, table.c.dataset_code, table.c.classification_code, table.c.api_classification,
        table.c.total_records, table.c.raw_json,
    )):
        try:
            raw = json.loads(row.raw_json or "{}")
        except (ValueError, TypeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        revision = row.classification_code
        if revision == "HS" and raw.get("classificationCode"):
            revision = str(raw["classificationCode"])
        search = api_classification(raw.get("classificationSearchCode"), revision)
        catalog[row.dataset_code] = revision, search, row.total_records
        if (revision, search) != (row.classification_code, row.api_classification):
            changes.append({"row_id": row.id, "edition": revision, "search": search})
    if changes:
        conn.execute(table.update().where(table.c.id == bindparam("row_id")).values(
            classification_code=bindparam("edition"), api_classification=bindparam("search")
        ), changes)
    return catalog


def _restore_tasks(conn, catalog):
    table = CollectionTask.__table__
    tasks = conn.execute(select(
        table.c.id, table.c.task_key, table.c.parent_id, table.c.availability_dataset_code,
        table.c.classification_code, table.c.api_classification, table.c.flow_code,
        table.c.partner_code, table.c.cmd_code, table.c.expected_records, table.c.returned_records,
        table.c.status,
    )).all()
    keys = {task.task_key for task in tasks}
    # Old split parents could have a dozen completed zero-row children. Check
    # the root through the corrected API before repeating any of those calls.
    covered_parents = {
        task.id for task in tasks if not task.parent_id and
        task.status in {"split", "needs_split", "completed"} and
        not (task.flow_code or task.partner_code or task.cmd_code)
    }
    changes = {}
    now = utcnow()
    for task in tasks:
        info = catalog.get(task.availability_dataset_code)
        revision, api, total = info or (
            task.classification_code, api_classification(None, task.classification_code), task.expected_records,
        )
        values = {}
        if task.classification_code != revision:
            values["classification_code"] = revision
        if task.api_classification != api:
            values["api_classification"] = api
        key_parts = task.task_key.split("|")
        if info and len(key_parts) == 7 and key_parts[2] == "HS" and key_parts[3] == task.availability_dataset_code:
            key_parts[2] = revision
            canonical_key = "|".join(key_parts)
            if canonical_key not in keys:
                keys.add(canonical_key)
                values["task_key"] = canonical_key

        unfiltered = not (task.flow_code or task.partner_code or task.cmd_code)
        if unfiltered and info and task.expected_records != total:
            values["expected_records"] = total
        # A hand-repaired task with a positive, matching count remains complete.
        # Empty filtered requests against a wrong edition path need revalidation.
        mismatch = unfiltered and total > 0 and task.returned_records != total
        wrong_edition = task.classification_code != api
        zero_suspect = task.returned_records == 0 and (unfiltered or wrong_edition)
        invalid = (task.status in {"split", "needs_split"} or
                   (task.status == "completed" and (mismatch or zero_suspect)))
        if task.parent_id in covered_parents and (
            invalid or (wrong_edition and task.status == "completed") or
            task.status in {"pending", "retry", "failed", "running"}
        ):
            values.update(status="superseded", last_error="旧版分片已暂停；父任务重新拆分时将按需补采。")
        elif invalid:
            values.update(status="pending", last_error="已修复 API 查询口径，等待重新核对数据。")
        if "status" in values:
            values.update(attempts=0, completed_at=None, retry_at=None,
                          returned_records=0, file_path=None, updated_at=now)
        elif task.status == "completed" and not task.returned_records:
            # A confirmed empty filtered scope still participates in split
            # reconciliation, but has no usable data file.
            values.update(status="empty", file_path=None, last_error=None, updated_at=now)
        if values:
            # Batch by changed column set; avoid writes to every valid task.
            columns = tuple(sorted(values))
            changes.setdefault(columns, []).append({"row_id": task.id, **values})
    for columns, rows in changes.items():
        stmt = table.update().where(table.c.id == bindparam("row_id")).values(
            {column: bindparam(column) for column in columns}
        )
        conn.execute(stmt, rows)

    # Legacy reruns marked every historical file complete, including the old
    # empty JSON from before a successful manual repair. Preserve those files
    # and their audit records but exclude them from confirmed coverage.
    files = DataFile.__table__
    invalid_snapshot = select(table.c.id).where(table.c.id == files.c.task_id, or_(
        table.c.status != "completed", table.c.returned_records != files.c.records,
    )).exists()
    conn.execute(files.update().where(files.c.complete.is_(True),
                                      or_(files.c.records <= 0, invalid_snapshot)).values(complete=False))
    # The previous worker could flag older snapshots of the same length as
    # complete too. Prefer the task's current JSON path and the latest sibling
    # Parquet from that write, keeping older registrations as partial history.
    canonical_first = case((files.c.path == table.c.file_path, 0), else_=1)
    ranked = select(files.c.id, func.row_number().over(
        partition_by=(files.c.task_id, files.c.file_type),
        order_by=(canonical_first, files.c.created_at.desc(), files.c.id.desc()),
    ).label("rank")).select_from(
        files.join(table, files.c.task_id == table.c.id)
    ).where(files.c.complete.is_(True)).subquery()
    conn.execute(files.update().where(files.c.id.in_(
        select(ranked.c.id).where(ranked.c.rank > 1)
    )).values(complete=False))


def _upgrade_queue(conn, settings):
    marker = "migration.comtrade.continuous.v1"
    if conn.execute(select(settings.c.key).where(settings.c.key == marker)).first():
        return
    latest_task_index.create(conn, checkfirst=True)
    table = CollectionTask.__table__
    # 5.7.2 stored error text, but no HTTP status column. Only recover
    # errors emitted by the old transport with a known temporary cause.
    temporary = re.compile(r"^UN Comtrade (?:网络请求失败：|返回 HTTP (?:408|425|429|5\d\d)：)")
    now = utcnow()
    retry = []
    for row in conn.execute(select(table.c.id, table.c.last_error, table.c.updated_at)
                            .where(table.c.status == "failed")):
        if temporary.match(row.last_error or ""):
            when = row.updated_at or now
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            retry.append({"row_id": row.id, "due": when + timedelta(days=1)})
    if retry:
        conn.execute(table.update().where(table.c.id == bindparam("row_id")).values(
            status="retry", retry_at=bindparam("due"), lease_token=None), retry)
    conn.execute(settings.insert().values(key=marker, value="1", updated_at=now))


def initialize_database(engine, max_attempts):
    with engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        elif conn.dialect.name == "postgresql":
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(768119452)")
        Base.metadata.create_all(conn)
        settings = Setting.__table__
        rank_migration = f"migration.comtrade.reporter_order.{GDP_YEAR}"
        if conn.execute(select(settings.c.key).where(settings.c.key == rank_migration)).first() is None:
            table = CollectionTask.__table__
            if "reporter_rank" not in {col["name"] for col in inspect(conn).get_columns(table.name)}:
                conn.exec_driver_sql(
                    f"ALTER TABLE collection_tasks ADD COLUMN reporter_rank INTEGER DEFAULT {FALLBACK_RANK} NOT NULL"
                )
            conn.execute(table.update().values(reporter_rank=rank_expression(table.c.reporter_code),
                                              updated_at=table.c.updated_at))
            reporter_task_index.create(conn, checkfirst=True)
            conn.execute(settings.insert().values(key=rank_migration, value="1", updated_at=utcnow()))
        if conn.execute(select(settings.c.key).where(settings.c.key == _VERSION)).first() is None:
            _upgrade_columns(conn)
            _restore_tasks(conn, _restore_catalog(conn))
            conn.execute(settings.insert().values(key=_VERSION, value="1", updated_at=utcnow()))
        _upgrade_queue(conn, settings)
        # A persisted deadline on an exhausted transient retry is its long cooldown.
        table = CollectionTask.__table__
        conn.execute(update(table).where(
            or_(table.c.status == "pending",
                (table.c.status == "retry") & table.c.retry_at.is_(None)), table.c.attempts >= max_attempts
        ).values(status="failed", retry_at=None, lease_token=None, updated_at=utcnow(),
                 last_error=func.coalesce(table.c.last_error, "已达到最大尝试次数。")))
        # Modern in-flight requests have a fenced lease and can resume even if
        # interrupted during a final attempt. Legacy unknown claims keep their budget.
        exhausted = table.c.attempts >= max_attempts
        resumable = table.c.lease_token.is_not(None) & exhausted
        conn.execute(update(table).where(table.c.status == "running").values(
            status=case((resumable, "retry"), (exhausted, "failed"), else_="retry"),
            retry_at=case((resumable, utcnow() + timedelta(days=1)), else_=None),
            lease_token=None, last_error="采集服务在请求完成前退出。", updated_at=utcnow(),
        ))
