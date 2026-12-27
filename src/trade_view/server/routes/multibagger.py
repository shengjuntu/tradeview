from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from trade_view.server.deps import get_multibagger_engine

router = APIRouter()


class ScanReq(BaseModel):
    symbols: list[str] | None = None
    start_date: str | None = None
    end_date: str | None = None
    min_gain: float = 10.0
    min_bars: int = 200
    min_hold_bars: int = 60
    min_avg_amount: float = 0.0
    max_start_price: float | None = None
    min_latest_close: float | None = None
    max_latest_from_peak_drop_pct: float | None = None
    min_gain_to_latest: float | None = None
    event_log: str | None = None


@router.post('/init')
def init(engine=Depends(get_multibagger_engine)):
    try:
        engine.paths.ensure()
        return {'ok': True, 'data': {'duckdb_path': str(engine.paths.duckdb_path)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/scan')
def scan(req: ScanReq, engine=Depends(get_multibagger_engine)):
    try:
        run_id, df = engine.scan(symbols=req.symbols, start_date=req.start_date, end_date=req.end_date, min_gain=req.min_gain, min_bars=req.min_bars, min_hold_bars=req.min_hold_bars, min_avg_amount=req.min_avg_amount, max_start_price=req.max_start_price, min_latest_close=req.min_latest_close, max_latest_from_peak_drop_pct=req.max_latest_from_peak_drop_pct, min_gain_to_latest=req.min_gain_to_latest, event_log=req.event_log)
        return {'ok': True, 'data': {'run_id': run_id, 'rows': int(len(df))}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/runs')
def list_runs(engine=Depends(get_multibagger_engine)):
    try:
        df = engine.list_runs()
        return {'ok': True, 'data': {'items': df.to_dict(orient='records')}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/results/{run_id}')
def results(run_id: str, limit: int = 100, engine=Depends(get_multibagger_engine)):
    try:
        df = engine.results(run_id, limit=limit)
        return {'ok': True, 'data': {'items': df.to_dict(orient='records')}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/events/{run_id}')
def events(run_id: str, limit: int = 200, engine=Depends(get_multibagger_engine)):
    try:
        df = engine.events(run_id, limit=limit)
        return {'ok': True, 'data': {'items': df.to_dict(orient='records')}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/schema/export')
def export_schema(engine=Depends(get_multibagger_engine)):
    try:
        engine.export_schema()
        return {'ok': True, 'data': {'schema_dir': str(engine.paths.schema_dir)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
