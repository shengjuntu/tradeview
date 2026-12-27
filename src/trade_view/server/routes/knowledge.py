from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from trade_view.knowledge.services import KnowledgeEngine
from trade_view.server.deps import get_job_manager, get_knowledge_engine
from trade_view.server.utils import job_response, ok_response

router = APIRouter()


class BaseSubsystemRequest(BaseModel):
    data_dir: str | None = None


class SyncReq(BaseSubsystemRequest):
    symbols: list[str] | None = None
    start_date: str | None = None
    end_date: str | None = None
    trade_date: str | None = None
    ann_date: str | None = None
    src: str | None = None
    report_type: str | None = None
    inst_csname: str | None = None
    ind_name: str | None = None


class SearchReq(BaseSubsystemRequest):
    keyword: str | None = None
    symbol: str | None = None
    source_type: str | None = None
    limit: int = 100


def _payload(req: BaseModel) -> dict[str, Any]:
    return req.model_dump()


def _engine(default_engine: KnowledgeEngine, data_dir: str | None = None) -> KnowledgeEngine:
    if data_dir and Path(data_dir).expanduser().resolve() != Path(default_engine.paths.data_dir).resolve():
        raise ValueError("data_dir is owned by the server; change paths.data_dir in settings.yaml and restart")
    return default_engine


def _runner_sync_source(default_engine: KnowledgeEngine, source_type: str):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message=f'sync {source_type} started')
        clean_payload = {k: v for k, v in payload.items() if k != 'data_dir'}
        out = engine.sync(source_type=source_type, **clean_payload)
        rows = int(out.get('rows', 0)) if isinstance(out, dict) else 0
        jm.record_item(job_id, 1, source_type, 'success', rows=rows, message='synced', detail=out if isinstance(out, dict) else {'result': out})
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='done')
        return {'status': 'success', **(out if isinstance(out, dict) else {'result': out})}
    return _run


@router.post('/init')
def init(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_knowledge_engine)):
    payload = _payload(req) if req else {}
    engine = _engine(default_engine, payload.get('data_dir'))
    engine.paths.ensure()
    return ok_response({'duckdb_path': str(engine.paths.duckdb_path), 'root_dir': str(engine.paths.root_dir), 'schema_dir': str(engine.paths.schema_dir)})


@router.get('/status')
def status(default_engine=Depends(get_knowledge_engine)):
    return ok_response({'duckdb_path': str(default_engine.paths.duckdb_path), 'root_dir': str(default_engine.paths.root_dir)})


@router.post('/sync/{source_type}')
def sync_source(source_type: str, req: SyncReq, default_engine=Depends(get_knowledge_engine)):
    engine = _engine(default_engine, req.data_dir)
    payload = _payload(req)
    payload.pop('data_dir', None)
    return ok_response(engine.sync(source_type=source_type, **payload))


@router.post('/sync/{source_type}/submit')
def submit_sync_source(source_type: str, req: SyncReq, default_engine=Depends(get_knowledge_engine), jm=Depends(get_job_manager)):
    job_type = f'knowledge_sync_{source_type}'
    job_id = jm.submit(job_type, _payload(req), _runner_sync_source(default_engine, source_type))
    return job_response(job_id, job_type)


@router.post('/search')
def search_docs(req: SearchReq, default_engine=Depends(get_knowledge_engine)):
    engine = _engine(default_engine, req.data_dir)
    df = engine.search(keyword=req.keyword, symbol=req.symbol, source_type=req.source_type, limit=req.limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.get('/stocks/{symbol}/docs')
def list_stock_docs(symbol: str, source_type: str | None = None, limit: int = 200, default_engine=Depends(get_knowledge_engine)):
    df = default_engine.list_stock_docs(symbol=symbol, source_type=source_type, limit=limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.get('/manifests')
def list_manifests(source_type: str | None = None, limit: int = 100, default_engine=Depends(get_knowledge_engine)):
    df = default_engine.list_manifests(source_type=source_type, limit=limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.post('/schema/export')
def export_schema(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_knowledge_engine)):
    payload = _payload(req) if req else {}
    engine = _engine(default_engine, payload.get('data_dir'))
    engine.export_schema()
    return ok_response({'schema_dir': str(engine.paths.schema_dir)})
