from datetime import datetime, timezone
import duckdb
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func, desc
from sqlalchemy.orm import Session
from trade_view.comtrade.db.database import get_db
from trade_view.comtrade.db.models import Setting, Availability, CollectionTask, ApiUsage, DataFile
from trade_view.comtrade.services.secrets import credential_status, encrypt_secret, decrypt_secret
from trade_view.comtrade.api.key_access import PRIVATE_RESPONSE, check_reveal_access
from trade_view.comtrade.services.comtrade_client import ComtradeClient, ComtradeAPIError
from trade_view.comtrade.services.availability import sync_monthly_hs
from trade_view import __version__
from trade_view.comtrade.services.worker import as_utc, retry_schedule, worker
from trade_view.comtrade.services.observations import query_observations, registered_path
from trade_view.comtrade.services.tasks import generate_missing_tasks
from trade_view.comtrade.core.config import settings

router = APIRouter()

class KeyInput(BaseModel):
    api_key: str = Field(min_length=8, max_length=300)

    @field_validator("api_key")
    @classmethod
    def valid_credential(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 8 or not value.strip("*•●·"):
            raise ValueError("请输入完整的 UN Comtrade 订阅密钥。")
        return value

class GenerateInput(BaseModel):
    period_from: str | None = None
    period_to: str | None = None
    reporter_codes: list[int] | None = None
    max_new_tasks: int = Field(default=100000, ge=1, le=500000)

class SettingInput(BaseModel):
    daily_limit: int = Field(default=500, ge=1, le=5000)
    safety_reserve: int = Field(default=20, ge=0, le=1000)

@router.get("/health")
def health():
    return {"status": "ok", "service": "global-trade-collector"}

@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db)):
    reporters = db.scalar(select(func.count(func.distinct(Availability.reporter_code)))) or 0
    availability_count = db.scalar(select(func.count(Availability.id))) or 0
    month_count = db.scalar(select(func.count(func.distinct(Availability.period)))) or 0
    task_counts = {row[0]: row[1] for row in db.query(CollectionTask.status, func.count(CollectionTask.id)).group_by(CollectionTask.status).all()}
    completed_records = db.scalar(select(func.coalesce(func.sum(CollectionTask.returned_records), 0)).where(
        CollectionTask.status == "completed", CollectionTask.parent_id.is_(None))) or 0
    now = datetime.now(timezone.utc)
    usage = db.get(ApiUsage, now.date())
    ready, waiting, next_at = retry_schedule(db, now)
    file_count = db.scalar(select(func.count(DataFile.id))) or 0
    return {
        "reporters": reporters, "availability_datasets": availability_count,
        "periods": month_count, "task_counts": task_counts,
        "completed_records": completed_records, "file_count": file_count,
        "api_calls_today": usage.calls if usage else 0,
        "api_rows_today": usage.rows if usage else 0,
        "daily_limit": settings.comtrade_daily_limit,
        "planned_limit": max(0, settings.comtrade_daily_limit - settings.comtrade_safety_reserve),
        "worker_running": worker.running, "worker_message": worker.last_message,
        "collector_mode": "embedded", "collector_version": __version__,
        "retry_ready": ready, "retry_waiting": waiting,
        "next_retry_at": next_at.isoformat() if next_at else None,
    }

@router.get("/settings")
def get_settings(db: Session = Depends(get_db)):
    return {
        **credential_status(db),
        "daily_limit": settings.comtrade_daily_limit,
        "safety_reserve": settings.comtrade_safety_reserve,
        "max_records_per_call": settings.comtrade_max_records,
        "requests_per_second": settings.comtrade_requests_per_second,
        "timeout_seconds": settings.comtrade_timeout_seconds,
        "max_task_attempts": settings.max_task_attempts,
    }

@router.post("/settings/api-key")
def save_api_key(body: KeyInput, db: Session = Depends(get_db)):
    value = encrypt_secret(body.api_key.strip())
    row = db.get(Setting, "comtrade_api_key_enc")
    if row:
        row.value = value
    else:
        db.add(Setting(key="comtrade_api_key_enc", value=value))
    worker.credentials_changed(db)
    db.commit()
    from trade_view.comtrade.services.global_sync import global_sync
    global_sync.wake()
    worker.wake()
    return {"saved": True, **credential_status(db)}


