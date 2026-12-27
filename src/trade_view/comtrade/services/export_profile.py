"""China-reported monthly trade, read from verified or explicitly partial local files."""

from collections import defaultdict
from functools import lru_cache
from itertools import groupby
from math import fsum

import pyarrow as pa
from sqlalchemy import or_, select

from trade_view.comtrade.db.models import Availability, CollectionTask
from trade_view.comtrade.services.analysis_facts import (
    _Unverified, _catalogue, _current_dataset, _leaf_file, _leaves, _read_scopes, _root, _snapshot, _task_files,
)
from trade_view.comtrade.services.destination_groups import disjoint_destinations, group_destinations
from trade_view.comtrade.services.observations import _fallback_commodity
from trade_view.comtrade.services.partitions import LEVELS, includes_commodity
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS


CHINA = 156
TOTAL = "TOTAL"


def _source(flow_code):
    return {"dataset": "UN Comtrade", "reporter_code": CHINA, "flow_code": flow_code, "currency": "USD",
            "basis": "reporter_imports" if flow_code == "M" else "reporter_exports", "frequency": "monthly"}


@lru_cache(maxsize=64)
def _trade_file(path, identity, names, edition, products, level, prefix, period, flow_code,
                 task_flow, task_product, task_partner, classic, partners):
    return _read_scopes(path, names, edition, products, level, prefix, flow_code, CHINA, period,
                        task_flow, task_product, task_partner, classic, partners)


def _partial_leaves(dataset, tasks, files):
    root = _root(tasks)
    children = {}
    for task in tasks.values():
        children.setdefault(task.parent_id, []).append(task)
    pending = [root]
    leaves = []
    while pending:
        task = pending.pop()
        if (task.reporter_code != CHINA or task.period != dataset.period
                or task.classification_code not in (dataset.classification_code, "HS")):
            continue
        if task.id in children:
            pending.extend(children[task.id])
        elif task.status == "completed" and task.returned_records > 0:
            try:
                leaves.append((task, _leaf_file(task, files[task.id])))
            except _Unverified:
                pass
    return leaves


def _matches_task(selector, products, level, prefix):
    if not selector or selector == "ALL":
        return True
    if any(includes_commodity(selector, code) for code in products):
        return True
    if level is None:
        return False
    if selector in LEVELS:
        return LEVELS[selector] == level
    return any(len(code) == level and code.startswith(prefix) for code in selector.split(","))


def _plan(rows):
    dataset = _current_dataset({a.id: a for a, _, _ in rows})
    tasks, files = _task_files(rows, dataset)
    root = _root(tasks)
    announced = dataset.total_records
    checked = min(root.returned_records, announced)
    try:
        return _leaves(dataset, tasks, files), "verified", None, checked, announced
    except _Unverified as exc:
        # Keep genuinely landed child observations available even while their
        # parent is being collected. Their amounts must not enter percentages.
        leaves = _partial_leaves(dataset, tasks, files)
        checked = sum(file.records for _, file in leaves)
        return leaves, exc.status, str(exc), checked, announced


def _month_plans(db, edition, start, end):
    # Plan using a consistent database view, then read files outside the cursor.
    plans = []
    for (_, period), group in groupby(_catalogue(db, edition, start, end, CHINA),
                                     lambda row: (row[0].reporter_code, row[0].period)):
        entries = list(group)
        try:
            plans.append((period, *_plan(entries)))
        except _Unverified as exc:
            plans.append((period, [], exc.status, str(exc), 0, entries[0][0].total_records))
    return plans


