"""Comparable import and export totals from China's monthly Comtrade releases."""

from math import fsum

from trade_view.comtrade.services.export_profile import (
    CHINA, TOTAL, _amount, _combine_rows, _month_plans, _month_scopes, _monthly_mix,
    _periods_ending, _released_months, _sum_amounts, _unavailable,
)


# The narrow automatic search and both directions of the main query use the
# same ledger plan for each month, including the selected dataset revision.
def _comparison_window(db, period, edition):
    if period and edition:
        return period, edition
    choices = _released_months(db, period, edition)
    for month, version, confirmed in choices:
        if not confirmed:
            continue
        plans = _month_plans(db, version, month, month)
        for flow_code in ("M", "X"):
            fact = _month_scopes(db, version, month, month, (TOTAL,), partners=(0,),
                                 flow_code=flow_code, plans=plans).get(month)
            if (not fact or fact["coverage"]["status"] != "verified"
                    or _amount(fact["values"].get((TOTAL, 0))) is None):
                break
        else:
            return month, version
    return (choices[0][0], choices[0][1]) if choices else (period, edition)


def _amount_status(imports, exports, reason=None):
    if reason or imports is None or exports is None:
        return {"balance_usd": None, "balance_status": "unverified",
                "balance_reason": reason or "missing_or_unverified"}
    difference = exports - imports
    status = "surplus" if difference > 0 else "deficit" if difference < 0 else "balanced"
    return {"balance_usd": difference, "balance_status": status, "balance_reason": None}


def _world_entry(period, snapshot):
    evidence = snapshot["denominator"]
    observed = _amount(evidence)
    status, reason = snapshot["coverage"]["status"], snapshot["coverage"]["reason"]
    if status == "verified":
        if not snapshot["coherent"] or snapshot["overlap_conflict"]:
            status, reason = "inconsistent", "分项或重叠关税区金额待核对。"
        elif observed is None:
            status, reason = "missing_world_total", "缺全球合计。"
    return {"period": period, "status": status, "reason": reason, "observed_value_usd": observed,
            "task_id": evidence["task_id"] if evidence else None, "file_id": evidence["file_id"] if evidence else None}


def _side(db, edition, periods, months, scope, grouping, direction, plans):
    products = tuple(dict.fromkeys((TOTAL, scope)))
    facts = (_month_scopes(db, edition, periods[0], periods[-1], products, flow_code=direction, plans=plans)
             if periods and edition else {})
    snapshots = [_monthly_mix(facts.get(month) or _unavailable(), products, scope, False, grouping, month)
                 for month in periods]
    world_rows = [_world_entry(month, entry) for month, entry in zip(periods, snapshots)]
    checked = sum(row["status"] == "verified" for row in world_rows)
    observed_world = _sum_amounts(row["observed_value_usd"] for row in world_rows)
    world = observed_world if checked == months else None
    monthly_rows = []
    memberships = {}
    for month, snapshot in zip(periods, snapshots):
        for key, members in snapshot["members"].items():
            memberships.setdefault(key, {})[month] = {member["key"] for member in members}
        rows = snapshot["rows"]
        if not snapshot["coherent"] or snapshot["overlap_conflict"]:
            rows = [{**row, "value_usd": None} for row in rows]
        monthly_rows.append(rows)
    partners = {row["key"]: row for row in _combine_rows(monthly_rows, months)}
    listed = fsum(row["observed_value_usd"] or 0 for row in partners.values())
    summary = {"value_usd": world, "observed_value_usd": observed_world, "months_verified": checked,
               "mode": "world" if world is not None else "observed" if listed > 0 else "empty",
               "by_month": world_rows, "chart_value_usd": world if world is not None else listed}
    return summary, partners, memberships


def _paired_rows(imports, exports, import_groups, export_groups):
    items = []
    for key in imports.keys() | exports.keys():
        inbound, outbound = imports.get(key), exports.get(key)
        reason = ("member_mismatch" if inbound and outbound and import_groups.get(key) != export_groups.get(key)
                  else None)
        items.append({"key": key, "name": (outbound or inbound)["name"], "imports": inbound, "exports": outbound,
                      **_amount_status(_amount(inbound), _amount(outbound), reason)})
    return sorted(items, key=lambda row: (
        -sum((row[direction] or {}).get("observed_value_usd") or 0 for direction in ("imports", "exports")),
        isinstance(row["key"], str), row["key"],
    ))


def _plot_rows(items, imports, exports, tail_pct):
    observed = [{"key": row["key"], "name": row["name"],
                 "imports_usd": (row["imports"] or {}).get("observed_value_usd"),
                 "exports_usd": (row["exports"] or {}).get("observed_value_usd")} for row in items]
    plot = [row for row in observed if (row["imports_usd"] or 0) > 0 or (row["exports_usd"] or 0) > 0]
    directions = (("imports_usd", imports), ("exports_usd", exports))
    totals = {key: summary["chart_value_usd"] for key, summary in directions}
    listed = {key: fsum(row[key] or 0 for row in plot) for key in totals}
    if tail_pct:
        folded = dict.fromkeys(totals, 0)
        cut = len(plot)
        while cut > 1:
            proposal = {key: folded[key] + (plot[cut - 1][key] or 0) for key in totals}
            if any(proposal[key] > totals[key] * tail_pct / 100 for key in totals):
                break
            folded, cut = proposal, cut - 1
        if len(plot) - cut >= 2:
            plot = [*plot[:cut], {"key": "other", "name": "其他已列伙伴", **folded,
                                 "member_count": len(plot) - cut}]
    residual = {key: max(0, totals[key] - listed[key]) if summary["mode"] == "world" else None
                for key, summary in directions}
    if any((value or 0) > 0 for value in residual.values()):
        plot.append({"key": "unallocated", "name": "未分列差额", **residual})
    return plot


def china_trade_balance(db, *, period=None, classification_code=None, months=1, cmd_code=None,
                        destination_grouping="country", tail_pct=0):
    scope = cmd_code or TOTAL
    period, edition = _comparison_window(db, period, classification_code)
    periods = _periods_ending(period, months) if period else []
    plans = _month_plans(db, edition, periods[0], periods[-1]) if periods and edition else []
    imports, origins, import_groups = _side(db, edition, periods, months, scope, destination_grouping, "M", plans)
    exports, destinations, export_groups = _side(db, edition, periods, months, scope, destination_grouping, "X", plans)
    items = _paired_rows(origins, destinations, import_groups, export_groups)
    return {"dataset": "UN Comtrade", "reporter_code": CHINA, "currency": "USD",
            "period": period, "period_from": periods[0] if periods else None, "period_to": period, "months": months,
            "classification_code": edition, "cmd_code": cmd_code, "destination_grouping": destination_grouping,
            "world": {"imports": imports, "exports": exports, **_amount_status(_amount(imports), _amount(exports))},
            "items": items, "plot": _plot_rows(items, imports, exports, tail_pct)}