@router.post("/settings/api-key/reveal")
def reveal_api_key(request: Request, db: Session = Depends(get_db)):
    check_reveal_access(request)
    saved = db.get(Setting, "comtrade_api_key_enc")
    if not saved or not saved.value:
        raise HTTPException(404, "尚未保存 UN Comtrade 订阅密钥。", headers=PRIVATE_RESPONSE)
    try:
        value = decrypt_secret(saved.value)
    except HTTPException as exc:
        raise HTTPException(exc.status_code, exc.detail, headers=PRIVATE_RESPONSE) from exc
    if not value:
        raise HTTPException(409, "已保存，当前服务无法解密。请核对原加密配置或重新输入订阅密钥。", headers=PRIVATE_RESPONSE)
    return JSONResponse({"api_key": value}, headers=PRIVATE_RESPONSE)

@router.post("/settings/test-api-key")
def test_api_key(body: KeyInput, db: Session = Depends(get_db)):
    try:
        payload = ComtradeClient(body.api_key).test_key()
    except ComtradeAPIError as exc:
        worker.record_usage(db, error=True)
        db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    worker.record_usage(db, len(payload.get("data") or []))
    db.commit()
    return {"ok": True, "message": "API Key 已通过认证", "sample_count": payload.get("count", 0)}

@router.post("/metadata/availability/sync")
def sync_availability(db: Session = Depends(get_db)):
    try:
        return {"ok": True, **sync_monthly_hs(db)}
    except ComtradeAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

