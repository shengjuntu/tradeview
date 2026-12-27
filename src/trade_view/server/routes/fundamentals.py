from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from trade_view.fundamentals.services import FundamentalsEngine, SYNCABLE_TABLES
from trade_view.server.deps import get_fundamentals_engine, get_job_manager
from trade_view.server.utils import job_response, ok_response

router = APIRouter()


class BaseSubsystemRequest(BaseModel):
    data_dir: str | None = None


class SyncTableRequest(BaseSubsystemRequest):
    symbols: list[str] = Field(default_factory=list)
    start_date: str | None = None
    end_date: str | None = None


class BuildSnapshotRequest(BaseSubsystemRequest):
    symbols: list[str] | None = None
    as_of_date: str | None = None


class ExplainRequest(BaseSubsystemRequest):
    symbol: str
    question: str
    as_of_date: str | None = None
    include_snapshot: bool = False


def _payload(req: BaseModel) -> dict[str, Any]:
    return req.model_dump()


def _engine(default_engine: FundamentalsEngine, data_dir: str | None = None) -> FundamentalsEngine:
    if data_dir and Path(data_dir).expanduser().resolve() != Path(default_engine.paths.data_dir).resolve():
        raise ValueError("data_dir is owned by the server; change paths.data_dir in settings.yaml and restart")
    return default_engine


def _runner_sync_table(default_engine: FundamentalsEngine, table_name: str):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        symbols = [str(s).zfill(6) for s in (payload.get('symbols') or [])]
        total = len(symbols)
        jm.set_progress(job_id, current=0, total=total, message=f'sync {table_name} started')
        rows_total = success = failed = 0
        items = []
        for idx, symbol in enumerate(symbols, start=1):
            try:
                df = engine.sync_table(table_name, [symbol], start_date=payload.get('start_date'), end_date=payload.get('end_date'))
                rows = int(df['rows'].sum()) if 'rows' in df.columns and not df.empty else int(len(df))
                success += 1
                rows_total += rows
                detail = {'symbol': symbol, 'rows': rows, 'manifest_rows': int(len(df))}
                jm.record_item(job_id, idx, symbol, 'success', rows=rows, message='synced', detail=detail)
                items.append(detail)
            except Exception as exc:
                failed += 1
                detail = {'symbol': symbol, 'error': str(exc), 'error_type': type(exc).__name__}
                jm.record_item(job_id, idx, symbol, 'failed', rows=0, message=str(exc), detail=detail)
                items.append(detail)
            jm.set_progress(job_id, current=idx, total=total, current_item=symbol, success_count=success, failed_count=failed, message=f'{symbol} done')
        status = 'failed' if failed and not success else ('partial' if failed else 'success')
        return {'status': status, 'table_name': table_name, 'rows': rows_total, 'items': items, 'summary': {'success': success, 'failed': failed, 'total': total}}
    return _run


def _runner_sync_all(default_engine: FundamentalsEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        symbols = [str(s).zfill(6) for s in (payload.get('symbols') or [])]
        tasks = [(table_name, symbol) for table_name in SYNCABLE_TABLES for symbol in symbols]
        total = len(tasks)
        jm.set_progress(job_id, current=0, total=total, message='sync fundamentals all started')
        summary: dict[str, dict[str, int]] = {name: {'rows': 0, 'success': 0, 'failed': 0} for name in SYNCABLE_TABLES}
        success = failed = 0
        for idx, (table_name, symbol) in enumerate(tasks, start=1):
            key = f'{table_name}:{symbol}'
            try:
                df = engine.sync_table(table_name, [symbol], start_date=payload.get('start_date'), end_date=payload.get('end_date'))
                rows = int(df['rows'].sum()) if 'rows' in df.columns and not df.empty else int(len(df))
                summary[table_name]['rows'] += rows
                summary[table_name]['success'] += 1
                success += 1
                jm.record_item(job_id, idx, key, 'success', rows=rows, message='synced', detail={'table_name': table_name, 'symbol': symbol, 'rows': rows})
            except Exception as exc:
                summary[table_name]['failed'] += 1
                failed += 1
                jm.record_item(job_id, idx, key, 'failed', rows=0, message=str(exc), detail={'table_name': table_name, 'symbol': symbol, 'error': str(exc), 'error_type': type(exc).__name__})
            jm.set_progress(job_id, current=idx, total=total, current_item=key, success_count=success, failed_count=failed, message=f'{key} done')
        status = 'failed' if failed and not success else ('partial' if failed else 'success')
        return {'status': status, 'summary': summary, 'success': success, 'failed': failed, 'total': total}
    return _run


def _runner_build_snapshot(default_engine: FundamentalsEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='build fundamentals snapshot started')
        df = engine.build_snapshot(symbols=payload.get('symbols'), as_of_date=payload.get('as_of_date'))
        jm.record_item(job_id, 1, 'build_snapshot', 'success', rows=int(len(df)), message='snapshot built')
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='done')
        return {'status': 'success', 'rows': int(len(df))}
    return _run