def _month_scopes(db, edition, start, end, products, level=None, prefix="", partners=None, *,
                  flow_code="X", plans=None, cache=True):
    if plans is None:
        plans = _month_plans(db, edition, start, end)
    result = {}
    # Full HS scans for matrix rankings can be large. Only retain the narrow read results.
    scan = _trade_file if cache else _trade_file.__wrapped__
    for period, leaves, status, reason, checked, announced in plans:
        seen_paths, conflicts = set(), set()
        values = {}
        for task, file in leaves:
            try:
                path, identity, names, file_id = _snapshot(file)
                physical = identity[:2] if identity[1] else path
                if physical in seen_paths:
                    raise _Unverified("ambiguous_files", "多个分片引用同一个文件。")
                seen_paths.add(physical)
                if (task.flow_code and task.flow_code != flow_code) or not _matches_task(task.cmd_code, products, level, prefix):
                    continue
                rows = scan(path, identity, names, edition, products, level, prefix, period, flow_code,
                            task.flow_code, _fallback_commodity(task.cmd_code), task.partner_code,
                            task.breakdown_mode == "classic", partners)
                conflicts.update(values.keys() & rows.keys())
                for key, (partner_name, amount, description) in rows.items():
                    values[key] = {"value_usd": amount, "description": description, "partner_name": partner_name,
                                   "task_id": task.id, "file_id": file_id}
            except _Unverified as exc:
                status, reason = exc.status, str(exc)
            except (OSError, pa.ArrowException):
                status, reason = "unreadable_file", "月度文件读取失败或格式损坏。"
        if conflicts:
            status, reason = "ambiguous_rows", "不同分片含相同口径的记录，已排除重复项。"
            for key in conflicts:
                values.pop(key, None)
        result[period] = {"coverage": {"status": status, "reason": reason, "ledger_rows": checked,
                                       "catalog_rows": announced}, "values": values}
    return result


def _released_months(db, period, edition):
    dataset, task = Availability, CollectionTask
    whole = [or_(col.is_(None), col == "") for col in (task.flow_code, task.partner_code, task.cmd_code)]
    confirmed = select(task.id).where(task.availability_dataset_code == dataset.dataset_code, task.parent_id.is_(None),
                                      *whole, task.status == "completed", task.returned_records > 0,
                                      task.returned_records == dataset.total_records).exists()
    query = select(dataset.period, dataset.classification_code, confirmed.label("confirmed")).where(
        dataset.reporter_code == CHINA, dataset.classification_code.in_([f"H{i}" for i in range(7)]))
    if period:
        query = query.where(dataset.period == period)
    if edition:
        query = query.where(dataset.classification_code == edition)
    return list(db.execute(query.distinct().order_by(dataset.period.desc(), dataset.classification_code.desc())))


def _amount(source):
    return source["value_usd"] if source else None


def _choose_window(db, period, edition, flow_code):
    if period is not None and edition is not None:
        return period, edition
    choices = _released_months(db, period, edition)
    for month, version, confirmed in choices:
        if not confirmed:
            continue
        fact = _month_scopes(db, version, month, month, (TOTAL,), partners=(0,), flow_code=flow_code).get(month)
        if fact and fact["coverage"]["status"] == "verified" and _amount(fact["values"].get((TOTAL, 0))) is not None:
            return month, version
    if choices:
        return choices[0][0], choices[0][1]
    return period, edition


def _unavailable():
    return {"coverage": {"status": "no_catalog", "reason": "本地目录中没有该月份和 HS 版本的中国数据。",
                         "ledger_rows": 0, "catalog_rows": None}, "values": {}}


def _share(amount, denominator):
    return amount / denominator * 100 if amount is not None and denominator and amount <= denominator else None


def _record(key, evidence, *, verified, name):
    return {"key": key, "name": name, "value_usd": _amount(evidence) if verified else None,
            "observed_value_usd": _amount(evidence), "file_id": evidence["file_id"], "task_id": evidence["task_id"]}


