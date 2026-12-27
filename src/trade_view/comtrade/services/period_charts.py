"""Concentration and seasonality for China's reported monthly trade."""

from math import fsum

from trade_view.comtrade.services.export_profile import (
    TOTAL, _amount, _choose_window, _monthly_mix, _month_scopes, _periods_ending, _rank, _source, _unavailable,
    _year_earlier,
)


def _country_period(mix, period, limit):
    evidence = mix["denominator"]
    world = _amount(evidence)
    status, reason = mix["coverage"]["status"], mix["coverage"]["reason"]
    if status == "verified":
        if not mix["coherent"] or mix["overlap_conflict"]:
            status, reason = "inconsistent", "伙伴分项或本范围合计存在冲突。"
        elif world is None:
            status, reason = "missing_total", "该月缺少已报全球合计。"
        elif world == 0:
            status, reason = "zero_total", "该月全球合计为零，无法计算占比。"

    ranked = _rank(row for row in mix["rows"] if (row["observed_value_usd"] or 0) > 0)
    listed = fsum(row["observed_value_usd"] for row in ranked)
    residual = world - listed if status == "verified" else None
    rankings = []
    for index, row in enumerate(ranked[:limit], start=1):
        value = row["observed_value_usd"]
        rankings.append({"rank": index, "partner_code": row["key"], "partner_name": row["name"], "observed_value_usd": value,
                         "share_pct": 100 * value / world if status == "verified" else None,
                         "file_id": row["file_id"], "task_id": row["task_id"]})

    measures = {}
    for n in (3, 5):
        minimum = exact = None
        if status == "verified":
            minimum = 100 * fsum(row["observed_value_usd"] for row in ranked[:n]) / world
            # Unallocated trade could change the top-N amount or membership.
            if residual == 0:
                exact = minimum
        measures[f"top{n}"] = {"share_pct": exact, "lower_bound_pct": minimum}

    return {"period": period, "status": status, "reason": reason,
            "world_usd": world if status in ("verified", "zero_total") else None,
            "observed_world_usd": world, "listed_usd": listed if ranked or status == "verified" else None,
            "unallocated_usd": residual, "partner_count": len(ranked), **measures, "partners": rankings,
            "file_id": evidence["file_id"] if evidence else None, "task_id": evidence["task_id"] if evidence else None}


def china_trade_concentration(db, *, period=None, classification_code=None, cmd_code=None,
                              flow_code="X", months=12, limit=10):
    period, edition = _choose_window(db, period, classification_code, flow_code)
    periods = _periods_ending(period, months) if period and edition else []
    scope = cmd_code or TOTAL
    products = tuple(dict.fromkeys((TOTAL, scope)))
    facts = (_month_scopes(db, edition, periods[0], period, products, flow_code=flow_code) if periods else {})
    items = [_country_period(_monthly_mix(facts.get(month) or _unavailable(), products, scope, False, "country", month),
                             month, limit) for month in periods]
    return {**_source(flow_code), "period_from": periods[0] if periods else None, "period_to": period,
            "classification_code": edition, "cmd_code": scope, "months": months, "items": items}


def _season_month(fact, period, scope, partner):
    values = fact["values"]
    record = values.get((scope, partner))
    observed = _amount(record)
    status, reason = fact["coverage"]["status"], fact["coverage"]["reason"]
    if status == "verified":
        world = _amount(values.get((scope, 0)))
        national = _amount(values.get((TOTAL, 0)))
        if observed is None:
            status, reason = "missing_amount", "已核验数据中缺少所选范围的金额。"
        elif (world is not None and observed > world) or (national is not None and max(observed, world or 0) > national):
            status, reason = "inconsistent", "所选范围的金额超过上级全球合计。"
    return {"period": period, "status": status, "reason": reason,
            "value_usd": observed if status == "verified" else None, "observed_value_usd": observed,
            "file_id": record["file_id"] if record else None, "task_id": record["task_id"] if record else None}


def china_trade_seasonality(db, *, period=None, classification_code=None, cmd_code=None,
                            partner_code=0, flow_code="X", years=3):
    period, edition = _choose_window(db, period, classification_code, flow_code)
    scope = cmd_code or TOTAL
    products = tuple(dict.fromkeys((TOTAL, scope)))
    items = []
    start = None
    if period and edition:
        first_year = int(period[:4]) - years + 1
        start = f"{first_year:04d}01"
        baseline_start = f"{first_year - 1:04d}01"
        periods = _periods_ending(period, years * 12 + int(period[4:]))
        facts = _month_scopes(db, edition, baseline_start, period, products, partners=tuple(sorted({0, partner_code})),
                              flow_code=flow_code)
        # Only months up to the selected cutoff are returned. Read one prior
        # calendar year as well so the oldest displayed row still supports YoY.
        records = {month: _season_month(facts.get(month) or _unavailable(), month, scope, partner_code)
                   for month in periods}
        for month in periods:
            if month < start:
                continue
            row, previous = records[month], records[_year_earlier(month)]
            value, prior = row["value_usd"], previous["value_usd"]
            change, yoy_status = None, "current_unavailable"
            if value is not None:
                if prior is None:
                    yoy_status = "baseline_unavailable"
                elif prior == 0:
                    yoy_status = "zero_baseline"
                else:
                    change, yoy_status = 100 * (value - prior) / prior, "verified"
            items.append({**row, "baseline": previous, "yoy_pct": change, "yoy_status": yoy_status})
    return {**_source(flow_code), "period_from": start, "period_to": period, "years": years,
            "classification_code": edition, "cmd_code": scope, "partner_code": partner_code, "items": items}
