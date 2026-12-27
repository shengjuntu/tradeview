"""API for registered overseas observations and explicit Yahoo Finance refreshes."""
from __future__ import annotations

from datetime import date
import os
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from trade_view.market.overseas import (
    SCHEMA_VERSION, OverseasSeriesStore, ProviderQueryError, ProviderUnavailable,
    RefreshBusy, collection_enabled, get_series, list_series, validate_window,
)
from trade_view.server.utils import ok_response

router = APIRouter()
_DATE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"


def _request_window(series_id: str, start: str, end: str) -> tuple[date, date]:
    try:
        get_series(series_id)
    except KeyError as exc:
        raise HTTPException(404, "未登记的境外行情指标。") from exc
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise HTTPException(422, "请输入有效日期（YYYY-MM-DD）。") from exc
    try:
        validate_window(first, last)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return first, last


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str = Field(pattern=_DATE_PATTERN)
    end: str = Field(pattern=_DATE_PATTERN)
    force: bool = False


@router.get("/series")
def series_catalog():
    return ok_response({
        "schema_version": SCHEMA_VERSION,
        "collection_enabled": collection_enabled() and bool(os.environ.get("TRADE_VIEW_API_KEY", "")),
        "items": list_series(),
    })


@router.get("/series/{series_id}")
def read_series(
    request: Request,
    series_id: str,
    start: Annotated[str, Query(pattern=_DATE_PATTERN)],
    end: Annotated[str, Query(pattern=_DATE_PATTERN)],
):
    first, last = _request_window(series_id, start, end)
    return ok_response(OverseasSeriesStore(request.app.state.cfg.data_dir).read(series_id, first, last))


@router.post("/series/{series_id}/refresh")
def refresh_series(request: Request, series_id: str, body: RefreshRequest):
    first, last = _request_window(series_id, body.start, body.end)
    if not collection_enabled() or not os.environ.get("TRADE_VIEW_API_KEY", ""):
        raise HTTPException(503, "境外行情采集尚未启用。请配置 TRADE_VIEW_YFINANCE_ENABLED 和 Trade View API 密钥。")
    store = OverseasSeriesStore(request.app.state.cfg.data_dir)
    try:
        return ok_response(store.refresh(series_id, first, last, force=body.force))
    except (RefreshBusy, ProviderUnavailable, ProviderQueryError) as exc:
        status = {RefreshBusy: 409, ProviderUnavailable: 503, ProviderQueryError: 502}[type(exc)]
        raise HTTPException(status, str(exc)) from exc
