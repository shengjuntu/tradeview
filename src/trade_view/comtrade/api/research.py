"""Versioned read-only access to research observations."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from trade_view.comtrade.db.database import get_db
from trade_view.comtrade.services.research_observations import METRICS, SOURCE, TRADE_VALUE_REPORTERS, monthly_observation
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS, INDIVIDUAL_REPORTERS
from trade_view.customs import research as customs_research

PREFIX = "/api/v1/research-trade"
VERSION = 1
VERSION_HEADER = "X-Trade-Research-Contract"
router = APIRouter()


@router.get("/capabilities")
def capabilities(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    available = not getattr(request.app.state, "comtrade_external", False)
    sources = {
        SOURCE: {"available": available, "metrics": METRICS, "trade_value_reporters": TRADE_VALUE_REPORTERS},
    }
    if getattr(request.app.state, "cfg", None) is not None:
        sources[customs_research.SOURCE] = {"available": True, "metrics": ("trade_value",),
                                           "trade_value_reporters": (customs_research.REPORTER,),
                                           "currencies": customs_research.CURRENCIES}
    return {"contract_version": VERSION, "sources": sources}


@router.get("/monthly")
def monthly(
    request: Request, response: Response,
    source: Annotated[str, Query(min_length=1, max_length=48)],
    metric: Literal["trade_value", "import_share"],
    reporter_code: Annotated[int, Query(ge=1, le=999)],
    partner_code: Annotated[int, Query(ge=0, le=999)],
    flow_code: Literal["M", "X"],
    classification_code: Annotated[str, Query(pattern=r"^(?:H[0-6]|CNHS[1-9][0-9]{3})$")],
    cmd_code: Annotated[str, Query(pattern=r"^(?:[0-9]{2}){1,4}$")],
    period: Annotated[str, Query(pattern=r"^[1-9][0-9]{3}(?:0[1-9]|1[0-2])$")],
    currency: Literal["CNY", "USD"] | None = None,
    db: Session = Depends(get_db),
):
    query = {"source": source, "metric": metric, "reporter_code": reporter_code, "partner_code": partner_code,
             "flow_code": flow_code, "classification_code": classification_code, "cmd_code": cmd_code, "period": period}
    if source == customs_research.SOURCE:
        if (metric != "trade_value" or reporter_code != customs_research.REPORTER
                or currency is None or partner_code == 0):
            raise HTTPException(422, "海关原表须指定具体海关伙伴和币种，报告方为中国，支持贸易金额与数量。")
        config = getattr(request.app.state, "cfg", None)
        if config is None:
            raise HTTPException(409, "海关原表数据目录尚未配置。")
        query["currency"] = currency
        try:
            observation = customs_research.monthly_observation(config.data_dir, query)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if observation["coverage"]["local"] == "verified":
            observation["evidence"]["scope_check"] = "customs-aggregate-v1"
        response.headers["Cache-Control"] = "no-store"
        return {"contract_version": VERSION, **observation}
    if source != SOURCE:
        raise HTTPException(422, "该统计来源当前不在能力清单内。")
    if currency is not None or not classification_code.startswith("H") or len(cmd_code) not in (2, 4, 6):
        raise HTTPException(422, "UN Comtrade 查询使用 H0–H6 与 2、4 或 6 位商品编码。")
    if getattr(request.app.state, "comtrade_external", False):
        raise HTTPException(409, "本部署使用外置采集器，本接口需要本地目录与采集文件核验。")
    if reporter_code not in INDIVIDUAL_REPORTERS or (partner_code not in INDIVIDUAL_PARTNERS and partner_code != 0):
        raise HTTPException(422, "请填写 UN Comtrade 对应角色的地区代码。")
    if reporter_code == partner_code:
        raise HTTPException(422, "报告方与伙伴须为不同的统计地区。")
    if metric == "trade_value" and reporter_code not in TRADE_VALUE_REPORTERS:
        raise HTTPException(422, "本版本的贸易金额支持中国报告方（156）。")
    if metric == "import_share" and (flow_code != "M" or partner_code == 0):
        raise HTTPException(422, "进口份额的流向须为 M，且伙伴须为一个具体统计地区。")
    response.headers["Cache-Control"] = "no-store"
    return {"contract_version": VERSION, **monthly_observation(db, query)}
