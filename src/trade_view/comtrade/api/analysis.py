"""Read-only market analysis over verified local monthly publications."""
from typing import Literal

import duckdb
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy.orm import Session

from trade_view.comtrade.db.database import get_db
from trade_view.comtrade.services.regional_trade import DEFAULT_REGIONS, Region, regional_trade
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS, INDIVIDUAL_REPORTERS, analyze_trade

router = APIRouter(prefix="/analysis")


def _filters(
    request: Request,
    cmd_code: str = Query(..., pattern=r"^(?:[0-9]{2}|[0-9]{4}|[0-9]{6})$"),
    classification_code: str = Query("H6", pattern=r"^H[0-6]$"),
    partner_code: int = Query(156, ge=1, le=999),
    months: int = Query(12, ge=1, le=12),
    end_period: str | None = Query(None, pattern=r"^[1-9][0-9]{3}(?:0[1-9]|1[0-2])$"),
):
    if getattr(request.app.state, "comtrade_external", False):
        raise HTTPException(409, "市场统计需要内置采集器核验本地完整月份和来源文件。")
    if partner_code not in INDIVIDUAL_PARTNERS:
        raise HTTPException(422, "基准来源须为 UN Comtrade 中一个具体国家、地区或关税区。")
    if months not in (1, 3, 6, 12):
        raise HTTPException(422, "统计窗口可选 1、3、6 或 12 个月，与上年同期比较。")
    return {"cmd_code": cmd_code, "classification_code": classification_code,
            "months": months, "end_period": end_period, "partner_code": partner_code}


def _analyze(db, filters, **options):
    try:
        return analyze_trade(db, **filters, **options)
    except duckdb.Error as exc:
        raise HTTPException(503, "贸易统计文件暂时无法读取，请核对本地采集台账。") from exc


@router.get("/markets")
def markets(
    filters: dict = Depends(_filters), db: Session = Depends(get_db),
    sort: Literal["delta_usd", "current_usd", "share_change_pp", "growth_pct"] = "delta_usd",
    comparable_only: bool = False, page: int = Query(1, ge=1, le=100000),
    page_size: int = Query(50, ge=1, le=100), include_scatter: bool = False,
):
    return _analyze(db, filters, sort=sort, comparable_only=comparable_only, page=page, page_size=page_size,
                    include_scatter=include_scatter)


@router.get("/market/{reporter_code}")
def market(
    reporter_code: int = Path(..., ge=1, le=999), filters: dict = Depends(_filters), db: Session = Depends(get_db),
):
    if reporter_code not in INDIVIDUAL_REPORTERS:
        raise HTTPException(422, "报告方须为 UN Comtrade 中一个具体国家、地区或关税区。")
    return _analyze(db, filters, reporter_code=reporter_code)


@router.get("/regional-trade")
def region_network(request: Request, db: Session = Depends(get_db),
                   regions: str = Query(",".join(DEFAULT_REGIONS), min_length=3, max_length=80),
                   cmd_code: str = Query("TOTAL", pattern=r"^(?:TOTAL|(?:[0-9]{2}){1,3})$"),
                   classification_code: str = Query("H6", pattern=r"^H[0-6]$"),
                   end_period: str | None = Query(None, pattern=r"^[1-9][0-9]{3}(?:0[1-9]|1[0-2])$"),
                   months: int = Query(1, ge=1, le=12), origin: Region | None = None,
                   destination: Region | None = None):
    if getattr(request.app.state, "comtrade_external", False):
        raise HTTPException(409, "区域弦图需要内置采集器的本地目录和 Parquet 文件。")
    try:
        return regional_trade(db, regions=regions.split(","), cmd_code=cmd_code, classification_code=classification_code,
                              end_period=end_period, months=months, origin=origin, destination=destination)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
