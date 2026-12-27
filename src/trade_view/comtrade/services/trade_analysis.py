"""Comparable monthly import markets, supply shares and evidence from local Comtrade data."""
from collections import defaultdict
from heapq import merge
from itertools import groupby
from operator import itemgetter
from math import fsum, isfinite

from sqlalchemy import and_, func, or_, select

from trade_view.comtrade.db.models import Availability, CollectionTask
from trade_view.comtrade.services.analysis_facts import iter_monthly_facts

# UN Comtrade reference/partnerAreas.json and reference/Reporters.json (2026-12-01).
# Keep source codes of named, non-group countries/customs areas, including historical
# entities. Unspecified/special flows stay in the residual. 840 is also accepted as
# a reporter in older imported ledgers; it is never mapped to US customs area 842.
INDIVIDUAL_PARTNERS = frozenset({
    4, 8, 10, 12, 16, 20, 24, 28, 31, 32, 36, 40, 44, 48, 50, 51, 52, 56, 58, 60, 64, 68, 70, 72, 74,
    76, 80, 84, 86, 90, 92, 96, 100, 104, 108, 112, 116, 120, 124, 132, 136, 140, 144, 148, 152, 156,
    158, 162, 166, 170, 174, 175, 178, 180, 184, 188, 191, 192, 196, 200, 203, 204, 208, 212, 214, 218,
    222, 226, 230, 231, 232, 233, 234, 238, 239, 242, 246, 248, 250, 251, 254, 258, 260, 262, 266, 268,
    270, 275, 276, 278, 280, 288, 292, 296, 300, 304, 308, 312, 316, 320, 324, 328, 332, 334, 336, 340,
    344, 348, 352, 356, 360, 364, 368, 372, 376, 380, 384, 388, 392, 398, 400, 404, 408, 410, 412, 414,
    417, 418, 422, 426, 428, 430, 434, 438, 440, 442, 446, 450, 454, 458, 462, 466, 470, 474, 478, 480,
    484, 488, 496, 498, 499, 500, 504, 508, 512, 516, 520, 524, 528, 530, 531, 532, 533, 534, 535, 536,
    540, 548, 554, 558, 562, 566, 570, 574, 578, 579, 580, 581, 582, 583, 584, 585, 586, 588, 590, 591,
    592, 598, 600, 604, 608, 612, 616, 620, 624, 626, 630, 634, 638, 642, 643, 646, 652, 654, 658, 659,
    660, 662, 663, 666, 670, 674, 678, 682, 686, 688, 690, 694, 699, 702, 703, 704, 705, 706, 710, 716,
    720, 724, 728, 729, 732, 736, 740, 744, 748, 752, 756, 757, 760, 762, 764, 768, 772, 776, 780, 784,
    788, 792, 795, 796, 798, 800, 804, 807, 810, 818, 826, 831, 832, 833, 834, 840, 841, 842, 849, 850,
    854, 858, 860, 862, 866, 868, 872, 876, 882, 886, 887, 890, 891, 894,
})
INDIVIDUAL_REPORTERS = INDIVIDUAL_PARTNERS - {
    10, 16, 74, 80, 86, 158, 162, 166, 239, 248, 250, 260, 316, 334, 412, 438, 488, 536, 574, 578, 581,
    612, 630, 663, 732, 744, 756, 831, 832, 833, 849, 872,
}


def _month_number(period):
    return int(period[:4]) * 12 + int(period[4:]) - 1


def _month_name(number):
    year, month = divmod(number, 12)
    return f"{year:04d}{month + 1:02d}"


def _months(stop, length):
    return [_month_name(i) for i in range(stop - length + 1, stop + 1)]


def _completed_reporter_months(db, version, reporters):
    task = CollectionTask
    released = select(Availability.reporter_code, Availability.period).where(
        Availability.classification_code == version, Availability.reporter_code.in_(reporters))
    whole = [or_(col.is_(None), col == "") for col in (task.flow_code, task.partner_code, task.cmd_code)]
    completed = (released.join(task, task.availability_dataset_code == Availability.dataset_code)
                 .where(task.parent_id.is_(None), *whole, task.returned_records == Availability.total_records,
                        or_(and_(task.status == "completed", task.returned_records > 0),
                            and_(task.status == "empty", task.returned_records == 0))).distinct())
    return db.execute(completed)


def _default_end(db, version, months):
    """Choose a shared reporting cutoff from the local catalogue without opening data files."""
    observed = defaultdict(set)
    for reporter, period in _completed_reporter_months(db, version, INDIVIDUAL_REPORTERS):
        observed[_month_number(period)].add(reporter)
    if not observed:
        return db.scalar(select(func.max(Availability.period)).where(Availability.classification_code == version, Availability.reporter_code.in_(INDIVIDUAL_REPORTERS)))
    latest = max(observed)
    # Within the last twelve locally verified endpoints, prefer the largest common
    # reporter sample. Actual eligibility for the product is checked when reading facts.
    def score(end):
        current = range(end - months + 1, end + 1)
        reporters = set(observed[end])
        for month in current:
            reporters.intersection_update(observed.get(month, ()), observed.get(month - 12, ()))
        return len(reporters), end

    candidates = [end for end in observed if end > latest - 12]
    return _month_name(max(candidates, key=score))