def _observed_bands(rows, limit, tail_pct, world_total):
    positive = [row for row in rows if (row["observed_value_usd"] or 0) > 0]
    observed = fsum(row["observed_value_usd"] for row in positive)
    split = min(limit or len(positive), len(positive))
    if tail_pct:
        # Keep the largest partner visible and fold only a cumulative low-value tail.
        budget = (world_total if world_total is not None else observed) * tail_pct / 100
        cutoff = len(positive)
        tail_amount = 0
        while cutoff > 1:
            tail_amount += positive[cutoff - 1]["observed_value_usd"]
            if tail_amount > budget:
                break
            cutoff -= 1
        split = cutoff if len(positive) - cutoff >= 2 else len(positive)
    bands = []
    for row in positive[:split]:
        band = {"key": row["key"], "name": row["name"], "value_usd": row["observed_value_usd"]}
        if row.get("unknown_amounts"):
            band["observed_only"] = True
        bands.append(band)
    if len(positive) > split:
        rest = positive[split:]
        other = {"key": "other", "name": "其他已列项", "value_usd": fsum(row["observed_value_usd"] for row in rest)}
        if tail_pct:
            other["member_count"] = len(rest)
        if any(row.get("unknown_amounts") for row in rest):
            other["observed_only"] = True
        bands.append(other)
    return bands, observed


def _chart(bands, observed, total, *, verified):
    if not verified or total is None or total <= 0 or observed > total:
        return None
    slices = list(bands)
    if bands and total > observed:
        slices.append({"key": "unallocated", "name": "未分列差额", "value_usd": total - observed})
    return slices


def _destination_flow(bands, slices, total, observed, coverage, overlap_conflict):
    if slices:
        return {"mode": "world", "basis_value_usd": total, "reason": None, "bands": slices}
    if not bands:
        return {"mode": "empty", "basis_value_usd": None, "reason": "no_positive_destinations", "bands": []}
    if coverage["status"] != "verified":
        reason = "coverage_unverified"
    elif overlap_conflict:
        reason = "overlap_conflict"
    elif total is None:
        reason = "world_total_missing"
    elif total == 0:
        reason = "world_total_zero"
    else:
        reason = "world_total_mismatch"
    # Ribbons can faithfully encode listed bilateral amounts even without a World
    # denominator. In this mode there is no estimated remainder or global share.
    return {"mode": "observed", "basis_value_usd": observed, "reason": reason, "bands": bands}


def _monthly_mix(fact, products, scope, product_view, grouping, month):
    values, coverage = fact["values"], fact["coverage"]
    verified = coverage["status"] == "verified"
    national = values.get((TOTAL, 0))
    denominator = values.get((scope, 0))
    rows = []
    for (product, partner), evidence in values.items():
        if product_view and product not in products:
            rows.append(_record(product, evidence, verified=verified, name=evidence["description"] or product))
        elif not product_view and product == scope and partner in INDIVIDUAL_PARTNERS:
            rows.append(_record(partner, evidence, verified=verified, name=evidence["partner_name"] or str(partner)))
    members, exclusions, overlap_conflict = {}, [], False
    if not product_view:
        rows, exclusions, overlap_conflict = disjoint_destinations(rows)
        rows, members = group_destinations(rows, grouping, month)
    national_total, total = _amount(national), _amount(denominator)
    listed = fsum(row["observed_value_usd"] or 0 for row in rows)
    coherent = total is None or (listed <= total and (national_total is None or total <= national_total))
    return {"rows": rows, "members": members, "exclusions": exclusions, "overlap_conflict": overlap_conflict,
            "national": national, "denominator": denominator, "coherent": coherent, "coverage": coverage}


def _sum_amounts(amounts):
    known = [amount for amount in amounts if amount is not None]
    return fsum(known) if known else None


def _rank(rows):
    return sorted(rows, key=lambda row: (row["observed_value_usd"] is None, -(row["observed_value_usd"] or 0),
                                         isinstance(row["key"], str), row["key"]))