@router.post('/init')
def init(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_fundamentals_engine)):
    payload = _payload(req) if req else {}
    engine = _engine(default_engine, payload.get('data_dir'))
    engine.paths.ensure()
    return ok_response({'duckdb_path': str(engine.paths.duckdb_path), 'root_dir': str(engine.paths.root_dir), 'schema_dir': str(engine.paths.schema_dir)})


@router.get('/status')
def status(default_engine=Depends(get_fundamentals_engine)):
    engine = default_engine
    return ok_response({'duckdb_path': str(engine.paths.duckdb_path), 'root_dir': str(engine.paths.root_dir), 'syncable_tables': sorted(SYNCABLE_TABLES.keys())})


@router.post('/sync/{table_name}')
def sync_table(table_name: str, req: SyncTableRequest, default_engine=Depends(get_fundamentals_engine)):
    engine = _engine(default_engine, req.data_dir)
    df = engine.sync_table(table_name, req.symbols, start_date=req.start_date, end_date=req.end_date)
    return ok_response({'table_name': table_name, 'rows': int(len(df)), 'items': df.to_dict(orient='records')})


@router.post('/sync/{table_name}/submit')
def sync_table_submit(table_name: str, req: SyncTableRequest, default_engine=Depends(get_fundamentals_engine), jm=Depends(get_job_manager)):
    job_type = f'fundamentals_sync_{table_name}'
    job_id = jm.submit(job_type, _payload(req), _runner_sync_table(default_engine, table_name))
    return job_response(job_id, job_type)


@router.post('/sync-all')
def sync_all(req: SyncTableRequest, default_engine=Depends(get_fundamentals_engine)):
    engine = _engine(default_engine, req.data_dir)
    out = engine.sync_all(req.symbols, start_date=req.start_date, end_date=req.end_date)
    return ok_response({name: {'rows': int(len(df))} for name, df in out.items()})


@router.post('/sync-all/submit')
def sync_all_submit(req: SyncTableRequest, default_engine=Depends(get_fundamentals_engine), jm=Depends(get_job_manager)):
    job_type = 'fundamentals_sync_all'
    job_id = jm.submit(job_type, _payload(req), _runner_sync_all(default_engine))
    return job_response(job_id, job_type)


@router.post('/build/snapshot')
def build_snapshot(req: BuildSnapshotRequest, default_engine=Depends(get_fundamentals_engine)):
    engine = _engine(default_engine, req.data_dir)
    df = engine.build_snapshot(symbols=req.symbols, as_of_date=req.as_of_date)
    return ok_response({'rows': int(len(df))})


@router.post('/build/snapshot/submit')
def build_snapshot_submit(req: BuildSnapshotRequest, default_engine=Depends(get_fundamentals_engine), jm=Depends(get_job_manager)):
    job_type = 'fundamentals_build_snapshot'
    job_id = jm.submit(job_type, _payload(req), _runner_build_snapshot(default_engine))
    return job_response(job_id, job_type)


@router.get('/stocks/{symbol}/snapshot')
def stock_snapshot(symbol: str, as_of_date: str | None = None, default_engine=Depends(get_fundamentals_engine)):
    return ok_response(default_engine.get_stock_snapshot(symbol, as_of_date=as_of_date))


@router.post('/stocks/explain')
def explain_stock(req: ExplainRequest, default_engine=Depends(get_fundamentals_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(
        engine.explain_stock(
            req.symbol,
            req.question,
            as_of_date=req.as_of_date,
            include_snapshot=bool(req.include_snapshot),
        )
    )


@router.post('/schema/export')
def export_schema(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_fundamentals_engine)):
    payload = _payload(req) if req else {}
    engine = _engine(default_engine, payload.get('data_dir'))
    engine.export_schema()
    return ok_response({'schema_dir': str(engine.paths.schema_dir)})
