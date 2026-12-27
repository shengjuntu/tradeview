"""Monthly composition of China's reported World trade at one HS level."""

from collections import defaultdict
from math import fsum

from trade_view.comtrade.services.export_profile import (
    TOTAL, _amount, _choose_window, _month_plans, _month_scopes, _monthly_mix, _periods_ending, _source, _unavailable,
)


def _structure_month(fact, period, scope, products, leaf):
    snapshot = _monthly_mix(fact, products, scope, True, "country", period)
    evidence = snapshot["denominator"]
    observed = _amount(evidence)
    status, reason = snapshot["coverage"]["status"], snapshot["coverage"]["reason"]
    if status == "verified":
        if not snapshot["coherent"]:
            status, reason = "inconsistent", "商品分项或本范围合计与上一级金额不符。"
        elif observed is None:
            status, reason = "missing_total", "本范围缺少已报全球合计。"
    valid = status == "verified"
    rows = [(row["key"], row["name"], row["value_usd"]) for row in snapshot["rows"]] if valid else []
    if valid and leaf:
        rows = [(scope, evidence["description"] or scope, observed)]
    return {
        "period": period, "total_usd": observed if valid else None, "observed_total_usd": observed,
        "status": status, "reason": reason, "file_id": evidence["file_id"] if evidence else None,
        "task_id": evidence["task_id"] if evidence else None,
    }, rows


def china_trade_structure(db, *, period=None, classification_code=None, months=12, flow_code="X",
                          scope_code=None, hs_level=None, limit=6):
    leaf = scope_code is not None and len(scope_code) == 6
    expected = 2 if not scope_code else min(6, len(scope_code) + 2)
    level = hs_level or expected
    if scope_code and level != expected:
        raise ValueError("商品范围与展示的 HS 层级不匹配。")

    period, edition = _choose_window(db, period, classification_code, flow_code)
    periods = _periods_ending(period, months) if period and edition else []
    scope = scope_code or TOTAL
    products = tuple(dict.fromkeys((TOTAL, scope)))
    plans = {plan[0]: plan for plan in _month_plans(db, edition, periods[0], periods[-1])} if periods else {}
    names, scores = {}, defaultdict(float)
    items, amounts = [], []
    for month in periods:
        if month in plans:
            fact = _month_scopes(db, edition, month, month, products, None if leaf else level,
                                 scope_code or "", (0,), flow_code=flow_code, plans=(plans[month],),
                                 cache=leaf or level < 6 or scope_code is not None)[month]
        else:
            fact = _unavailable()
        summary, rows = _structure_month(fact, month, scope, products, leaf)
        items.append(summary)
        amounts.append({code: value for code, _, value in rows})
        for code, label, value in rows:
            names[code] = label
            if value is not None:
                scores[code] += value
    top = sorted(scores, key=lambda code: (-scores[code], code))[:limit]
    selected = set(top)
    other_exists, residual_exists = False, False
    for summary, values in zip(items, amounts):
        total = summary["total_usd"]
        if total is None:
            summary["values_usd"] = {}
            continue
        other = fsum(value for code, value in values.items() if value is not None and code not in selected)
        residual = max(0, total - fsum(value for value in values.values() if value is not None))
        other_exists |= other > 0
        residual_exists |= residual > 0
        summary["values_usd"] = {code: values.get(code) for code in top}
        summary["values_usd"]["other"] = other
        summary["values_usd"]["unallocated"] = residual
    series = [{"key": code, "name": names[code], "kind": "product"} for code in top]
    if other_exists:
        series.append({"key": "other", "name": "其他已列商品", "kind": "other"})
    if residual_exists:
        series.append({"key": "unallocated", "name": "未分列金额", "kind": "unallocated"})
    for row in items:
        row["values_usd"] = {item["key"]: row["values_usd"].get(item["key"]) for item in series}
    return {**_source(flow_code), "period_from": periods[0] if periods else None, "period_to": period,
            "classification_code": edition, "scope_code": scope_code, "hs_level": level,
            "months": months, "verified_months": sum(row["status"] == "verified" for row in items),
            "series": series, "items": items}
