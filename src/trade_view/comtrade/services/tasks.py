"""Generate missing monthly roots from the local publication catalogue."""

from sqlalchemy import String, cast, func, insert, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from trade_view.comtrade.db.models import Availability, CollectionTask
from trade_view.comtrade.reporter_order import rank_expression


def generate_missing_tasks(db: Session, *, period_from=None, period_to=None,
                           reporter_codes=None, max_new_tasks=None, dataset_codes=None) -> dict:
    query = select(Availability)
    if period_from:
        query = query.where(Availability.period >= period_from)
    if period_to:
        query = query.where(Availability.period <= period_to)
    if reporter_codes:
        query = query.where(Availability.reporter_code.in_(reporter_codes))
    if dataset_codes is not None:
        query = query.where(Availability.dataset_code.in_(dataset_codes))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    # A manually repaired legacy root can have a different display revision or key.
    # Identify captured datasets independently of the user's earlier repair.
    key = (cast(Availability.reporter_code, String) + "|" + Availability.period + "|"
           + Availability.classification_code + "|" + Availability.dataset_code + "|*|*|*")
    same_root = select(CollectionTask.id).where(
        CollectionTask.availability_dataset_code == Availability.dataset_code,
        CollectionTask.parent_id.is_(None),
        *(func.coalesce(col, "") == "" for col in
          (CollectionTask.flow_code, CollectionTask.partner_code, CollectionTask.cmd_code)),
    ).exists()
    matched_key = select(CollectionTask.id).where(CollectionTask.task_key == key).exists()
    missing = query.where(~same_root, ~matched_key)
    missing_count = db.scalar(select(func.count()).select_from(missing.subquery())) or 0
    rank = rank_expression(Availability.reporter_code).label("reporter_rank")
    fields = ("task_key", "reporter_code", "reporter_rank", "reporter_desc", "availability_dataset_code",
              "period", "classification_code", "api_classification", "expected_records")
    source = (missing.with_only_columns(key, Availability.reporter_code, rank, Availability.reporter_desc,
              Availability.dataset_code, Availability.period, Availability.classification_code,
              Availability.api_classification, Availability.total_records)
              .order_by(rank, Availability.period.desc(), Availability.reporter_code, Availability.id)
              .limit(max_new_tasks))
    table = CollectionTask.__table__
    command = {"sqlite": sqlite_insert, "postgresql": postgres_insert}.get(db.get_bind().dialect.name, insert)(table)
    command = command.from_select(fields, source)
    if hasattr(command, "on_conflict_do_nothing"):
        command = command.on_conflict_do_nothing(index_elements=["task_key"])
    result = db.execute(command)
    created = result.rowcount
    db.commit()
    return {"created": created, "skipped_existing": total - missing_count, "availability_rows": total,
            "message": f"已生成 {created} 个待采任务，已有 {total - missing_count} 个。"}
