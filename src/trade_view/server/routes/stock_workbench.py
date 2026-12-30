"""Local A-share daily data and the resumable one-click synchronization job."""
from functools import partial
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict

from trade_view.collection.client import normalize_date
from trade_view.collection.stock_sync import run_stock_sync, stock_sync_window
from trade_view.server.jobs import ActiveJobConflict
from trade_view.server.stock_auto import JOB_TYPE
from trade_view.server.stock_retries import (
    StockRetryRequest,
    retry_items,
    retry_payload,
)
from trade_view.server.utils import job_response, ok_response

router = APIRouter()


def _job_summary(job):
    if not job or not job.get("result"):
        return job
    # Keep counts, source errors and step status here. Day-by-day details
    # remain available in the job and unresolved scopes are sent separately.
    result = {k: v for k, v in job["result"].items() if k not in {"stages", "days"}}
    result["stages"] = [
        {k: v for k, v in stage.items() if k not in {"days", "pending_dates", "failed_items"}}
        for stage in job["result"].get("stages", [])
    ]
    return {**job, "result": result}


@router.get("/overview")
def overview(request: Request):
    state = request.app.state
    collection = state.collection_service
    jobs = state.job_manager.last_job_cycle(JOB_TYPE, "stage")
    return ok_response({
        **state.stock_read.overview(),
        "window": stock_sync_window(collection),
        "automation": state.stock_auto.status(),
        "tushare_configured": collection.client.configured,
        "token_env": collection.settings.get("token_env", "TUSHARE_TOKEN"),
        "latest_job": _job_summary(jobs[-1]) if jobs else None,
        "last_full_job": _job_summary(jobs[0]) if jobs and not (jobs[0]["payload"] or {}).get("stage") else None,
        "retry_items": retry_items(jobs),
    })


@router.get("/automation")
def automation(request: Request):
    """Cheap dashboard heartbeat without rescanning historical bars."""
    state = request.app.state
    latest = state.job_db.fetch_one(
        "SELECT job_id,status FROM system_job WHERE job_type=? ORDER BY rowid DESC LIMIT 1", [JOB_TYPE],
    )
    return ok_response({"automation": state.stock_auto.status(), "latest_job": latest,
                        "tushare_configured": state.collection_service.client.configured})


@router.get("/realtime")
def realtime(request: Request, q: str = Query("", max_length=100),
             limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    # Read an in-memory snapshot. Dashboard reads never consume provider calls.
    return ok_response(request.app.state.stock_auto.live.quotes(q, offset, limit))


@router.get("/symbols")
def symbols(request: Request, q: str = Query("", max_length=100), limit: int = Query(20, ge=1, le=100)):
    return ok_response(request.app.state.stock_read.symbols(q.strip(), limit))


@router.get("/quotes")
def quotes(request: Request, trade_date: str | None = None, date: str | None = None,
           q: str = Query("", max_length=100), limit: int = Query(50, ge=1, le=200),
           offset: int = Query(0, ge=0)):
    if trade_date and date and normalize_date(trade_date) != normalize_date(date):
        raise HTTPException(422, "只能指定一个交易日期")
    return ok_response(request.app.state.stock_read.quotes(
        date=trade_date or date, q=q.strip(), limit=limit, offset=offset,
    ))


@router.get("/candles")
def candles(request: Request, ts_code: str = Query(min_length=1, max_length=12),
            limit: int = Query(120, ge=1, le=1000),
            source: Literal["auto", "canonical", "legacy"] = "auto"):
    return ok_response(request.app.state.stock_read.candles(ts_code, limit=limit, source=source))


class SmartSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_daily_basic: bool = False


@router.post("/sync", status_code=202)
def sync(request: Request, body: SmartSyncRequest | None = None):
    payload = {"include_daily_basic": True} if body and body.include_daily_basic else {}
    return _submit(request, payload)


@router.post("/sync/retry", status_code=202)
def retry(request: Request, body: StockRetryRequest):
    manager = request.app.state.job_manager
    jobs = manager.last_job_cycle(JOB_TYPE, "stage")
    origin = next((job for job in jobs if job["job_id"] == body.job_id), None)
    if origin is None:
        raise HTTPException(404, "找不到本轮股票同步任务，请刷新行情页")
    if not origin["terminal"]:
        raise HTTPException(409, "同步进行中，请等待当前任务结束")
    payload = retry_payload(body, jobs)
    if payload is None:
        raise HTTPException(409, "该范围已修复或未记录为失败，请刷新行情页")
    return _submit(request, payload)


def _submit(request, payload):
    state = request.app.state
    runner = partial(run_stock_sync, state.collection_service)
    manager = state.job_manager
    try:
        job_id = manager.submit(JOB_TYPE, payload, runner, reuse_active=True)
    except ActiveJobConflict as exc:
        # A manual click may arrive before the automatic run appears in the UI.
        job_id = str(exc)
        existing = (manager.get_job(job_id) or {}).get("payload") or {}
        if (not existing.get("automatic") or payload.get("stage") or existing.get("stage")
                or (payload.get("include_daily_basic") and not existing.get("include_daily_basic"))):
            raise HTTPException(409, "已有其他范围的股票同步正在运行，请等待当前任务结束") from None
    job = manager.get_job(job_id)
    return job_response(job_id, JOB_TYPE, status=job["status"])
