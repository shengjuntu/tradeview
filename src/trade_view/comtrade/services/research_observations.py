"""Normalize one monthly Comtrade observation from the verified local ledger."""

import hashlib
import json
from math import isfinite
import re

from trade_view.comtrade.services.analysis_facts import iter_monthly_facts
from trade_view.comtrade.services.trade_analysis import _check_reported_totals

SOURCE = "un_comtrade"
TRADE_VALUE_REPORTERS = (156,)
METRICS = ("trade_value", "import_share")
_HASH = re.compile(r"[0-9a-fA-F]{64}\Z")
_LOCAL_STATUS = {"not_collected": "missing", "missing_file": "missing", "incomplete": "partial"}


def _quantity(row):
    value, unit = row.get("quantity"), row.get("quantity_unit")
    if isinstance(value, bool) or not isinstance(unit, str) or unit.strip().lower() in ("", "n/a"):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if isfinite(value) and value >= 0:
        return {"value": value, "unit": unit.strip()}
    return None


def monthly_observation(db, query):
    is_share = query["metric"] == "import_share"
    fact = next(iter_monthly_facts(
        db, classification_code=query["classification_code"], cmd_code=query["cmd_code"],
        period_from=query["period"], period_to=query["period"], reporter_code=query["reporter_code"],
        flow_code=query["flow_code"], partner_codes=None if is_share else [query["partner_code"]],
        include_evidence=True, include_quantity=not is_share,
    ), None)
    coverage = {"publication": "unknown", "local": "missing", "record": "unknown",
                "reason": "本地发布目录缺少所查询的报告地区和月份，无法确认上游发布状态。"}
    evidence = {"provider": "UN Comtrade", "files": [], "published_at": None, "revision": None}
    result = {"query": query, "coverage": coverage, "value": None, "unit": "percent" if is_share else "USD",
              "quantity": None, "components": None, "evidence": evidence}
    if fact is None:
        return result

    coverage.update(publication="published", local=_LOCAL_STATUS.get(fact["status"], "unknown"), reason=fact["reason"])
    evidence["published_at"] = fact.get("published_at")
    if fact["status"] != "verified":
        return result

    partner = fact["partners"].get(query["partner_code"])
    world = fact["partners"].get(0) if is_share else None
    required = (partner, world) if is_share else (partner,)
    coverage.update(local="verified", record="absent" if any(row is None for row in required) else "present")
    file_ids = {row["file_id"] for row in required if row is not None}
    files = sorted(fact["coverage_files"], key=lambda file: file["file_id"])
    for file in files:
        if not _HASH.fullmatch(file["sha256"] or ""):
            file["sha256"] = None
    evidence["files"] = [file for file in files if file["file_id"] in file_ids]
    if coverage["record"] == "absent":
        coverage["reason"] = "已核验完整范围，未找到精确记录。" if not is_share else "缺少来源国或世界合计的精确记录。"
    elif partner["primary_value"] is None:
        coverage["reason"] = "精确行存在，金额未提供或无法确认。"
    elif not is_share:
        result.update(value=partner["primary_value"], quantity=_quantity(partner))
    else:
        amount, denominator = partner["primary_value"], world["primary_value"]
        if denominator is None or denominator <= 0 or amount > denominator or not _check_reported_totals(fact):
            coverage["reason"] = "世界合计缺失、为零或与来源国金额不一致，无法核对份额。"
        else:
            result.update(value=amount / denominator * 100,
                          components={"partner_usd": amount, "world_usd": denominator})
    # Absence is a claim about the whole checked scope. Its digest includes the
    # relevant leaves without shipping all file ids in the public response.
    attribution_files = files if coverage["record"] == "absent" else evidence["files"]
    revision_inputs = [fact["dataset_code"], attribution_files, result]
    evidence["revision"] = hashlib.sha256(json.dumps(revision_inputs, sort_keys=True).encode()).hexdigest()
    return result
