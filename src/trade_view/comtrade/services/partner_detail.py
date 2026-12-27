"""Monthly bilateral trade and HS breakdowns using China as the reporter."""

from collections import defaultdict
from math import fsum

from trade_view.comtrade.services.destination_groups import accepts_partner_group, partner_candidates
from trade_view.comtrade.services.export_profile import (
    CHINA, TOTAL, _amount, _month_plans, _month_scopes, _monthly_mix, _periods_ending, _sum_amounts, _unavailable,
    _year_earlier,
)
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS
from trade_view.comtrade.services.trade_balance import _amount_status


DIRECTIONS = (("imports", "M"), ("exports", "X"))


def _scope_amount(records, verified):
    observed = _sum_amounts(_amount(record) for record in records)
    value = observed if verified and records and all(_amount(record) is not None for record in records) else None
    evidence = dict.fromkeys((record["file_id"], record["task_id"]) for record in records if record)
    return {"value_usd": value, "observed_value_usd": observed,
            "evidence": [{"file_id": file, "task_id": task} for file, task in evidence]}


def _month_detail(fact, period, key, grouping, root, parent, level):
    scope = _monthly_mix(fact, (TOTAL, root), root, False, grouping, period)
    selected = next((row for row in scope["rows"] if row["key"] == key), None)
    members = {row["key"] for row in scope["members"].get(key, [])}
    if selected and isinstance(key, int):
        members = {key}
    values = fact["values"]
    coverage = fact["coverage"]
    valid = coverage["status"] == "verified" and scope["coherent"] and not scope["overlap_conflict"]
    status, reason = coverage["status"], coverage["reason"]
    total = _scope_amount([values.get((root, member)) for member in sorted(members)], valid)
    if status == "verified" and total["value_usd"] is None:
        status = "scope_inconsistent" if not valid else "missing_partner_amount"
        reason = "贸易分项或重叠关税区金额待核对。" if not valid else "缺该伙伴的核验金额。"
    base = _scope_amount([values.get((parent, member)) for member in sorted(members)], valid)
    matched = defaultdict(dict)
    descriptions = {}
    for (code, member), record in values.items():
        if member in members and len(code) == level and code.startswith("" if parent == TOTAL else parent):
            matched[code][member] = record
            descriptions[code] = record["description"] or code
    products = {code: {"key": code, "name": descriptions[code],
                        **_scope_amount([by_member.get(member) for member in sorted(members)], valid)}
                for code, by_member in matched.items()}
    subtotal = fsum(row["observed_value_usd"] or 0 for row in products.values())
    base_amount = base["observed_value_usd"]
    root_amount = total["observed_value_usd"]
    consistent = ((base_amount is None or subtotal <= base_amount)
                  and (root_amount is None or max(subtotal, base_amount or 0) <= root_amount))
    if not consistent:
        base = {**base, "value_usd": None}
        products = {code: {**row, "value_usd": None} for code, row in products.items()}
    return {"trend": {**total, "status": status, "reason": reason, "members": sorted(members)},
            "base": base, "products": products, "name": selected["name"] if selected else None}


def _period_amount(rows):
    observed_months = sum(row is not None and row["observed_value_usd"] is not None for row in rows)
    verified_months = sum(_amount(row) is not None for row in rows)
    return {"value_usd": _sum_amounts(_amount(row) for row in rows) if verified_months == len(rows) else None,
            "observed_value_usd": _sum_amounts(row["observed_value_usd"] for row in rows if row),
            "months_verified": verified_months, "months_observed": observed_months}


def _period_pair(details, periods, code=None, *, trend=False):
    def record(side, month):
        detail = details[side][month]
        if trend:
            return detail["trend"]
        return detail["base"] if code is None else detail["products"].get(code)

    result = {side: _period_amount([record(side, month) for month in periods]) for side, _ in DIRECTIONS}
    mismatch = any(details["imports"][month]["trend"]["members"] != details["exports"][month]["trend"]["members"]
                   for month in periods)
    result.update(_amount_status(_amount(result["imports"]), _amount(result["exports"]),
                                 "member_mismatch" if mismatch else None))
    return result


def _change(current, baseline, matching_members):
    if not matching_members:
        return None
    now, before = current["balance_usd"], baseline["balance_usd"]
    return now - before if now is not None and before is not None else None


def _composition(pair, rows, key):
    known_total = pair[key]["value_usd"]
    listed = fsum(row["current"][key]["observed_value_usd"] or 0 for row in rows)
    return {"basis_value_usd": known_total if known_total is not None else listed,
            "basis": "verified_total" if known_total is not None else "observed_subtotal",
            "unallocated_usd": max(0, known_total - listed) if known_total is not None else None}