@router.get("/availability")
def list_availability(
    reporter_code: int | None = None,
    period: str | None = None,
    classification: str | None = None,
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    query = select(Availability)
    if reporter_code is not None:
        query = query.where(Availability.reporter_code == reporter_code)
    if period:
        query = query.where(Availability.period == period)
    if classification:
        query = query.where(Availability.classification_code == classification)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(desc(Availability.period), Availability.reporter_code, Availability.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"total": total, "page": page, "page_size": page_size, "items": [
        {"dataset_code": x.dataset_code, "reporter_code": x.reporter_code,
         "reporter_iso": x.reporter_iso, "reporter_desc": x.reporter_desc,
         "period": x.period, "classification_code": x.classification_code, "api_classification": x.api_classification,
         "total_records": x.total_records, "last_released": x.last_released}
        for x in rows]}

@router.get("/reporters")
def list_reporters(db: Session = Depends(get_db)):
    rows = db.query(Availability.reporter_code, Availability.reporter_iso, Availability.reporter_desc,
                    func.count(Availability.id).label("datasets")).group_by(
        Availability.reporter_code, Availability.reporter_iso, Availability.reporter_desc
    ).order_by(Availability.reporter_code).all()
    return [{"reporter_code": r[0], "iso": r[1], "name": r[2], "datasets": r[3]} for r in rows]

@router.post("/tasks/generate")
def generate_tasks(body: GenerateInput, db: Session = Depends(get_db)):
    return generate_missing_tasks(db, **body.model_dump())

@router.get("/tasks")
def list_tasks(status: str | None = None, reporter_code: int | None = None,
               period: str | None = None, page: int = Query(1, ge=1),
               page_size: int = Query(50, ge=1, le=500), db: Session = Depends(get_db)):
    query = select(CollectionTask)
    if status:
        query = query.where(CollectionTask.status == status)
    if reporter_code is not None:
        query = query.where(CollectionTask.reporter_code == reporter_code)
    if period:
        query = query.where(CollectionTask.period == period)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(CollectionTask.priority, CollectionTask.created_at, CollectionTask.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"total": total, "items": [_task_dict(x) for x in rows]}

def _task_dict(x):
    return {"id": x.id, "parent_id": x.parent_id, "reporter_code": x.reporter_code, "reporter_desc": x.reporter_desc,
            "availability_dataset_code": x.availability_dataset_code,
            "period": x.period, "classification_code": x.classification_code,
            "api_classification": x.api_classification, "breakdown_mode": x.breakdown_mode,
            "complete": x.status == "completed",
            "retry_at": as_utc(x.retry_at).isoformat() if x.retry_at else None,
            "flow_code": x.flow_code or "全部", "partner_code": x.partner_code, "cmd_code": x.cmd_code,
            "expected_records": x.expected_records,
            "returned_records": x.returned_records, "status": x.status,
            "attempts": x.attempts, "last_error": x.last_error, "file_path": x.file_path,
            "created_at": x.created_at.isoformat() if x.created_at else None,
            "updated_at": as_utc(x.updated_at).isoformat() if x.updated_at else None}

@router.post("/tasks/start")
def start_tasks(db: Session = Depends(get_db)):
    key = db.get(Setting, "comtrade_api_key_enc")
    if not key or not key.value:
        raise HTTPException(status_code=400, detail="请先配置 UN Comtrade API Key。")
    if not decrypt_secret(key.value):
        raise HTTPException(409, "无法解密已保存的 API Key，请检查原加密密钥。")
    worker.start()
    return {"started": True, "message": "采集工作线程已启动"}

@router.post("/tasks/pause")
def pause_tasks(db: Session = Depends(get_db)):
    from trade_view.comtrade.services.global_sync import global_sync
    global_sync.set_enabled(db, False)
    worker.pause()
    return {"paused": True, "message": worker.last_message}

@router.post("/tasks/retry")
def retry_tasks(db: Session = Depends(get_db)):
    count = worker.retry_tasks(db)
    worker.wake()
    return {"requeued": count, "message": f"已将 {count} 个任务加入重试队列。"}

@router.post("/tasks/{task_id}/split-by-flow")
def split_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(CollectionTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        count = worker.split_task(db, task)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    worker.wake()
    return {"created_children": count}

@router.get("/observations")
def observations(
    reporter_code: int | None = Query(None, ge=0, le=9999),
    partner_code: int | None = Query(None, ge=0, le=9999),
    flow_code: str | None = Query(None, pattern=r"^[A-Za-z0-9]{1,8}$"),
    classification_code: str | None = Query(None, pattern=r"^[A-Za-z0-9]{1,12}$"),
    cmd_code: str | None = Query(None, pattern=r"^[A-Za-z0-9]{1,20}$"),
    period_from: str | None = Query(None, pattern=r"^[0-9]{4}(0[1-9]|1[0-2])$"),
    period_to: str | None = Query(None, pattern=r"^[0-9]{4}(0[1-9]|1[0-2])$"),
    page: int = Query(1, ge=1, le=1_000_000_000),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    if period_from and period_to and period_from > period_to:
        raise HTTPException(422, "起始月份必须早于或等于结束月份。")
    fields = {
        "reporter_code": reporter_code, "partner_code": partner_code, "period_from": period_from,
        "period_to": period_to, "flow_code": flow_code, "classification_code": classification_code,
        "cmd_code": cmd_code,
    }
    filters = {key: value.upper() if isinstance(value, str) else value
               for key, value in fields.items() if value is not None}
    try:
        return query_observations(db, filters, page, page_size)
    except duckdb.Error as exc:
        raise HTTPException(503, "已登记的贸易 Parquet 无法读取，请在采集台账检查文件或恢复对应数据。") from exc


@router.get("/files")
def list_files(db: Session = Depends(get_db)):
    rows = db.scalars(select(DataFile).order_by(desc(DataFile.created_at)).limit(100)).all()
    return [{"id": x.id, "task_id": x.task_id, "file_type": x.file_type,
             "path": x.path, "records": x.records, "complete": x.complete,
             "sha256": x.sha256, "created_at": x.created_at.isoformat()} for x in rows]

@router.get("/files/{file_id}/download")
def download_file(file_id: int, db: Session = Depends(get_db)):
    row = db.get(DataFile, file_id)
    if not row:
        raise HTTPException(status_code=404, detail="文件记录不存在")
    path = registered_path(row.path)
    if path is None:
        raise HTTPException(status_code=404, detail="数据文件不在磁盘上")
    return FileResponse(path, filename=path.name)