def _combine_rows(months, months_required):
    by_key = defaultdict(list)
    for rows in months:
        for row in rows:
            by_key[row["key"]].append(row)
    result = []
    for items in by_key.values():
        latest = items[-1]
        observed_months = sum(row["observed_value_usd"] is not None for row in items)
        verified_months = sum(row["value_usd"] is not None for row in items)
        result.append({**latest, "value_usd": _sum_amounts(row["value_usd"] for row in items)
                       if verified_months == months_required else None,
                       "observed_value_usd": _sum_amounts(row["observed_value_usd"] for row in items),
                       "observed_months": observed_months, "requested_months": months_required,
                       "unknown_amounts": months_required - verified_months})
    return _rank(result)


def _combine_members(snapshots, rows, months_required):
    # A member's amounts enter a group only in months when they were counted in that group.
    by_group = defaultdict(list)
    for snapshot in snapshots:
        for group, members in snapshot["members"].items():
            by_group[group].append(members)
    result = {key: _combine_rows(members, months_required) for key, members in by_group.items()}
    for row in rows:
        if row["key"] in result:
            row["member_count"] = len(result[row["key"]])
    return result


def _periods_ending(end, months):
    index = int(end[:4]) * 12 + int(end[4:]) - 1
    indexes = range(index - months + 1, index + 1)
    return [f"{i // 12:04d}{i % 12 + 1:02d}" for i in indexes]


def _year_earlier(month):
    return f"{int(month[:4]) - 1:04d}{month[4:]}"


def china_export_mix(db, *, group_by="product", period=None, classification_code=None, hs_level=2,
                     parent_code=None, cmd_code=None, destination_grouping="country", flow_limit=0,
                     flow_code="X", months=1, tail_pct=0, page=1, page_size=50):
    period, version = _choose_window(db, period, classification_code, flow_code)
    product_view = group_by == "product"
    scope = (parent_code if product_view else cmd_code) or TOTAL
    products = tuple(dict.fromkeys((TOTAL, scope)))
    periods = _periods_ending(period, months) if period else []
    start = periods[0] if periods else None
    facts = (_month_scopes(db, version, start, period, products, hs_level if product_view else None,
                          parent_code or "", (0,) if product_view else None, flow_code=flow_code)
             if period and version else {})
    snapshots = [_monthly_mix(facts.get(month) or _unavailable(), products, scope, product_view,
                              destination_grouping, month) for month in periods]
    coverage_by_month = []
    denominator_evidence_by_month = []
    for month, snapshot in zip(periods, snapshots):
        evidence = snapshot["denominator"]
        coverage_by_month.append({"period": month, **snapshot["coverage"], "has_observations": month in facts
                                  and bool(facts[month]["values"]), "has_world_total": _amount(evidence) is not None,
                                  "totals_consistent": snapshot["coherent"] and not snapshot["overlap_conflict"]})
        if evidence:
            denominator_evidence_by_month.append({"period": month, "task_id": evidence["task_id"],
                                                  "file_id": evidence["file_id"]})
    months_verified = sum(item["status"] == "verified" for item in coverage_by_month)
    months_world = sum(item["status"] == "verified" and item["has_world_total"] for item in coverage_by_month)
    verified = months_verified == months
    coverage = dict(snapshots[0]["coverage"] if snapshots else _unavailable()["coverage"])
    if months > 1 and snapshots:
        coverage = {"status": "verified" if verified else "incomplete",
                    "reason": None if verified else "部分月份缺报或未通过核验。",
                    "ledger_rows": sum(item["ledger_rows"] for item in coverage_by_month),
                    "catalog_rows": _sum_amounts(item["catalog_rows"] for item in coverage_by_month)}
    coverage.update(months_requested=months, months_verified=months_verified, months_world_verified=months_world,
                    months_observed=sum(item["has_observations"] for item in coverage_by_month),
                    by_month=coverage_by_month)
    observed_total = _sum_amounts(_amount(item["denominator"]) for item in snapshots)
    national_amounts = [_amount(item["national"]) for item in snapshots]
    national_total = fsum(national_amounts) if verified and all(value is not None for value in national_amounts) else None
    total = observed_total if months_world == months else None
    denominator = next((item["denominator"] for item in reversed(snapshots) if item["denominator"]), None)
    if months == 1 and snapshots:
        rows = _rank(snapshots[0]["rows"])
        member_items, exclusions = snapshots[0]["members"], snapshots[0]["exclusions"]
    else:
        rows = _combine_rows([item["rows"] for item in snapshots], months)
        member_items = _combine_members(snapshots, rows, months)
        exclusions = [{"period": month, **item} for month, snapshot in zip(periods, snapshots)
                      for item in snapshot["exclusions"]]
    coherent = all(item["coherent"] for item in snapshots)
    overlap_conflict = any(item["overlap_conflict"] for item in snapshots)
    chart_eligible = verified and coherent and not overlap_conflict
    bands, observed = _observed_bands(rows, 8 if product_view else flow_limit,
                                      0 if product_view else tail_pct, total if chart_eligible else None)
    slices = _chart(bands, observed, total, verified=chart_eligible)
    can_share = slices is not None
    for row in rows:
        value = row["value_usd"]
        row["share_pct"] = _share(value, national_total) if can_share else None
        row["scope_share_pct"] = _share(value, total) if can_share else None
    offset = (page - 1) * page_size
    return {**_source(flow_code), "period": period, "period_from": start, "period_to": period, "months": months,
            "classification_code": version, "group_by": group_by, "hs_level": hs_level if product_view else None,
            "parent_code": parent_code, "cmd_code": cmd_code, "scope_code": scope,
            "scope_name": (denominator or {}).get("description"),
            "coverage": coverage, "national_value_usd": national_total, "scope_value_usd": total,
            "observed_scope_value_usd": observed_total, "listed_value_usd": observed if rows else None,
            "denominator_evidence": {k: denominator[k] for k in ("task_id", "file_id")} if denominator else None,
            "denominator_evidence_by_month": denominator_evidence_by_month,
            "flow": None if product_view else _destination_flow(bands, slices, total, observed, coverage, overlap_conflict),
            "destination_grouping": None if product_view else destination_grouping,
            "members_by_group": member_items, "excluded_overlaps": exclusions,
            "chart": slices, "items": rows[offset:offset + page_size], "total": len(rows),
            "page": page, "page_size": page_size}


