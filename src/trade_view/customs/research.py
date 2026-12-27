"""Supply customs observations through the shared research contract."""

from decimal import Decimal
from math import isfinite
from pathlib import Path

from .ledger import CustomsLedger
from .parser import Scope

SOURCE = "gacc"
REPORTER = 156
CURRENCIES = ("CNY", "USD")


def _number(value):
    if value is None:
        return None
    decimal = Decimal(value)
    if not decimal.is_finite() or decimal < 0:
        return None
    if decimal == decimal.to_integral_value():
        return int(decimal)
    result = float(decimal)
    return result if isfinite(result) else None


def monthly_observation(data_dir, query):
    scope = Scope(period=query["period"], flow_code=query["flow_code"],
                  classification_code=query["classification_code"], partner_code=query["partner_code"],
                  currency=query["currency"], hs_level=len(query["cmd_code"]))
    ledger = CustomsLedger(Path(data_dir) / "customs")
    revision, row, known_scope = ledger.observation(scope, query["cmd_code"])
    coverage = {"publication": "unknown", "local": "missing", "record": "unknown",
                "reason": "海关原表尚未导入该月份和统计范围，无法确认官方发布状态。"}
    evidence = {"provider": "中国海关总署", "published_at": None, "revision": None, "files": []}
    result = {"query": query, "coverage": coverage, "evidence": evidence,
              "unit": scope.currency, "value": None, "quantity": None, "components": None}
    if revision is None:
        if known_scope:
            coverage.update(local="partial", reason="已有同口径原表，所查询税号目前不在可核对覆盖范围内。")
        return result

    revision_id = revision["revision_id"]
    reference = {
        "file_id": revision_id, "task_id": revision_id, "sha256": revision["sha256"],
        "revision_id": revision_id, "scope_version": revision["scope_version"], "filename": revision["filename"],
        "sheet": revision["sheet"], "source_row": row["source_row"] if row is not None else None,
        "detail_path": f"/api/v1/customs/imports/{revision_id}",
        "download_path": f"/api/v1/customs/imports/{revision_id}/original",
    }
    evidence.update(revision=revision["fingerprint"], published_at=revision["published_at"],
                    imported_at=revision["imported_at"], source_url=revision["source_url"],
                    scope=revision["scope"], files=[reference])
    if revision["published_at"]:
        coverage["publication"] = "published"
    if not ledger.has_file(revision):
        coverage["reason"] = "海关导入记录存在，归档原表暂不可用。"
        return result
    scope_error = ledger.scope_error(revision)
    if scope_error:
        coverage.update(local="partial", reason=scope_error)
        return result
    if row is None:
        coverage.update(local="verified", record="absent", reason="已按原表申明范围核对，未发现该税号记录。")
        return result

    evidence["row"] = row
    amount = _number(row["amount"])
    quantity = _number(row["quantity"])
    coverage.update(local="verified", record="present",
                    reason="精确行存在，原表金额为空或无法确认。" if amount is None else None)
    result["value"] = amount
    if amount is not None and quantity is not None and row["quantity_unit"]:
        result["quantity"] = {"value": quantity, "unit": row["quantity_unit"]}
    return result
