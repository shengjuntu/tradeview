"""China-reported HS product × partner trade comparison."""

from collections import defaultdict
from math import fsum

from trade_view.comtrade.services.export_profile import (
    CHINA, TOTAL, _month_plans, _month_scopes, _monthly_mix, _periods_ending, _sum_amounts, _year_earlier,
)
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS
from trade_view.comtrade.services.trade_balance import _comparison_window


FLOWS = ("M", "X")


def _product_snapshots(fact, period, grouping):
    national = fact["values"].get((TOTAL, 0))
    products = defaultdict(dict)
    for (code, partner), value in fact["values"].items():
        if code != TOTAL and (partner == 0 or partner in INDIVIDUAL_PARTNERS):
            products[code][(code, partner)] = value
    for code, values in products.items():
        name = next((value["description"] for value in values.values() if value["description"]), code)
        if national:
            values[(TOTAL, 0)] = national
        snapshot = _monthly_mix({"values": values, "coverage": fact["coverage"]},
                                (TOTAL, code), code, False, grouping, period)
        yield code, name, snapshot


def _rank_axes(db, edition, plans, current, cmd_code, grouping, limit):
    prefix = cmd_code or ""
    level = len(prefix) + 2 if len(prefix) < 6 else None
    exact = (TOTAL, prefix) if len(prefix) == 6 else (TOTAL,)
    products, partners = defaultdict(float), defaultdict(float)
    product_names, partner_names = {}, {}
    for plan in plans:
        month = plan[0]
        if month not in current:
            continue
        for flow in FLOWS:
            fact = _month_scopes(db, edition, month, month, exact, level, prefix, flow_code=flow,
                                 plans=(plan,), cache=False)[month]
            for code, name, snapshot in _product_snapshots(fact, month, grouping):
                for row in snapshot["rows"]:
                    amount = row["observed_value_usd"]
                    if amount is None:
                        continue
                    products[code] += amount
                    partners[row["key"]] += amount
                    product_names[code] = name
                    partner_names[row["key"]] = row["name"]
    row_codes = sorted(products, key=lambda key: (-products[key], key))[:limit]
    col_keys = sorted(partners, key=lambda key: (-partners[key], isinstance(key, str), key))[:limit]
    rows = [{"code": code, "name": product_names[code], "observed_trade_usd": products[code]} for code in row_codes]
    columns = [{"key": key, "name": partner_names[key], "observed_trade_usd": partners[key]} for key in col_keys]
    return rows, columns


def _points(db, edition, plans, codes, selected, grouping):
    result = {}
    for flow in FLOWS:
        for plan in plans:
            month = plan[0]
            fact = _month_scopes(db, edition, month, month, (TOTAL, *codes), flow_code=flow, plans=(plan,))[month]
            for code, _, snapshot in _product_snapshots(fact, month, grouping):
                members = snapshot["members"]
                verified = snapshot["coherent"] and not snapshot["overlap_conflict"]
                for row in snapshot["rows"]:
                    key = row["key"]
                    if key in selected:
                        scope = tuple(sorted(item["key"] for item in members.get(key, ())))
                        result[(month, flow, code, key)] = (
                            row["value_usd"] if verified else None, row["observed_value_usd"], scope,
                        )
    return result


def _cell(points, code, key, current, baseline):
    missing = (None, None, ())
    periods = [[(points.get((month, "M", code, key), missing), points.get((month, "X", code, key), missing))
              for month in period] for period in (current, baseline)]
    now, before = periods

    def completed(period):
        return sum(imports[0] is not None and exports[0] is not None and imports[2] == exports[2]
                   for imports, exports in period)

    current_count, baseline_count = completed(now), completed(before)
    consistent_members = all(inbound[2] == prior_in[2] for (inbound, _), (prior_in, _) in zip(now, before))
    current_trade, balance, delta = None, None, None
    if current_count == len(current):
        current_trade = fsum(imports[0] + exports[0] for imports, exports in now)
        balance = fsum(exports[0] - imports[0] for imports, exports in now)
        if baseline_count == len(baseline) and consistent_members:
            delta = current_trade - fsum(imports[0] + exports[0] for imports, exports in before)
    membership_changed = current_count == len(current) and baseline_count == len(baseline) and not consistent_members
    return {"product_code": code, "partner_key": key, "trade_usd": current_trade, "delta_usd": delta,
            "balance_usd": balance, "covered_current": current_count, "covered_baseline": baseline_count,
            "delta_reason": "member_mismatch" if membership_changed else "coverage" if delta is None else None,
            "observed_imports_usd": _sum_amounts(imports[1] for imports, _ in now),
            "observed_exports_usd": _sum_amounts(exports[1] for _, exports in now)}


def china_trade_matrix(db, *, period=None, classification_code=None, months=1, cmd_code=None,
                       destination_grouping="country", limit=12):
    period, edition = _comparison_window(db, period, classification_code)
    current = _periods_ending(period, months) if period and edition else []
    baseline = [_year_earlier(month) for month in current]
    rows, columns, cells = [], [], []
    if current:
        periods = set(current + baseline)
        plans = [plan for plan in _month_plans(db, edition, baseline[0], current[-1]) if plan[0] in periods]
        rows, columns = _rank_axes(db, edition, plans, set(current), cmd_code, destination_grouping, limit)
        if rows and columns:
            points = _points(db, edition, plans, [row["code"] for row in rows],
                             {column["key"] for column in columns}, destination_grouping)
            cells = [_cell(points, row["code"], col["key"], current, baseline) for row in rows for col in columns]
    return {"dataset": "UN Comtrade", "reporter_code": CHINA, "currency": "USD", "cmd_code": cmd_code,
            "classification_code": edition, "destination_grouping": destination_grouping, "months": months,
            "window": {"current_from": current[0] if current else None, "current_to": period,
                       "base_from": baseline[0] if baseline else None, "base_to": baseline[-1] if baseline else None},
            "products": rows, "partners": columns, "cells": cells}
