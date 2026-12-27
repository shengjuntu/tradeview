import json
from collections.abc import Callable

from sqlalchemy import and_, case, func, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from trade_view.comtrade.db.models import Availability, CollectionTask, DataFile, utcnow
from trade_view.comtrade.services.comtrade_client import ComtradeAPIError, ComtradeClient


def api_classification(search_code, revision="HS") -> str:
    value = str(search_code or revision or "HS").strip().upper()
    # The monthly HS directory exposes concrete nomenclature editions H0–H6.
    if not value or (len(value) == 2 and value[0] == "H" and value[1].isdigit()):
        return "HS"
    return value


def _requeue_changed_datasets(db, changed, now):
    tasks = CollectionTask.__table__
    files = DataFile.__table__
    catalog = Availability.__table__
    in_dataset = tasks.c.availability_dataset_code.in_(changed)
    whole_root = and_(tasks.c.parent_id.is_(None), *[
        func.coalesce(col, "") == "" for col in (tasks.c.flow_code, tasks.c.partner_code, tasks.c.cmd_code)
    ])
    current_total = select(catalog.c.total_records).where(
        catalog.c.dataset_code == tasks.c.availability_dataset_code
    ).scalar_subquery()
    # Clearing the claim token fences a response already in flight. Subtrees
    # belong to the previous release until their root chooses to split again.
    db.execute(tasks.update().where(in_dataset).values(
        status=case((tasks.c.parent_id.is_(None), "pending"), else_="superseded"),
        expected_records=case((whole_root, current_total), else_=0),
        returned_records=0, attempts=0, lease_token=None, completed_at=None,
        file_path=None, retry_at=None, updated_at=now, last_error="上游目录已更新，等待重新核对。",
    ))
    db.execute(files.update().where(
        files.c.task_id.in_(select(tasks.c.id).where(in_dataset)), files.c.complete.is_(True)
    ).values(complete=False))


def sync_monthly_hs(db, *, progress: Callable[[int, int], None] | None = None) -> dict:
    payload = ComtradeClient().get_availability("HS")
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        raise ComtradeAPIError("UN Comtrade 可用性目录为空或格式异常，原有目录已保留。")
    count = payload.get("count")
    if count is not None and str(count) != str(len(rows)):
        raise ComtradeAPIError(f"目录声明 count={count}，实际收到 {len(rows)} 条，原有目录已保留。")
    catalog = {}
    now = utcnow()
    if progress:
        progress(0, len(rows))
    for item in rows:
        if not isinstance(item, dict):
            continue
        reporter = item.get("reporterCode")
        period = str(item.get("period") or "")
        if len(period) != 6 or not period.isdigit() or not 1 <= int(period[4:]) <= 12:
            continue
        try:
            reporter = int(reporter)
            records = int(item.get("totalRecords") or 0)
        except (TypeError, ValueError):
            continue
        if records < 0:
            continue
        revision = str(item.get("classificationCode") or "HS")
        code = str(item.get("datasetCode") or f"{reporter}-{period}-{revision}")
        catalog[code] = {
            "dataset_code": code,
            "reporter_code": reporter,
            "reporter_iso": item.get("reporterISO"),
            "reporter_desc": item.get("reporterDesc"),
            "period": period,
            "classification_code": revision,
            "api_classification": api_classification(item.get("classificationSearchCode"), "HS"),
            "total_records": records,
            "first_released": item.get("firstReleased"),
            "last_released": item.get("lastReleased"),
            "raw_json": json.dumps(item, ensure_ascii=False),
            "synced_at": now,
        }
    if not catalog:
        raise ComtradeAPIError("目录没有有效的月度数据集记录，原有目录已保留。")

    # One batched upsert per 500 records keeps the directory update atomic and
    # avoids a SELECT per dataset, even when refreshing the entire catalogue.
    records = list(catalog.values())
    table = Availability.__table__
    dialect = db.get_bind().dialect.name
    insert = {"sqlite": sqlite_insert, "postgresql": postgres_insert}.get(dialect)
    inserted = changed_count = 0
    try:
        for start in range(0, len(records), 500):
            batch = records[start:start + 500]
            codes = [row["dataset_code"] for row in batch]
            existing = {old.dataset_code: old for old in db.execute(select(
                table.c.dataset_code, table.c.total_records, table.c.last_released,
            ).where(table.c.dataset_code.in_(codes)))}
            inserted += len(batch) - len(existing)
            changed = []
            for row in batch:
                old = existing.get(row["dataset_code"])
                if old is None:
                    continue
                new_total, release = row["total_records"], row["last_released"]
                if not release:
                    row["last_released"] = old.last_released
                if ((new_total > 0 and new_total != old.total_records) or
                        (release and old.last_released and release != old.last_released)):
                    changed.append(old.dataset_code)
            if insert:
                statement = insert(table)
                updates = {key: statement.excluded[key] for key in batch[0] if key != "dataset_code"}
                db.execute(statement.on_conflict_do_update(index_elements=["dataset_code"], set_=updates), batch)
            else:
                for row in batch:
                    if row["dataset_code"] in existing:
                        db.execute(table.update().where(table.c.dataset_code == row["dataset_code"]).values(**row))
                    else:
                        db.execute(table.insert().values(**row))
            if changed:
                _requeue_changed_datasets(db, changed, now)
                changed_count += len(changed)
            if progress:
                progress(min(start + len(batch), len(rows)), len(rows))
        if progress:
            progress(len(rows), len(rows))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"received": len(rows), "inserted": inserted, "updated": len(records) - inserted,
            "changed_datasets": changed_count, "skipped": len(rows) - len(records), "count": payload.get("count", len(rows))}