def _value(fact, partner):
    if fact is None or fact["status"] != "verified":
        return None
    return fact["partners"].get(partner, {}).get("primary_value")


def _total(months, facts, partner):
    values = [_value(facts.get(month), partner) for month in months]
    count = sum(v is not None for v in values)
    return (fsum(values) if values and count == len(values) else None), count


def _difference(current, base):
    return current - base if current is not None and base is not None else None


def _share(value, world):
    if value is None or world is None or world <= 0 or value < 0 or value > world:
        return None
    return value / world * 100


def _period_comparison(facts, base, current, partner):
    before, count_before = _total(base, facts, partner)
    now, count_now = _total(current, facts, partner)
    return {"base_usd": before, "current_usd": now, "delta_usd": _difference(now, before),
            "covered_base": count_before, "covered_current": count_now}


def _consistent(facts, months):
    return all(facts.get(month, {}).get("consistent", True) for month in months)


def _check_reported_totals(row):
    partners = row["partners"]
    world = partners.get(0, {}).get("primary_value")
    if world is None:
        return True
    individual = [item["primary_value"] for code, item in partners.items()
                  if code in INDIVIDUAL_PARTNERS and item["primary_value"] is not None]
    # Allow only insignificant currency rounding; do not normalize contradictory data.
    return fsum(individual) <= world + max(.01, world * 1e-10)


def _market(reporter, facts, base, current, benchmark):
    world = _period_comparison(facts, base, current, 0)
    partner = _period_comparison(facts, base, current, benchmark)
    s0 = _share(partner["base_usd"], world["base_usd"]) if _consistent(facts, base) else None
    s1 = _share(partner["current_usd"], world["current_usd"]) if _consistent(facts, current) else None
    latest = next((p for p in reversed(base + current) if _value(facts.get(p), 0) is not None), None)
    reporter_desc = next((row["reporter_desc"] for row in reversed(facts.values()) if row["reporter_desc"]), str(reporter))
    return {
        "reporter_code": reporter, "reporter_desc": reporter_desc, **world,
        "growth_pct": world["delta_usd"] / world["base_usd"] * 100 if world["base_usd"] and world["delta_usd"] is not None else None,
        "partner_current_usd": partner["current_usd"], "partner_base_usd": partner["base_usd"],
        "partner_covered_current": partner["covered_current"], "partner_covered_base": partner["covered_base"],
        "share_pct": s1, "base_share_pct": s0, "share_change_pp": _difference(s1, s0),
        "comparable": bool(base and current and world["delta_usd"] is not None),
        "latest_observed_period": latest, "latest_observed_usd": _value(facts.get(latest), 0),
    }


def _month_row(period, fact, benchmark):
    reason = fact.get("reason") if fact else "本地目录中没有该报告国的该月记录。"
    files = fact["partners"] if fact and fact["status"] == "verified" else {}
    world, partner = files.get(0, {}), files.get(benchmark, {})
    total, value = world.get("primary_value"), partner.get("primary_value")
    if fact and fact["status"] == "verified":
        if total is None:
            reason = "整月已核验，未观测到该商品的有效世界进口额。"
        elif value is None:
            reason = "世界进口额已观测，所选来源的进口额未知。"
        elif value > total or not fact["consistent"]:
            reason = "来源金额与世界合计矛盾，份额无法核对。"
    return {
        "period": period, "status": fact["status"] if fact else "no_catalog", "reason": reason,
        "world_usd": total, "partner_usd": value, "share_pct": _share(value, total) if fact and fact["consistent"] else None,
        "world_file_id": world.get("file_id"), "world_task_id": world.get("task_id"),
        "partner_file_id": partner.get("file_id"), "partner_task_id": partner.get("task_id"),
    }


def _suppliers(facts, base, current, market):
    observed = {}
    for p in base + current:
        fact = facts.get(p)
        if fact and fact["status"] == "verified":
            for code, row in fact["partners"].items():
                if code in INDIVIDUAL_PARTNERS:
                    observed[code] = row["partner_desc"] or str(code)
    suppliers = []
    current_ok, base_ok = _consistent(facts, current), _consistent(facts, base)
    for code, name in observed.items():
        amounts = _period_comparison(facts, base, current, code)
        now = _share(amounts["current_usd"], market["current_usd"]) if current_ok else None
        before = _share(amounts["base_usd"], market["base_usd"]) if base_ok else None
        suppliers.append({"partner_code": code, "partner_desc": name, **amounts, "share_pct": now,
                          "base_share_pct": before, "share_change_pp": _difference(now, before)})
    suppliers.sort(key=lambda r: (r["current_usd"] is None, -(r["current_usd"] or 0), r["partner_code"]))
    return suppliers