def _waterfall(current, baseline, rows, delta, residual):
    if delta is None:
        return None
    ranked = sorted((row for row in rows if row["contribution_usd"]),
                    key=lambda row: (-abs(row["contribution_usd"]), row["key"]))
    start, end = baseline["balance_usd"], current["balance_usd"]
    steps = [{"key": "baseline", "name": "上年同期", "kind": "total", "value_usd": start,
              "from_usd": 0, "to_usd": start}]
    changes = [{"key": row["key"], "name": row["name"], "kind": "product",
                "value_usd": row["contribution_usd"]} for row in ranked[:6]]
    if len(ranked) > 6:
        changes.append({"key": "other", "name": "其余已核验", "kind": "other", "count": len(ranked) - 6,
                        "value_usd": fsum(row["contribution_usd"] for row in ranked[6:])})
    if residual != 0:
        changes.append({"key": "unallocated", "name": "未分解变动", "kind": "unallocated", "value_usd": residual})
    values = [start]
    for row in changes:
        before = fsum(values)
        values.append(row["value_usd"])
        steps.append({**row, "from_usd": before, "to_usd": fsum(values)})
    steps.append({"key": "current", "name": "本期", "kind": "total", "value_usd": end,
                  "from_usd": 0, "to_usd": end})
    return {"change_usd": delta, "steps": steps}


def china_trade_partner(db, *, partner, period, classification_code, months=1, cmd_code=None, product_prefix=None,
                        destination_grouping="country"):
    partner = str(partner)
    if partner.isascii() and partner.isdigit():
        key = int(partner)
        if key not in INDIVIDUAL_PARTNERS:
            raise ValueError("伙伴编码应为一个已知的国家或地区。")
    else:
        key = partner
        if not accepts_partner_group(destination_grouping, key):
            raise ValueError("所选伙伴分组与当前口径不匹配。")
    if cmd_code and product_prefix and not product_prefix.startswith(cmd_code):
        raise ValueError("下钻编码须在所选商品范围内。")

    root = cmd_code or TOTAL
    parent = product_prefix or root
    level = 2 if parent == TOTAL else min(6, len(parent) + 2)
    prefix = "" if parent == TOTAL else parent
    current = _periods_ending(period, months)
    baseline = [_year_earlier(month) for month in current]
    periods = baseline + current
    selected_periods = set(periods)
    plans = [plan for plan in _month_plans(db, classification_code, periods[0], periods[-1])
             if plan[0] in selected_periods]
    candidates = partner_candidates(key, destination_grouping, periods, INDIVIDUAL_PARTNERS)
    codes = tuple(dict.fromkeys((TOTAL, root, parent)))
    details = {}
    partner_name = None
    for side, flow in DIRECTIONS:
        facts = _month_scopes(db, classification_code, periods[0], periods[-1], codes, level, prefix,
                              candidates, flow_code=flow, plans=plans)
        details[side] = {
            month: _month_detail(facts.get(month) or _unavailable(), month, key, destination_grouping, root, parent, level)
            for month in periods
        }
        partner_name = next((details[side][month]["name"] for month in reversed(periods)
                             if details[side][month]["name"]), partner_name)

    def trend(month):
        imports, exports = (details[side][month]["trend"] for side, _ in DIRECTIONS)
        return {"period": month, "imports": imports, "exports": exports,
                **_amount_status(_amount(imports), _amount(exports),
                                 "member_mismatch" if imports["members"] != exports["members"] else None)}

    same_members = isinstance(key, int) or all(
        details[side][now]["trend"]["members"] == details[side][before]["trend"]["members"]
        for side, _ in DIRECTIONS for now, before in zip(current, baseline)
    )
    trend_current = _period_pair(details, current, trend=True)
    trend_baseline = _period_pair(details, baseline, trend=True)
    scope_current = _period_pair(details, current)
    scope_baseline = _period_pair(details, baseline)
    products = {}
    for month in periods:
        for side, _ in DIRECTIONS:
            products.update({code: row["name"] for code, row in details[side][month]["products"].items()})
    rows = []
    for code, name in products.items():
        now, before = _period_pair(details, current, code), _period_pair(details, baseline, code)
        rows.append({"key": code, "name": name, "current": now, "baseline": before,
                     "contribution_usd": _change(now, before, same_members)})
    rows.sort(key=lambda row: row["key"])
    delta = _change(scope_current, scope_baseline, same_members)
    contributions = [row["contribution_usd"] for row in rows if row["contribution_usd"] is not None]
    residual = delta - fsum(contributions) if delta is not None else None
    return {"dataset": "UN Comtrade", "reporter_code": CHINA, "currency": "USD", "partner": key,
            "partner_name": partner_name or str(key), "destination_grouping": destination_grouping,
            "classification_code": classification_code, "period_from": current[0], "period_to": period,
            "baseline_from": baseline[0], "baseline_to": baseline[-1], "months": months,
            "cmd_code": cmd_code, "product_prefix": product_prefix, "hs_level": level,
            "comparable_members": same_members,
            "trend": {"current": [trend(month) for month in current], "baseline": [trend(month) for month in baseline],
                      "current_total": trend_current, "baseline_total": trend_baseline,
                      "change_usd": _change(trend_current, trend_baseline, same_members)},
            "composition": {side: _composition(scope_current, rows, side) for side, _ in DIRECTIONS},
            "product_totals": {"current": scope_current, "baseline": scope_baseline, "change_usd": delta,
                               "matched_products": len(contributions),
                               "unallocated_change_usd": residual},
            "waterfall": _waterfall(scope_current, scope_baseline, rows, delta, residual),
            "items": rows}
