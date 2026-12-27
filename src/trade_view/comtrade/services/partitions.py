"""Disjoint API query scopes for a capped monthly HS dataset."""

import json

from sqlalchemy import select

from trade_view.comtrade.db.models import Availability
from trade_view.comtrade.core.config import settings
from trade_view.comtrade.services.hs_reference import VALID_VERSIONS, load_reference


FLOW_CODES = ("M", "X", "RX", "RM", "MIP", "XIP", "MOP", "XOP", "MIF", "XIF", "DX", "FM")
LEVELS = {"AG2": 2, "AG4": 4, "AG6": 6}
MAX_COMMODITIES = 10


def _edition(db, task, rows):
    if task.classification_code in VALID_VERSIONS:
        return task.classification_code
    available = db.scalar(select(Availability).where(Availability.dataset_code == task.availability_dataset_code))
    if available:
        if available.classification_code in VALID_VERSIONS:
            return available.classification_code
        try:
            raw = json.loads(available.raw_json).get("classificationCode")
        except (TypeError, ValueError, AttributeError):
            raw = None
        if raw in VALID_VERSIONS:
            return raw
    editions = {r.get("classificationCode") for r in rows}
    if len(editions) == 1 and (edition := editions.pop()) in VALID_VERSIONS:
        return edition
    raise ValueError("无法确定本数据集的 HS 修订版，不能安全拆分商品。")


def _batches(codes):
    return [",".join(codes[i:i + MAX_COMMODITIES]) for i in range(0, len(codes), MAX_COMMODITIES)]


def child_scopes(db, task, rows=()):
    """Return (flow, commodity) pairs. Exact codes never imply their descendants."""
    if not task.flow_code:
        return [(flow, task.cmd_code) for flow in FLOW_CODES]

    cmd = task.cmd_code
    if cmd and "," in cmd:
        codes = cmd.split(",")
        middle = len(codes) // 2
        return [(task.flow_code, ",".join(part)) for part in (codes[:middle], codes[middle:])]

    if cmd and cmd not in LEVELS:
        raise ValueError(f"单一流向、商品 {cmd} 的结果仍达到上限。请提高 maxRecords 或进一步限制查询范围。")

    edition = _edition(db, task, rows)
    all_codes = sorted({code for code, _ in load_reference(edition, settings.data_dir / "reference")})
    if cmd:
        codes = [code for code in all_codes if code.isdigit() and len(code) == LEVELS[cmd]]
        if not codes:
            raise ValueError(f"修订版 {edition} 的商品目录缺少 {cmd}，无法核验拆分范围。")
        scopes = _batches(codes)
    else:
        # AGn is the upstream's exact digit-level selector, not a chapter prefix.
        # If a revision lists exceptional codes, use only explicit code batches:
        # their AGn membership cannot be inferred safely from a nonnumeric ID.
        standard = all(code == "TOTAL" or (code.isdigit() and len(code) in (2, 4, 6)) for code in all_codes)
        if standard:
            scopes = ["TOTAL", *(name for name, n in LEVELS.items()
                                  if any(code.isdigit() and len(code) == n for code in all_codes))]
        else:
            scopes = _batches(sorted({"TOTAL", *all_codes}))
    return [(task.flow_code, code) for code in scopes]


def includes_commodity(selector, code):
    if selector in LEVELS:
        return code.isascii() and code.isdigit() and len(code) == LEVELS[selector]
    return code in selector.split(",")
