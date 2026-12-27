"""China trade composition, partners and monthly series."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from trade_view.comtrade.db.database import get_db
from trade_view.comtrade.services.destination_groups import DestinationGrouping
from trade_view.comtrade.services.export_profile import china_export_mix, china_export_trend
from trade_view.comtrade.services.partner_detail import china_trade_partner
from trade_view.comtrade.services.period_charts import china_trade_concentration, china_trade_seasonality
from trade_view.comtrade.services.structure_trend import china_trade_structure
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS
from trade_view.comtrade.services.trade_balance import china_trade_balance
from trade_view.comtrade.services.trade_matrix import china_trade_matrix


Month = Annotated[str, Query(pattern=r"^[1-9][0-9]{3}(0[1-9]|1[0-2])$")]
Edition = Annotated[str, Query(pattern=r"^H[0-6]$")]
Product = Annotated[str, Query(pattern=r"^(?:[0-9]{2}){1,3}$")]
Parent = Annotated[str, Query(pattern=r"^(?:[0-9]{2}){1,2}$")]


def _embedded(request: Request):
    if getattr(request.app.state, "comtrade_external", False):
        raise HTTPException(409, "中国进出口总览需要内置采集器的本地目录、任务台账和 Parquet 文件。")


router = APIRouter(prefix="/china-exports", dependencies=[Depends(_embedded)])


@router.get("/mix")
def export_mix(group_by: Literal["product", "destination"] = "product", period: Month | None = None,
               classification_code: Edition | None = None, hs_level: int = 2,
               parent_code: Parent | None = None, cmd_code: Product | None = None,
               destination_grouping: DestinationGrouping = "country", flow_limit: int = Query(0, ge=0, le=250),
               flow_code: Literal["X", "M"] = "X", months: int = Query(1, ge=1, le=36),
               tail_pct: float = Query(0, ge=0, le=25),
               page: int = Query(1, ge=1, le=100000), page_size: int = Query(50, ge=1, le=100),
               db: Session = Depends(get_db)):
    if hs_level not in (2, 4, 6):
        raise HTTPException(422, "HS 层级请选择 2、4 或 6 位。")
    if ((group_by == "product" and cmd_code is not None)
            or (group_by == "destination" and parent_code is not None)
            or (parent_code and len(parent_code) + 2 != hs_level)):
        raise HTTPException(422, "按商品看时仅可选上一级 HS 编码，按目的地看时可选一个精确商品编码。")
    return china_export_mix(db, group_by=group_by, period=period, classification_code=classification_code,
                            hs_level=hs_level, parent_code=parent_code, cmd_code=cmd_code,
                            destination_grouping=destination_grouping, flow_limit=flow_limit,
                            flow_code=flow_code, months=months, tail_pct=tail_pct, page=page, page_size=page_size)


@router.get("/trend")
def export_trend(period_from: Month, period_to: Month, classification_code: Edition,
                 cmd_code: Product | None = None, partner_code: int | None = None,
                 flow_code: Literal["X", "M"] = "X",
                 db: Session = Depends(get_db)):
    if partner_code is not None and partner_code not in INDIVIDUAL_PARTNERS and partner_code != 0:
        raise HTTPException(422, "请选择单一贸易伙伴的 UN Comtrade 编码。")
    try:
        return china_export_trend(db, period_from=period_from, period_to=period_to,
                                  classification_code=classification_code, cmd_code=cmd_code,
                                  partner_code=partner_code, flow_code=flow_code)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/concentration")
def trade_concentration(period: Month | None = None, classification_code: Edition | None = None,
                        cmd_code: Product | None = None, flow_code: Literal["X", "M"] = "X",
                        months: int = Query(12, ge=1, le=36), limit: int = Query(10, ge=1, le=50),
                        db: Session = Depends(get_db)):
    return china_trade_concentration(db, period=period, classification_code=classification_code, cmd_code=cmd_code,
                                     flow_code=flow_code, months=months, limit=limit)


@router.get("/seasonality")
def trade_seasonality(period: Month | None = None, classification_code: Edition | None = None,
                      cmd_code: Product | None = None, partner_code: int = 0, flow_code: Literal["X", "M"] = "X",
                      years: int = Query(3, ge=1, le=5), db: Session = Depends(get_db)):
    if partner_code != 0 and partner_code not in INDIVIDUAL_PARTNERS:
        raise HTTPException(422, "请选择全球或单一贸易伙伴的 UN Comtrade 编码。")
    return china_trade_seasonality(db, period=period, classification_code=classification_code, cmd_code=cmd_code,
                                   partner_code=partner_code, flow_code=flow_code, years=years)


@router.get("/balance")
def trade_balance(period: Month | None = None, classification_code: Edition | None = None,
                  cmd_code: Product | None = None, destination_grouping: DestinationGrouping = "country",
                  months: int = Query(1, ge=1, le=36), tail_pct: float = Query(0, ge=0, le=25),
                  db: Session = Depends(get_db)):
    return china_trade_balance(db, period=period, classification_code=classification_code, months=months,
                               cmd_code=cmd_code, destination_grouping=destination_grouping, tail_pct=tail_pct)


@router.get("/partner")
def trade_partner(partner: Annotated[str, Query(pattern=r"^(?:[0-9]{1,4}|[a-z]{2,14})$")], period: Month,
                  classification_code: Edition, months: int = Query(1, ge=1, le=12), cmd_code: Product | None = None,
                  product_prefix: Parent | None = None, destination_grouping: DestinationGrouping = "country",
                  db: Session = Depends(get_db)):
    try:
        return china_trade_partner(db, partner=partner, period=period, classification_code=classification_code,
                                   months=months, cmd_code=cmd_code, product_prefix=product_prefix,
                                   destination_grouping=destination_grouping)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/matrix")
def trade_matrix(period: Month | None = None, classification_code: Edition | None = None,
                 cmd_code: Product | None = None, destination_grouping: DestinationGrouping = "country",
                 months: int = Query(1, ge=1, le=12), limit: int = Query(12, ge=1, le=20),
                 db: Session = Depends(get_db)):
    return china_trade_matrix(db, period=period, classification_code=classification_code, cmd_code=cmd_code,
                              destination_grouping=destination_grouping, months=months, limit=limit)


@router.get("/structure-trend")
def trade_structure(period: Month | None = None, classification_code: Edition | None = None,
                    scope_code: Product | None = None, hs_level: int | None = None,
                    flow_code: Literal["X", "M"] = "X", months: int = Query(12, ge=1, le=36),
                    limit: int = Query(6, ge=1, le=12), db: Session = Depends(get_db)):
    if hs_level is not None and hs_level not in (2, 4, 6):
        raise HTTPException(422, "HS 层级请选择 2、4 或 6 位。")
    try:
        return china_trade_structure(db, period=period, classification_code=classification_code, scope_code=scope_code,
                                     hs_level=hs_level, flow_code=flow_code, months=months, limit=limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
