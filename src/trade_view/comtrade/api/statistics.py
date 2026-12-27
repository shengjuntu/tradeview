"""Read-only grouped UN Comtrade statistics over verified local records."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from trade_view.comtrade.db.database import get_db
from trade_view.comtrade.services.grouped_trade import grouped_trade

router = APIRouter()
_MONTH = r"^[1-9][0-9]{3}(0[1-9]|1[0-2])$"


@router.get("/statistics")
def trade_statistics(
    request: Request,
    hs_code: str = Query(..., pattern=r"^[0-9]{2}([0-9]{2}){0,2}$"),
    hs_version: str = Query(..., pattern=r"^H[0-6]$"),
    period_from: str = Query(..., pattern=_MONTH),
    period_to: str = Query(..., pattern=_MONTH),
    flow_code: Literal["M", "X"] = "M",
    group_by: Literal["period", "reporter", "partner"] = "period",
    reporter_code: int | None = Query(None, ge=1, le=9999),
    partner_code: int | None = Query(None, ge=0, le=9999),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    if getattr(request.app.state, "comtrade_external", False):
        raise HTTPException(409, "分组统计需要内置采集器核验本地整月数据及来源文件。")
    try:
        return grouped_trade(db, hs_code=hs_code, hs_version=hs_version, period_from=period_from,
                             period_to=period_to, flow_code=flow_code, group_by=group_by,
                             reporter_code=reporter_code, partner_code=partner_code, page=page, page_size=page_size)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
