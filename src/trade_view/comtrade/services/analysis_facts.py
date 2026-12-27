"""Read one product/flow from published reporter-months, keeping the source of every value."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from itertools import groupby
from math import isfinite
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq
from sqlalchemy import and_, select
from sqlalchemy.orm import Session, load_only

from trade_view.comtrade.db.models import Availability, CollectionTask, DataFile
from trade_view.comtrade.services.observations import _fallback_commodity, registered_path
from trade_view.comtrade.services.partitions import includes_commodity


class _Unverified(Exception):
    def __init__(self, status, reason):
        self.status = status
        super().__init__(reason)


def _catalogue(db, edition, start, end, reporter, reporter_codes=None):
    # One SELECT holds a consistent ledger view across a concurrent catalogue refresh.
    # Stream one reporter/month at a time; never fetch raw upstream metadata or JSON payloads.
    statement = (
        select(Availability, CollectionTask, DataFile)
        .options(load_only(Availability.id, Availability.dataset_code, Availability.reporter_code,
                           Availability.reporter_desc, Availability.period, Availability.total_records,
                           Availability.first_released, Availability.last_released, Availability.classification_code),
                 load_only(CollectionTask.id, CollectionTask.parent_id, CollectionTask.status,
                           CollectionTask.reporter_code, CollectionTask.period, CollectionTask.classification_code,
                           CollectionTask.flow_code, CollectionTask.partner_code, CollectionTask.cmd_code,
                           CollectionTask.breakdown_mode, CollectionTask.expected_records, CollectionTask.returned_records,
                           CollectionTask.file_path),
                 load_only(DataFile.id, DataFile.path, DataFile.records, DataFile.sha256))
        .outerjoin(CollectionTask, and_(CollectionTask.availability_dataset_code == Availability.dataset_code,
                                        CollectionTask.status != "superseded"))
        .outerjoin(DataFile, and_(DataFile.task_id == CollectionTask.id, DataFile.file_type == "parquet",
                                  DataFile.complete.is_(True)))
        .where(Availability.classification_code == edition, Availability.period.between(start, end))
        .order_by(Availability.reporter_code, Availability.period, Availability.id)
        .execution_options(yield_per=512)
    )
    if reporter is not None:
        statement = statement.where(Availability.reporter_code == reporter)
    if reporter_codes is not None:
        statement = statement.where(Availability.reporter_code.in_(reporter_codes))
    return db.execute(statement)


def _release_time(dataset):
    value = dataset.last_released or dataset.first_released
    if value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _current_dataset(candidates):
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    releases = [(_release_time(dataset), dataset) for dataset in candidates.values()]
    if all(date is not None for date, _ in releases):
        latest = max(date for date, _ in releases)
        latest_rows = [dataset for date, dataset in releases if date == latest]
        if len(latest_rows) == 1:
            return latest_rows[0]
    raise _Unverified("ambiguous_release", "同月存在多份目录发布，无法唯一确定当前版本。")


def _filename(path):
    return path.replace("\\", "/").rsplit("/", 1)[-1]


@lru_cache(maxsize=8192)
def _footer(path, identity):
    # The caller re-stats every candidate, including a cached file, on every query.
    with pq.ParquetFile(path) as file:
        return file.metadata.num_rows, tuple(file.schema_arrow.names)


def _leaf_file(task, files):
    if task.file_path:
        # Worker commits the matching JSON basename on the same task. Earlier
        # databases sometimes retain a superseded Parquet registration.
        committed = Path(_filename(task.file_path))
        if committed.name.startswith("task_") and committed.suffix == ".json":
            files = [f for f in files if _filename(f.path) == committed.with_suffix(".parquet").name]
    if not files:
        raise _Unverified("missing_file", "已完成任务缺少当前 Parquet 文件登记。")
    if len({(f.path, f.records, f.sha256) for f in files}) != 1:
        raise _Unverified("ambiguous_files", "同一任务有多个不同的有效文件，无法唯一核对。")
    source = max(files, key=lambda f: f.id)
    if source.records != task.returned_records:
        raise _Unverified("incomplete", "任务与文件登记的行数不一致。")
    return source


def _snapshot(source):
    path = registered_path(source.path)
    if path is None:
        raise _Unverified("missing_file", "已登记的 Parquet 文件当前不可读取。")
    stat = path.stat()
    identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, source.sha256)
    rows, columns = _footer(str(path), identity)
    if source.records != rows:
        raise _Unverified("incomplete", "Parquet 实际行数与台账不符。")
    return str(path), identity, columns, source.id


def _root(tasks):
    roots = [t for t in tasks.values() if t.parent_id is None and not (t.flow_code or t.partner_code or t.cmd_code)]
    if not roots:
        raise _Unverified("not_collected", "本地尚无对应的整月采集任务。")
    return max(roots, key=lambda t: t.id)


def _leaves(dataset, tasks, files):
    root = _root(tasks)
    if root.expected_records != dataset.total_records or root.returned_records != dataset.total_records:
        raise _Unverified("incomplete", "整月任务尚未与当前目录总数核对。")
    children = defaultdict(list)
    for t in tasks.values():
        children[t.parent_id].append(t)
    snapshots = []

    def verify(t):
        if (t.reporter_code != dataset.reporter_code or t.period != dataset.period or
                t.classification_code not in (dataset.classification_code, "HS")):
            raise _Unverified("incomplete", "任务与当前目录范围不符。")
        if t.status == "empty" and t.returned_records == 0 and not children[t.id] and not files[t.id]:
            return
        if t.status != "completed" or t.returned_records <= 0:
            raise _Unverified("incomplete", "整月任务或其中的分片尚未核验完毕。")
        parts = children[t.id]
        if parts:
            if t.file_path or files[t.id] or sum(part.returned_records for part in parts) != t.returned_records:
                raise _Unverified("incomplete", "分片合计与上层任务不一致。")
            for part in parts:
                verify(part)
        else:
            snapshots.append((t, _leaf_file(t, files[t.id])))

    verify(root)
    return snapshots


# A missing extended dimension can be inferred from a recorded classic request.
# A column present with an unknown value is never silently cast to total.
_FIELDS = {
    "code": ("cmdCode", "cmd_code"), "flow": ("flowCode", "flow_code"),
    "reporter": ("reporterCode", "reporter_code"), "period": ("period",),
    "edition": ("classificationCode", "classification_code"),
    "partner": ("partnerCode", "partner_code"), "name": ("partnerDesc", "partner_desc"),
    "value": ("primaryValue", "primary_value"), "level": ("aggrLevel", "aggregation_level"),
    "product_name": ("cmdDesc", "cmd_desc"),
    "second": ("partner2Code", "partner2_code"), "customs": ("customsCode", "customs_code"),
    "transport": ("motCode", "transport_mode_code"),
}
_TOTAL = {"second": "0", "customs": "C00", "transport": "0"}
_QUANTITY_FIELDS = {"quantity": ("qty", "quantity"), "quantity_unit": ("qtyUnitAbbr", "quantity_unit")}


def _read_scopes(path, names, edition, products, level, prefix, requested_flow, reporter, period,
                 task_flow, task_product, task_partner, classic, selected_partners, include_quantity=False):
    physical = {name.lower(): name for name in names}
    aliases_by_field = {**_FIELDS, **_QUANTITY_FIELDS} if include_quantity else _FIELDS
    fields = {key: next((physical[n.lower()] for n in aliases if n.lower() in physical), None)
              for key, aliases in aliases_by_field.items()}
    frame = ds.dataset(path, format="parquet")
    condition = None

    def restrict(column, matches):
        nonlocal condition
        clause = matches | ds.field(column).is_null()
        condition = clause if condition is None else condition & clause

    for key in ("code", "flow"):
        column = fields[key]
        if not column or not (pa.types.is_string(frame.schema.field(column).type)
                              or pa.types.is_large_string(frame.schema.field(column).type)):
            continue
        if key == "flow":
            restrict(column, ds.field(column) == requested_flow)
        else:
            column_value = ds.field(column)
            included = column_value.isin(products)
            if level is not None:
                children = pc.utf8_length(column_value) == level
                if prefix:
                    children = children & pc.starts_with(column_value, pattern=prefix)
                included = included | children
            restrict(column, included)
    partner_field = fields["partner"]
    if selected_partners is not None and partner_field and pa.types.is_integer(frame.schema.field(partner_field).type):
        restrict(partner_field, ds.field(partner_field).isin(selected_partners))

    columns = [name for name in fields.values() if name is not None]
    result = {}
    for batch in frame.to_batches(columns=columns, filter=condition, batch_size=2048, use_threads=False):
        for values in batch.to_pylist():
            row = {key: values.get(col) for key, col in fields.items()}
            flow = row["flow"] if row["flow"] is not None else task_flow
            if flow is not None and str(flow) != requested_flow:
                continue
            code = row["code"] if row["code"] is not None else task_product
            if isinstance(code, int):
                # Old files can lose the leading zero of a chapter or heading.
                declared = str(row["level"])
                if declared in ("2", "4", "6") and code >= 0:
                    code = str(code).zfill(int(declared))
                elif level is not None or any(p.startswith("0") and str(int(p)) == str(code) for p in products):
                    raise _Unverified("unknown_scope", "旧文件的数字商品码缺少前导零与层级依据。")
            if code is not None:
                code = str(code)
                match_level = level is not None and code.isascii() and code.isdigit() and len(code) == level
                if code not in products and not (match_level and code.startswith(prefix)):
                    continue
            if code is None or flow is None:
                raise _Unverified("unknown_scope", "存在无法确定商品或流向的记录。")
            expected_level = "0" if code == "TOTAL" else str(len(code))
            if any(row[k] is not None and str(row[k]) != expected for k, expected in
                   (("reporter", str(reporter)), ("period", period), ("edition", edition), ("level", expected_level))):
                raise _Unverified("unknown_scope", "月度文件内的报告国、期间或分类与目录不符。")
            if any(row[k] is not None and str(row[k]) != total for k, total in _TOTAL.items()):
                continue
            if any(row[k] is None and (not classic or fields[k] is not None) for k in _TOTAL):
                raise _Unverified("unknown_dimensions", "第二伙伴、海关程序或运输方式无法确认为总项。")
            partner = row["partner"] if row["partner"] is not None else task_partner
            if partner is None or not str(partner).isascii() or not str(partner).isdigit():
                raise _Unverified("unknown_scope", "记录缺少可核对的伙伴代码。")
            partner = int(partner)
            if selected_partners is not None and partner not in selected_partners:
                continue
            key = (code, partner)
            if key in result:
                raise _Unverified("ambiguous_rows", "同一商品、流向、伙伴与总项维度存在重复记录。")
            try:
                amount = float(row["value"])
            except (TypeError, ValueError, OverflowError):
                amount = None
            if amount is not None and (amount < 0 or not isfinite(amount)):
                amount = None
            record = (row["name"], amount, row["product_name"])
            if include_quantity:
                record += (row["quantity"], row["quantity_unit"])
            result[key] = record
    return result


def _read_product(path, identity, names, edition, product, requested_flow, reporter, period,
                  task_flow, task_product, task_partner, classic, selected_partners, include_quantity=False):
    rows = _read_scopes(path, names, edition, (product,), None, "", requested_flow, reporter, period,
                        task_flow, task_product, task_partner, classic, selected_partners, include_quantity)
    return {partner: record for (_, partner), record in rows.items()}


# Keep repeated product/partner series warm while limiting memory for all-partner comparisons.
_read_selected = lru_cache(maxsize=8192)(_read_product)
_read_all = lru_cache(maxsize=512)(_read_product)


def _task_files(rows, dataset):
    tasks = {}
    files = defaultdict(list)
    for a, task, file in rows:
        if a.id == dataset.id and task is not None:
            tasks[task.id] = task
            if file is not None:
                files[task.id].append(file)
    return tasks, files


def _plans(db, classification_code, period_from, period_to, reporter_code, reporter_codes, include_evidence=False):
    plans = []
    ledger = _catalogue(db, classification_code, period_from, period_to, reporter_code, reporter_codes)
    for (reporter, month), group in groupby(ledger, lambda row: (row[0].reporter_code, row[0].period)):
        rows = list(group)
        facts = {"reporter_code": reporter, "reporter_desc": rows[0][0].reporter_desc, "period": month,
                 "status": "verified", "reason": None, "partners": {}}
        try:
            dataset = _current_dataset({a.id: a for a, _, _ in rows})
            facts["reporter_desc"] = dataset.reporter_desc
            if include_evidence:
                released = _release_time(dataset)
                facts.update(dataset_code=dataset.dataset_code, published_at=released.isoformat() if released else None)
            tasks, files = _task_files(rows, dataset)
            leaves = _leaves(dataset, tasks, files)
        except _Unverified as exc:
            leaves = []
            facts.update(status=exc.status, reason=str(exc))
        plans.append((facts, leaves))
    return plans


def iter_monthly_facts(db: Session, *, classification_code, cmd_code, period_from, period_to,
                       reporter_code=None, reporter_codes=None, flow_code="M", partner_codes=None,
                       include_evidence=False, include_quantity=False):
    """Return one coverage object per locally catalogued reporter/month; no upstream calls."""
    if flow_code not in ("M", "X"):
        raise ValueError("统计流向必须为 M 或 X。")
    # Exhaust the SQLite cursor before disk I/O. A long read cursor in rollback
    # journaling mode would otherwise stall the live collector's writes.
    selected = None if partner_codes is None else tuple(sorted(set(partner_codes)))
    reader = _read_all if selected is None or len(selected) > 8 else _read_selected
    plans = _plans(db, classification_code, period_from, period_to, reporter_code, reporter_codes, include_evidence)
    for facts, leaves in plans:
        reporter, month = facts["reporter_code"], facts["period"]
        try:
            partners = {}
            seen_paths = set()
            coverage_files = []
            for task, file in leaves:
                path, identity, names, file_id = _snapshot(file)
                physical = identity[:2] if identity[1] else path
                if physical in seen_paths:
                    raise _Unverified("ambiguous_files", "多个分片引用了同一物理文件。")
                seen_paths.add(physical)
                if (task.flow_code and task.flow_code != flow_code) or (
                        task.cmd_code and task.cmd_code != "ALL" and not includes_commodity(task.cmd_code, cmd_code)):
                    continue
                if include_evidence:
                    coverage_files.append({"file_id": file_id, "task_id": task.id, "sha256": file.sha256})
                product_rows = reader(
                    path, identity, names, classification_code, cmd_code, flow_code, reporter, month,
                    task.flow_code, _fallback_commodity(task.cmd_code), task.partner_code,
                    task.breakdown_mode == "classic", selected, include_quantity,
                )
                for partner, record in product_rows.items():
                    if partner in partners:
                        raise _Unverified("ambiguous_rows", "多个分片包含同一商品和伙伴记录。")
                    name, amount = record[:2]
                    entry = {"partner_code": partner, "partner_desc": name, "primary_value": amount,
                             "file_id": file_id, "task_id": task.id}
                    if include_quantity:
                        entry.update(quantity=record[3], quantity_unit=record[4])
                    partners[partner] = entry
            facts["partners"] = partners
            if include_evidence:
                facts["coverage_files"] = coverage_files
        except _Unverified as exc:
            facts.update(status=exc.status, reason=str(exc))
        except (OSError, pa.ArrowException):
            facts.update(status="unreadable_file", reason="月度文件读取失败或格式损坏。")
        yield facts


def read_monthly_facts(db: Session, **filters):
    return list(iter_monthly_facts(db, **filters))
