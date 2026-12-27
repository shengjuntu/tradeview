"""Search the UN reference directory or the codes observed in local trade files."""
import os
from pathlib import Path
from typing import Literal

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request

from trade_view.comtrade.db.database import SessionLocal
from trade_view.comtrade.services.hs_reference import (
    ReferenceUnavailable, VALID_VERSIONS, load_reference,
)
from trade_view.comtrade.services.observations import query_observed_codes

router = APIRouter()

# These aliases are search shortcuts. Commodity descriptions come from the data source.
_PRODUCT_ALIASES = {
    "电动机": "8501", "电机": "8501", "马达": "8501",
    "滚动轴承": "8482", "轴承": "8482",
    "集成电路": "8542", "印刷电路板": "8534",
    "锂离子电池": "850760", "光伏组件": "85414",
    "咖啡": "0901", "铜": "74",
}


@router.get("/hs-catalog")
def hs_catalog(
    request: Request,
    mode: Literal["reference", "observed"] = "reference",
    q: str | None = Query(None, max_length=120),
    classification_code: str | None = Query(None, pattern=r"^[A-Za-z0-9]{1,12}$"),
    reporter_code: int | None = Query(None, ge=0, le=9999),
    partner_code: int | None = Query(None, ge=0, le=9999),
    flow_code: str | None = Query(None, pattern=r"^[A-Za-z0-9]{1,8}$"),
    period_from: str | None = Query(None, pattern=r"^[0-9]{4}(0[1-9]|1[0-2])$"),
    period_to: str | None = Query(None, pattern=r"^[0-9]{4}(0[1-9]|1[0-2])$"),
    page: int = Query(1, ge=1, le=1_000_000_000),
    page_size: int = Query(30, ge=1, le=200),
):
    keyword = (q or "").strip().casefold()
    keyword = _PRODUCT_ALIASES.get(keyword, keyword)
    version = classification_code.upper() if classification_code else None
    metadata = {
        "source": mode,
        "standard_versions": [{"code": code, "label": label} for code, label in VALID_VERSIONS.items()],
    }
    if mode == "reference":
        version = version or "H6"
        if version not in VALID_VERSIONS:
            raise HTTPException(422, "请选择标准目录中的 HS 版本。")
        root = Path(os.getenv("TRADE_VIEW_COMTRADE_DATA_DIR", request.app.state.cfg.data_dir / "comtrade"))
        try:
            entries = load_reference(version, root.resolve() / "reference")
        except ReferenceUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        matches = [
            (code, description) for code, description in entries
            if not keyword or code.casefold().startswith(keyword)
            or (not keyword.isdigit() and keyword in description.casefold())
        ]
        offset = (page - 1) * page_size
        items = [
            {"classification_code": version, "cmd_code": code, "cmd_desc": description}
            for code, description in matches[offset:offset + page_size]
        ]
        return {**metadata, "items": items, "total": len(matches), "page": page, "page_size": page_size}

    if request.app.state.comtrade_external:
        raise HTTPException(409, "已采编码需要内置采集器。可先浏览标准目录，或在内置模式连接旧数据目录。")
    if period_from and period_to and period_from > period_to:
        raise HTTPException(422, "起始月份必须早于或等于结束月份。")
    supplied = {
        "reporter_code": reporter_code, "partner_code": partner_code,
        "flow_code": flow_code.upper() if flow_code else None, "classification_code": version,
        "period_from": period_from, "period_to": period_to,
    }
    filters = {key: value for key, value in supplied.items() if value is not None}
    try:
        with SessionLocal() as session:
            result = query_observed_codes(session, filters, keyword, page, page_size)
    except duckdb.Error as exc:
        raise HTTPException(503, "已登记的贸易 Parquet 无法读取，请在采集台账核对文件。") from exc
    return {**metadata, **result}