def _periods(start, end):
    indexes = [int(value[:4]) * 12 + int(value[4:]) - 1 for value in (start, end)]
    if not 1 <= indexes[1] - indexes[0] + 1 <= 36:
        raise ValueError("月度曲线可查询按时间先后排列的 1 至 36 个月。")
    return [f"{i // 12:04d}{i % 12 + 1:02d}" for i in range(indexes[0], indexes[1] + 1)]


def china_export_trend(db, *, period_from, period_to, classification_code, cmd_code=None, partner_code=None, flow_code="X"):
    periods = _periods(period_from, period_to)
    scope = cmd_code or TOTAL
    partner = partner_code if partner_code is not None else 0
    products = tuple(dict.fromkeys((TOTAL, scope)))
    partners = tuple(sorted({0, partner}))
    facts = _month_scopes(db, classification_code, period_from, period_to, products, partners=partners, flow_code=flow_code)
    items = []
    for month in periods:
        fact = facts.get(month) or _unavailable()
        coverage = fact["coverage"]
        verified = coverage["status"] == "verified"
        values = fact["values"]
        record = values.get((scope, partner))
        denominator = values.get((scope if partner else TOTAL, 0))
        value, base = _amount(record), _amount(denominator)
        items.append({"period": month, "value_usd": value if verified else None, "observed_value_usd": value,
                      "share_pct": _share(value, base) if verified else None,
                      "denominator_usd": base if verified else None, "coverage": coverage,
                      "task_id": record["task_id"] if record else None, "file_id": record["file_id"] if record else None})
    return {**_source(flow_code), "classification_code": classification_code, "cmd_code": scope, "partner_code": partner,
            "share_basis": "product_world" if partner else "national_world", "items": items}
