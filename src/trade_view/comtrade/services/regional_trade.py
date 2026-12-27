"""Directed regional flows from the exporting reporters' verified monthly files."""

from collections import defaultdict
from functools import lru_cache
from math import fsum
from typing import Literal

from sqlalchemy import func, select

from trade_view.comtrade.db.models import Availability
from trade_view.comtrade.services.analysis_facts import iter_monthly_facts
from trade_view.comtrade.services.destination_groups import _bucket, disjoint_destinations, partner_candidates
from trade_view.comtrade.services.trade_analysis import (
    INDIVIDUAL_PARTNERS, INDIVIDUAL_REPORTERS, _completed_reporter_months, _month_number, _months,
)


Region = Literal["china", "us", "eu", "asean", "japan", "korea", "india", "australia"]
REGIONS = {
    "china": ("中国", 156), "us": ("美国", 842), "eu": ("欧盟", None), "asean": ("东盟", None),
    "japan": ("日本", 392), "korea": ("韩国", 410), "india": ("印度", 699), "australia": ("澳大利亚", 36),
}
DEFAULT_REGIONS = ("china", "us", "eu", "asean")


@lru_cache(maxsize=1024)
def _members(region, period):
    _, code = REGIONS[region]
    if code is not None:
        return frozenset({code})
    return frozenset(code for code in INDIVIDUAL_REPORTERS if _bucket(code, "bloc", period) == region)


def _default_end(db, edition, groups, months):
    reporters = set().union(*(_members(region, "999912") for region in groups))
    # The UK was part of the EU in historical reporting months.
    if "eu" in groups:
        reporters.update(_members("eu", "201912"))
    completed = defaultdict(set)
    for reporter, period in _completed_reporter_months(db, edition, reporters):
        completed[period].add(reporter)
    if not completed:
        return db.scalar(select(func.max(Availability.period)).where(
            Availability.classification_code == edition, Availability.reporter_code.in_(reporters)))
    recent = _months(_month_number(max(completed)), 12)

    def score(end):
        periods = _months(_month_number(end), months)
        covered = [(len(_members(g, m) & completed.get(m, set())), len(_members(g, m)))
                   for g in groups for m in periods]
        return sum(0 < n == size for n, size in covered), sum(n for n, _ in covered), end

    return max((end for end in recent if end in completed), key=score)


def _reporter_rows(fact):
    if not fact:
        return {}, "no_catalog", "本地目录没有该报告方在本月和版本的数据。"
    if fact["status"] != "verified":
        return {}, fact["status"], fact["reason"]
    partners = fact["partners"]
    rows, _, conflict = disjoint_destinations([
        {"key": code, "observed_value_usd": row["primary_value"]}
        for code, row in partners.items() if code in INDIVIDUAL_PARTNERS
    ])
    total = partners.get(0, {}).get("primary_value")
    if conflict or (total is not None and fsum(r["observed_value_usd"] or 0 for r in rows) > total):
        return {}, "inconsistent", "伙伴分项重叠或金额超过全球合计。"
    return {r["key"]: partners[r["key"]] for r in rows if r["observed_value_usd"] is not None}, "verified", None


def _reporter_flow(reporter, period, destination, checked):
    rows, status, reason = checked
    members = _members(destination, period)
    _, code = REGIONS[destination]
    observations = [row for key, row in rows.items() if key == code or
                    (code is None and _bucket(key, "bloc", period) == destination)]
    observed_pairs = sum(row["partner_code"] in members for row in observations)
    if not reason and observed_pairs < len(members):
        reason = "部分或全部伙伴无可用明细。"
    return {"reporter_code": reporter, "coverage_status": status, "reason": reason,
            "observed_pairs": observed_pairs, "expected_pairs": len(members),
            "observed_value_usd": fsum(r["primary_value"] for r in observations) if observations else None,
            "file_ids": sorted({r["file_id"] for r in observations})}


def _summarize(rows):
    observed_pairs = sum(r["observed_pairs"] for r in rows)
    expected_pairs = sum(r["expected_pairs"] for r in rows)
    amounts = [r["observed_value_usd"] for r in rows if r["observed_value_usd"] is not None]
    observed = fsum(amounts) if amounts else None
    exact = expected_pairs > 0 and observed_pairs == expected_pairs
    return {"coverage_status": "verified" if exact else "partial" if observed is not None else "unavailable",
            "value_usd": observed if exact else None, "observed_value_usd": observed,
            "observed_pairs": observed_pairs, "expected_pairs": expected_pairs}


def regional_trade(db, *, regions=DEFAULT_REGIONS, cmd_code="TOTAL", classification_code="H6",
                   months=1, end_period=None, origin=None, destination=None):
    groups = tuple(regions)
    if not 2 <= len(groups) <= len(REGIONS) or len(set(groups)) != len(groups) or any(g not in REGIONS for g in groups):
        raise ValueError("请选择 2 至 8 个不同的贸易区域。")
    if (origin or destination) and (origin not in groups or destination not in groups or origin == destination):
        raise ValueError("请选择两个不同且已纳入图表的起止区域。")
    coords = [(origin, destination)] if origin else [(a, b) for a in groups for b in groups if a != b]
    origins = (origin,) if origin else groups
    end = end_period or _default_end(db, classification_code, groups, months)
    periods = _months(_month_number(end), months) if end else []
    facts = {}
    if periods:
        reporters = set().union(*(_members(region, m) for region in origins for m in periods))
        partners = {0}
        for region in groups:
            _, code = REGIONS[region]
            partners.update(partner_candidates(code if code is not None else region, "bloc", periods, INDIVIDUAL_REPORTERS))
        facts = {(fact["reporter_code"], fact["period"]): _reporter_rows(fact)
                 for fact in iter_monthly_facts(db, classification_code=classification_code, cmd_code=cmd_code,
                                                period_from=periods[0], period_to=end, reporter_codes=reporters,
                                                flow_code="X", partner_codes=partners)}

    edges = []
    coverage = []
    reporters_by_group = {}
    for group in origins:
        reporter_months = [(r, m) for m in periods for r in sorted(_members(group, m))]
        checks = [(r, m, facts[(r, m)] if (r, m) in facts else _reporter_rows(None)) for r, m in reporter_months]
        reporters_by_group[group] = checks
        coverage.append({"key": group, "name": REGIONS[group][0], "expected_reporter_months": len(reporter_months),
                         "verified_reporter_months": sum(status == "verified" for _, _, (_, status, _) in checks)})
    for source, target in coords:
        by_month = defaultdict(list)
        for reporter, period, checked in reporters_by_group[source]:
            by_month[period].append(_reporter_flow(reporter, period, target, checked))
        edge = {"origin": source, "destination": target, **_summarize([r for m in periods for r in by_month[m]])}
        if origin:
            edge["by_month"] = [{"period": m, **_summarize(by_month[m]), "reporters": by_month[m]} for m in periods]
        edges.append(edge)
    return {"dataset": "UN Comtrade", "basis": "reporter_exports", "currency": "USD",
            "classification_code": classification_code, "cmd_code": cmd_code,
            "period_from": periods[0] if periods else None, "period_to": end, "months": months,
            "groups": [{"key": key, "name": REGIONS[key][0]} for key in groups], "coverage": coverage, "edges": edges}