def _flow_available(world, values):
    values = [value for value in values if value is not None]
    return bool(world and world > 0 and values and fsum(values) <= world + max(0.01, world * 1e-10))


def analyze_trade(db, *, cmd_code, classification_code="H6", months=12, end_period=None, partner_code=156,
                  reporter_code=None, sort="delta_usd", comparable_only=False, page=1, page_size=50, include_scatter=False):
    """Shared implementation for list/detail queries; the REST route validates the bounds."""
    end = end_period or _default_end(db, classification_code, months)
    stop = _month_number(end) if end else None
    base = _months(stop - 12, months) if end else []
    current = _months(stop, months) if end else []
    # Merge the two independently bounded reads by reporter; calculate each market
    # before reading the next so a multi-country comparison does not retain every value.
    spans = []
    if end:
        spans = [(base[0], current[-1])] if months == 12 else [(base[0], base[-1]), (current[0], current[-1])]
    ordered = merge(*(iter_monthly_facts(db, classification_code=classification_code, cmd_code=cmd_code,
                                         period_from=start, period_to=finish, reporter_code=reporter_code)
                      for start, finish in spans), key=itemgetter("reporter_code", "period"))
    facts = {}
    items = []
    for code, reporter_rows in groupby(ordered, key=itemgetter("reporter_code")):
        if code not in INDIVIDUAL_REPORTERS:
            continue
        facts = {row["period"]: {**row, "consistent": _check_reported_totals(row)} for row in reporter_rows}
        if reporter_code is None:
            items.append(_market(code, facts, base, current, partner_code))
    window = {"end_period": end, "months": months, "current_from": current[0] if current else None,
              "current_to": end, "base_from": base[0] if base else None, "base_to": base[-1] if base else None}
    common = {"window": window, "cmd_code": cmd_code, "classification_code": classification_code,
              "partner_code": partner_code, "currency": "USD", "flow_code": "M"}
    if reporter_code is None:
        coverage = {"total_markets": len(items), "comparable_markets": sum(row["comparable"] for row in items)}
        if comparable_only:
            items = [row for row in items if row["comparable"]]
        items.sort(key=lambda row: (row[sort] is None, -(row[sort] or 0),
                                    row["current_usd"] is None, -(row["current_usd"] or 0),
                                    row["latest_observed_usd"] is None, -(row["latest_observed_usd"] or 0),
                                    row["reporter_code"]))
        if include_scatter:
            fields = ("reporter_code", "reporter_desc", "current_usd", "growth_pct", "share_pct")
            common["scatter"] = [{field: row[field] for field in fields} for row in items
                                 if row["growth_pct"] is not None and isfinite(row["growth_pct"])]
        offset = (page - 1) * page_size
        return {**common, "coverage": coverage, "items": items[offset:offset + page_size],
                "total": len(items), "page": page, "page_size": page_size}

    market = _market(reporter_code, facts, base, current, partner_code)
    trend = [_month_row(p, facts.get(p), partner_code) for p in base + current]
    suppliers = _suppliers(facts, base, current, market)
    latest = facts.get(market["latest_observed_period"], {})
    latest_suppliers = []
    for code, row in latest.get("partners", {}).items():
        if code in INDIVIDUAL_PARTNERS and row["primary_value"] is not None:
            latest_suppliers.append({"partner_code": code, "partner_desc": row["partner_desc"] or str(code),
                                     "current_usd": row["primary_value"],
                                     "share_pct": _share(row["primary_value"], market["latest_observed_usd"]) if latest["consistent"] else None,
                                     "file_id": row["file_id"], "task_id": row["task_id"]})
    latest_suppliers.sort(key=lambda row: (-row["current_usd"], row["partner_code"]))
    share0, share1 = market["base_share_pct"], market["share_pct"]
    computed = share0 is not None and share1 is not None
    effects = {
        "market_effect_usd": market["delta_usd"] * share0 / 100 if computed else None,
        "share_effect_usd": market["current_usd"] * (share1 - share0) / 100 if computed else None,
        "partner_delta_usd": _difference(market["partner_current_usd"], market["partner_base_usd"]),
    }
    return {**common, "market": market, "trend": trend, "suppliers": suppliers, "effects": effects,
            "latest_suppliers": latest_suppliers,
            "flow_available": _consistent(facts, current) and _flow_available(market["current_usd"], (s["current_usd"] for s in suppliers)),
            "latest_flow_available": _consistent(facts, [market["latest_observed_period"]]) and _flow_available(market["latest_observed_usd"], (s["current_usd"] for s in latest_suppliers))}
