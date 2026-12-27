from __future__ import annotations

from typing import Any, Literal
import re

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trade_view.server.utils import ok_response, job_response

router = APIRouter()


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class PipelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: Literal["market_core", "market_shortline"] = "market_core"
    start_date: str
    end_date: str
    ts_code: str | None = None
    list_status: Literal["L", "D", "P"] = "L"
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("start_date", "end_date")
    @classmethod
    def date_value(cls, value):
        from datetime import datetime
        if not re.fullmatch(r"\d{8}", value):
            raise ValueError("日期必须为 YYYYMMDD")
        datetime.strptime(value, "%Y%m%d")
        return value

    @model_validator(mode="after")
    def date_range(self):
        from datetime import datetime
        days = (datetime.strptime(self.end_date, "%Y%m%d") - datetime.strptime(self.start_date, "%Y%m%d")).days
        if days < 0 or days > 366:
            raise ValueError("单次流程日期范围应为 0 至 366 天")
        if self.ts_code:
            from trade_view.common.symbols import normalize_ts_code
            self.ts_code = normalize_ts_code(self.ts_code)
        return self


@router.get("/catalog")
def catalog(request: Request):
    return ok_response({"items": request.app.state.collection_service.catalog()})


@router.get("/status")
def status(request: Request):
    return ok_response(request.app.state.coverage_report.status())


@router.get("/manifests")
def manifests(request: Request, limit: int = Query(100, ge=1, le=1000)):
    return ok_response({"items": request.app.state.collection_service.manifests(limit=limit)})


@router.get("/data/{dataset}")
def query_data(dataset: str, request: Request, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0), ts_code: str | None = None, trade_date: str | None = None, start_date: str | None = None, end_date: str | None = None, exchange: str | None = None, list_status: str | None = None):
    filters = {k: v for k, v in locals().items() if k in {"ts_code", "trade_date", "start_date", "end_date", "exchange", "list_status"} and v is not None}
    return ok_response(request.app.state.collection_service.query(dataset, limit=limit, offset=offset, **filters))


@router.post("/sync", status_code=202)
def sync(req: SyncRequest, request: Request):
    service = request.app.state.collection_service
    # Validate before enqueueing; callers should receive a 422 immediately.
    known = {item.get("name") or item.get("dataset") or item.get("api_name") for item in service.catalog()}
    if req.dataset not in known:
        raise HTTPException(404, "Unknown collection dataset")
    validate = getattr(service, "validate", None)
    if callable(validate):
        validate(req.dataset, req.params)
    jm = request.app.state.job_manager
    job_id = jm.submit("collection_sync", req.model_dump(exclude={"idempotency_key"}), request.app.state.collection_operations.sync, idempotency_key=req.idempotency_key)
    return job_response(job_id, "collection_sync", status=(jm.get_job(job_id) or {}).get("status", "queued"))


@router.post("/pipeline", status_code=202)
def pipeline(req: PipelineRequest, request: Request):
    jm = request.app.state.job_manager
    job_id = jm.submit("collection_pipeline", req.model_dump(exclude={"idempotency_key"}), request.app.state.collection_operations.pipeline, idempotency_key=req.idempotency_key)
    return job_response(job_id, "collection_pipeline", status=(jm.get_job(job_id) or {}).get("status", "queued"))


@router.post("/materialize", status_code=202)
def materialize(req: SyncRequest, request: Request):
    service = request.app.state.collection_service
    service.validate(req.dataset, req.params)
    jm = request.app.state.job_manager
    job_id = jm.submit("collection_materialize", req.model_dump(exclude={"idempotency_key"}), request.app.state.collection_operations.materialize_job, idempotency_key=req.idempotency_key)
    return job_response(job_id, "collection_materialize", status=(jm.get_job(job_id) or {}).get("status", "queued"))


class IncrementalRequest(SyncRequest):
    overlap_days: int = Field(default=5, ge=0, le=60)
    retry_empty_days: int = Field(default=1, ge=0, le=365)
    refresh_reference: bool = False
    universe: Literal['requested', 'existing_symbols'] = 'requested'


class AdoptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    datasets: list[str] | None = Field(default=None, max_length=100)
    daily_policy: Literal['verified_only', 'v4_tushare_native'] = 'verified_only'
    idempotency_key: str | None = Field(default=None, max_length=128)


class SpecializedPlanRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    dataset: str
    symbols: list[str] = Field(default_factory=list, max_length=15000)
    start_date: str
    end_date: str
    overlap_days: int = Field(default=30, ge=0, le=365)


class SpecializedSyncRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    plan: dict[str, Any]
    idempotency_key: str | None = Field(default=None, max_length=128)


def _submit_operation(request, job_type, payload, runner, key=None):
    jm = request.app.state.job_manager
    job_id = jm.submit(job_type, payload, runner, idempotency_key=key)
    return job_response(job_id, job_type, status=(jm.get_job(job_id) or {}).get('status', 'queued'))


@router.get('/coverage/{dataset}')
def coverage(dataset: str, request: Request, start_date: str | None = None, end_date: str | None = None,
             ts_code: str | None = None, limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0),
             limit_type: str | None = None, market: str | None = None, exchange: str | None = None, list_status: str | None = None, status: str | None = None):
    selectors = {k: v for k, v in {'limit_type': limit_type, 'market': market, 'exchange': exchange, 'list_status': list_status}.items() if v}
    return ok_response(request.app.state.coverage_report.get(dataset, start_date, end_date, ts_code, limit, offset, status=status, **selectors))


@router.post('/incremental/plan')
def incremental_plan(req: IncrementalRequest, request: Request):
    return ok_response(request.app.state.incremental_operations.plan(req.model_dump(exclude={'idempotency_key'})))


@router.post('/incremental/sync', status_code=202)
def incremental_sync(req: IncrementalRequest, request: Request):
    service = request.app.state.collection_service
    service.validate(req.dataset, req.params)
    return _submit_operation(request, 'collection_incremental', req.model_dump(exclude={'idempotency_key'}),
                             request.app.state.incremental_operations.run, req.idempotency_key)


@router.get('/legacy/inventory')
def legacy_inventory(request: Request):
    cached = request.app.state.legacy_inventory.last_scan()
    return ok_response(cached or {'status': 'not_scanned', 'data_dir': str(request.app.state.cfg.data_dir),
                                 'datasets': [], 'modules': [], 'warnings': ['尚未盘点，请运行只读扫描。']})


@router.post('/legacy/scan', status_code=202)
def legacy_scan(request: Request):
    return _submit_operation(request, 'legacy_scan', {}, request.app.state.incremental_operations.scan)


@router.post('/legacy/adopt', status_code=202)
def legacy_adopt(req: AdoptRequest, request: Request):
    return _submit_operation(request, 'legacy_adopt', req.model_dump(exclude={'idempotency_key'}),
                             request.app.state.incremental_operations.adopt, req.idempotency_key)


@router.get('/specialized/catalog')
def specialized_catalog(request: Request):
    return ok_response({'items': request.app.state.specialized_incremental.catalog()})


@router.get('/specialized/status')
def specialized_status(request: Request):
    return ok_response(request.app.state.specialized_incremental.status())


@router.get('/specialized/history')
def specialized_history(request: Request, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0), dataset: str | None = None, status: str | None = None):
    return ok_response(request.app.state.specialized_incremental.history_page(limit, offset, dataset, status))


@router.post('/specialized/plan')
def specialized_plan(req: SpecializedPlanRequest, request: Request):
    return ok_response(request.app.state.specialized_incremental.plan(**req.model_dump()))


@router.post('/specialized/sync', status_code=202)
def specialized_sync(req: SpecializedSyncRequest, request: Request):
    return _submit_operation(request, 'specialized_incremental', {'plan': req.plan},
                             request.app.state.incremental_operations.specialized_run, req.idempotency_key)


@router.get('/legacy/files')
def legacy_files(request: Request, dataset: str | None = None, status: str | None = None,
                 limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                 operation: Literal['scan', 'adopt'] | None = None, run_id: str | None = None):
    return ok_response(request.app.state.legacy_inventory.files(dataset, status, limit, offset, operation, run_id))


class ScopedRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    dataset: str
    symbols: list[str] = Field(min_length=1, max_length=10000)
    start_date: str
    end_date: str
    provider: Literal['cninfo', 'tushare'] = 'cninfo'
    download_pdf: bool = False


def _submit_scoped(request, payload, *, resume_of=None):
    from trade_view.server.jobs import ActiveJobConflict
    state = request.app.state
    plan = state.specialized_incremental.exact_scope(**payload)
    # Canonicalize the job identity so double-clicks/reordered codes reuse an active request.
    first = plan['items'][0]
    payload = {**payload, 'symbols': [item['symbol'] for item in plan['items']],
               'start_date': first['start_date'], 'end_date': first['end_date']}
    if payload['dataset'] != 'company_graph.announcements':
        payload['provider'] = 'tushare'
    if resume_of:
        payload['resume_of'] = resume_of
    jm = state.job_manager
    try:
        job_id = jm.submit('stock_scoped_collection', payload, state.incremental_operations.scoped_run, reuse_active=True)
    except ActiveJobConflict:
        raise HTTPException(409, '另一个按需采集任务正在处理，可在任务中心查看进度。') from None
    return job_response(job_id, 'stock_scoped_collection', status=jm.get_job(job_id)['status'])


@router.post('/specialized/scoped', status_code=202)
def scoped_collection(req: ScopedRequest, request: Request):
    return _submit_scoped(request, req.model_dump())


@router.post('/specialized/retry/{attempt_id}', status_code=202)
def scoped_retry(attempt_id: str, request: Request):
    try:
        scope = request.app.state.specialized_incremental.failed_scope(attempt_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return _submit_scoped(request, scope)


def _remaining_batch(request, job_id):
    state = request.app.state
    job = state.job_manager.get_job(job_id)
    if not job or job['job_type'] != 'stock_scoped_collection':
        raise HTTPException(404, '找不到该按需采集任务。')
    scope = dict(job['payload'])
    batch_id = scope.pop('resume_of', job_id)
    remaining = state.specialized_incremental.remaining_scope(batch_id, scope)
    return scope, {'job_id': job_id, 'batch_id': batch_id, 'status': job['status'], **remaining,
                   'can_resume': job['status'] in {'interrupted', 'cancelled'} and bool(remaining['symbols'])}


@router.get('/specialized/resume/{job_id}')
def scoped_remaining(job_id: str, request: Request):
    _, status = _remaining_batch(request, job_id)
    return ok_response(status)


@router.post('/specialized/resume/{job_id}', status_code=202)
def scoped_resume(job_id: str, request: Request):
    scope, status = _remaining_batch(request, job_id)
    if not status['can_resume']:
        raise HTTPException(409, '只有中断或已取消且仍有剩余股票的任务可以继续。')
    return _submit_scoped(request, {**scope, 'symbols': status['symbols']}, resume_of=status['batch_id'])


@router.get('/specialized/announcements')
def local_announcements(request: Request, symbol: str | None = None,
                        limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    from trade_view.common.db import database_lock
    from trade_view.common.symbols import normalize_symbol
    graph = request.app.state.company_graph_engine
    where = ' WHERE symbol=?' if symbol else ''
    args = [normalize_symbol(symbol)] if symbol else []
    with database_lock(graph.paths.duckdb_path):
        conn = graph.repo.conn
        total = conn.execute('SELECT count(*) FROM company_doc_manifest' + where, args).fetchone()[0]
        rows = conn.execute(
            'SELECT symbol,ann_date,title,url,source_type,pdf_status,pdf_size FROM company_doc_manifest' + where
            + ' ORDER BY ann_date DESC NULLS LAST, symbol, doc_id LIMIT ? OFFSET ?', [*args, limit, offset],
        ).fetchall()
    fields = ('symbol', 'ann_date', 'title', 'url', 'source_type', 'pdf_status', 'pdf_size')
    return ok_response({'items': [dict(zip(fields, row)) for row in rows], 'total': total})
