"""Background availability downloads, shared by the embedded and external consoles."""
import os
from functools import partial

import httpx
from fastapi import APIRouter, Depends, Request

from trade_view.comtrade.db.database import SessionLocal
from trade_view.comtrade.services.availability import sync_monthly_hs
from trade_view.server.deps import get_job_manager

router = APIRouter(prefix="/metadata/availability/sync")
JOB = "comtrade_availability_sync"


def _sync_remote(base):
    # Legacy standalone collectors implement a blocking POST. Only the job worker
    # waits on this connection, independently of the browser and web proxy.
    with httpx.Client(timeout=httpx.Timeout(1200, connect=5), trust_env=False) as client:
        reply = client.post(base + "/api/metadata/availability/sync", json={})
        reply.raise_for_status()
        result = reply.json()
    if result.get("ok") is False or not all(isinstance(result.get(key), int) for key in ("inserted", "updated")):
        raise ValueError("外置采集器未返回目录写入结果，请核对该服务的同步状态。")
    return result


def _run_sync(engine, remote_url, manager, job_id, payload):
    manager.set_progress(job_id, 0, 0, message="正在下载 UN Comtrade 月度 HS 目录")
    if remote_url:
        return _sync_remote(remote_url)

    def progress(current, total):
        manager.set_progress(job_id, current, total, message="正在核对并写入可用目录")

    with SessionLocal(bind=engine) as db:
        return sync_monthly_hs(db, progress=progress)


def submit_catalog_job(manager, engine, remote_url=""):
    return manager.submit(JOB, {}, partial(_run_sync, engine, remote_url), reuse_active=True)


@router.post("/jobs", status_code=202)
def submit(request: Request, manager=Depends(get_job_manager)):
    remote_url = os.environ["TRADE_VIEW_COMTRADE_URL"].rstrip("/") if request.app.state.comtrade_external else ""
    engine = None
    if not remote_url:
        with SessionLocal() as session:
            engine = session.get_bind()
    job_id = submit_catalog_job(manager, engine, remote_url)
    return {"job_id": job_id, "status": manager.get_job(job_id)["status"]}


@router.get("/jobs")
def latest(manager=Depends(get_job_manager)):
    last = manager.db.fetch_one("SELECT job_id FROM system_job WHERE job_type=? ORDER BY rowid DESC LIMIT 1", [JOB])
    if not last:
        return {"job": None}
    job = manager.get_job(last["job_id"])
    return {"job": {field: job[field] for field in (
        "job_id", "status", "message", "progress_current", "progress_total",
        "result", "created_at", "started_at", "finished_at",
    )}}
