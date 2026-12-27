from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from trade_view.server.deps import get_stocklang_engine

router = APIRouter()


class BuildReq(BaseModel):
    symbols: list[str] | None = None
    as_of_date: str | None = None
    min_history: int = 80
    workers: int = 0
    show_progress: bool = False


class QueryReq(BaseModel):
    text: str
    as_of_date: str | None = None
    limit: int = 30


class AskReq(BaseModel):
    symbol: str
    question: str
    as_of_date: str | None = None


class EvalReq(BaseModel):
    symbol: str
    strategy_name: str
    as_of_date: str | None = None


class ScreenReq(BaseModel):
    strategy_name: str
    as_of_date: str | None = None
    limit: int = 30


class CompareReq(BaseModel):
    symbols: list[str]
    question: str
    as_of_date: str | None = None


class BacktestReq(BaseModel):
    strategy_name: str
    start_date: str
    end_date: str
    hold_days: int = 5


class SQLReq(BaseModel):
    sql: str


class WorkspaceReadReq(BaseModel):
    path: str


class WorkspaceWriteReq(BaseModel):
    path: str
    content: str



@router.post('/init')
def init(engine=Depends(get_stocklang_engine)):
    try:
        engine.paths.ensure()
        return {'ok': True, 'data': {'data_dir': str(engine.paths.data_dir), 'duckdb_path': str(engine.paths.duckdb_path)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/build/features')
def build_features(req: BuildReq, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.build_feature_snapshot(symbols=req.symbols, min_history=req.min_history, workers=req.workers, show_progress=req.show_progress)
        return {'ok': True, 'data': {'rows': len(df)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/build/segments')
def build_segments(req: BuildReq, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.build_segments(symbols=req.symbols, min_history=req.min_history, workers=req.workers, show_progress=req.show_progress)
        return {'ok': True, 'data': {'rows': len(df)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/build/signals')
def build_signals(req: BuildReq, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.build_strategy_signals(symbols=req.symbols, as_of_date=req.as_of_date)
        return {'ok': True, 'data': {'rows': len(df)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/build/profiles')
def build_profiles(req: BuildReq, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.build_language_profiles(symbols=req.symbols, as_of_date=req.as_of_date)
        return {'ok': True, 'data': {'rows': len(df)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/stocks/{symbol}/profile')
def stock_profile(symbol: str, as_of_date: str | None = None, engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.get_stock_profile(symbol, as_of_date=as_of_date)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/stocks/{symbol}/segments')
def stock_segments(symbol: str, limit: int = 10, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.repo.query_df('SELECT * FROM price_segment WHERE symbol = ? ORDER BY end_date DESC LIMIT ?', [str(symbol).zfill(6), limit])
        return {'ok': True, 'data': {'items': df.to_dict(orient='records')}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/stocks/explain')
def stock_explain(req: AskReq, engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.explain_stock(req.symbol, req.question, as_of_date=req.as_of_date)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/stocks/compare')
def compare_stocks(req: CompareReq, engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.compare_stocks(req.symbols, req.question, as_of_date=req.as_of_date)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/query/language')
def query_language(req: QueryReq, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.search_stocks_by_language(req.text, as_of_date=req.as_of_date, limit=req.limit)
        return {'ok': True, 'data': {'items': df.to_dict(orient='records')}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/strategies/evaluate')
def evaluate_strategy(req: EvalReq, engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.evaluate_strategy(req.symbol, req.strategy_name, as_of_date=req.as_of_date)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/strategies/screen')
def screen_strategy(req: ScreenReq, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.screen_by_strategy(req.strategy_name, as_of_date=req.as_of_date, limit=req.limit)
        return {'ok': True, 'data': {'items': df.to_dict(orient='records')}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/strategies/backtest')
def backtest_strategy(req: BacktestReq, engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.backtest_strategy(req.strategy_name, req.start_date, req.end_date, hold_days=req.hold_days)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/catalog')
def catalog(engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.repo.catalog()}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/schema/{table_name}')
def schema(table_name: str, engine=Depends(get_stocklang_engine)):
    try:
        catalog = engine.repo.catalog()
        for table in catalog['tables']:
            if table['table_name'] == table_name:
                return {'ok': True, 'data': table}
        raise HTTPException(status_code=404, detail='table not found')
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))



@router.post('/schema/export')
def export_schema(engine=Depends(get_stocklang_engine)):
    try:
        engine.export_schema()
        return {'ok': True, 'data': {'schema_dir': str(engine.paths.schema_dir)}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/sql/readonly')
def sql_readonly(req: SQLReq, engine=Depends(get_stocklang_engine)):
    try:
        df = engine.run_sql_readonly(req.sql)
        return {'ok': True, 'data': {'items': df.to_dict(orient='records')}}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/workspace/read')
def workspace_read(req: WorkspaceReadReq, engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.read_workspace_file(req.path)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/workspace/write')
def workspace_write(req: WorkspaceWriteReq, engine=Depends(get_stocklang_engine)):
    try:
        return {'ok': True, 'data': engine.write_workspace_file(req.path, req.content)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/stocks/ask')
def stocklang_ask_alias(req: AskReq, engine=Depends(get_stocklang_engine)):
    return {'ok': True, 'deprecated': True, 'data': engine.explain_stock(req.symbol, req.question, as_of_date=req.as_of_date)}
