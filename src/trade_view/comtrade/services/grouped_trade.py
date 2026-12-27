"""Group exact-code, edition-specific trade values over a declared local reporting sample."""
from collections import Counter

from .analysis_facts import iter_monthly_facts
from .trade_analysis import INDIVIDUAL_PARTNERS, INDIVIDUAL_REPORTERS


MAX_MONTHS = 36
EVIDENCE_LIMIT = 8


def _months(start, end):
    indexes = [int(m[:4]) * 12 + int(m[4:]) - 1 for m in (start, end)]
    length = indexes[1] - indexes[0] + 1
    if not 1 <= length <= MAX_MONTHS:
        raise ValueError(f"请选择先后有序且不超过 {MAX_MONTHS} 个月的区间。")
    return [f"{i // 12:04d}{i % 12 + 1:02d}" for i in range(indexes[0], indexes[1] + 1)]


def grouped_trade(db, *, hs_code, hs_version, period_from, period_to, flow_code="M",
                  group_by="period", reporter_code=None, partner_code=None, page=1, page_size=50):
    periods = _months(period_from, period_to)
    if reporter_code is not None and reporter_code not in INDIVIDUAL_REPORTERS:
        raise ValueError("请选择参考表中的单一报告国或关税区。")
    if partner_code not in (None, 0) and partner_code not in INDIVIDUAL_PARTNERS:
        raise ValueError("请选择单一伙伴国、关税区或 World（0）。")
    filters = dict(hs_code=hs_code, hs_version=hs_version, period_from=period_from,
                   period_to=period_to, flow_code=flow_code, reporter_code=reporter_code,
                   partner_code=partner_code, group_by=group_by)
    # Reading all suppliers is necessary only for an unfiltered partner breakdown.
    wanted_partner = partner_code if group_by == "partner" else (partner_code or 0)
    facts = iter_monthly_facts(db, classification_code=hs_version, cmd_code=hs_code, period_from=period_from,
                               period_to=period_to, reporter_code=reporter_code, flow_code=flow_code,
                               partner_codes=(wanted_partner,) if wanted_partner is not None else None)
    excluded_reporters, excluded_partners = set(), set()
    reporters = {} if reporter_code is None else {reporter_code: str(reporter_code)}
    catalogue_cells = 0
    verified_reporters, verified_periods = Counter(), Counter()
    reasons = Counter()
    buckets = {}
    if group_by == "period":
        labels = {p: p for p in periods}
    elif group_by == "reporter":
        labels = reporters
    else:
        labels = {partner_code: str(partner_code)} if partner_code is not None else {}
    # Explicit partner 0 returns only the World total. With no partner filter,
    # time/reporter totals use World exclusively; partner groups keep separate series.
    world_only = partner_code is None and group_by != "partner"
    for r in facts:
        rc, period = r["reporter_code"], r["period"]
        if rc not in INDIVIDUAL_REPORTERS:
            excluded_reporters.add(rc)
            continue
        reporters[rc] = r["reporter_desc"] or str(rc)
        catalogue_cells += 1
        if r["status"] != "verified":
            reasons[r["status"]] += 1
            continue
        verified_reporters[rc] += 1
        verified_periods[period] += 1
        for pc, observation in r["partners"].items():
            if pc != 0 and pc not in INDIVIDUAL_PARTNERS:
                excluded_partners.add(pc)
                continue
            if partner_code is not None and pc != partner_code:
                continue
            if partner_code is None and ((world_only and pc != 0) or (not world_only and pc == 0)):
                continue
            key = period if group_by == "period" else rc if group_by == "reporter" else pc
            if group_by == "partner":
                labels[key] = observation["partner_desc"] or ("World" if pc == 0 else str(pc))
            if observation["primary_value"] is None:
                continue
            if key not in buckets:
                buckets[key] = {"count": 0, "sum": 0.0, "evidence": []}
            b = buckets[key]
            b["count"] += 1
            b["sum"] += observation["primary_value"]
            if len(b["evidence"]) < EVIDENCE_LIMIT:
                b["evidence"].append({"reporter_code": rc, "period": period, "partner_code": pc,
                                      "file_id": observation["file_id"], "task_id": observation["task_id"]})

    full_cells = len(periods) * len(reporters)
    verified = sum(verified_reporters.values())
    items = []
    for key, label in labels.items():
        required, checked = full_cells, verified
        if group_by == "period":
            required, checked = len(reporters), verified_periods[key]
        elif group_by == "reporter":
            required, checked = len(periods), verified_reporters[key]
        b = buckets.get(key, {})
        observed = b.get("count", 0)
        complete = required > 0 and observed == required
        items.append({"key": key, "label": label, "status": "complete" if complete else "partial" if observed else "unavailable",
                      "value_usd": b.get("sum") if complete else None, "observed_value_usd": b.get("sum"),
                      "expected_reporter_months": required, "verified_reporter_months": checked,
                      "observed_reporter_months": observed, "evidence_sample": b.get("evidence", [])})
    if group_by == "period":
        items.sort(key=lambda row: row["key"])
    else:
        # Keep subtotals out of the ranking of comparable totals.
        items.sort(key=lambda row: (row["status"] != "complete", row["observed_value_usd"] is None,
                                    -(row["observed_value_usd"] or 0), row["key"]))
    offset = (page - 1) * page_size
    return {
        "filters": filters, "unit": "USD", "page": page, "page_size": page_size, "total": len(items),
        "items": items[offset:offset + page_size],
        "coverage": {"periods": periods, "reporter_count": len(reporters), "reporter_codes": sorted(reporters),
                     "expected_reporter_months": full_cells, "catalog_reporter_months": catalogue_cells,
                     "verified_reporter_months": verified, "missing_catalog_reporter_months": full_cells - catalogue_cells,
                     "unverified_by_status": dict(reasons), "excluded_reporter_codes": sorted(excluded_reporters),
                     "excluded_partner_codes_seen": sorted(excluded_partners)},
        "source": {"dataset": "UN Comtrade", "storage": "local_verified_parquet", "frequency": "monthly",
                   "sample": "指定报告方，或所选版本和区间在本地目录出现的单一国家与关税区；伙伴排名采用同一参考口径。覆盖仅相对于该样本。",
                   "measure": "单一 HS 版本、精确编码与流向的 primaryValue 名义美元。",
                   "partial": "value_usd 仅返回样本完整合计；observed_value_usd 为已观察小计。未报告及缺值均保留为空。",
                   "evidence_limit_per_group": EVIDENCE_LIMIT},
    }
