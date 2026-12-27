from __future__ import annotations

from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from trade_view.stocklang.services import StockLanguageEngine

app = FastAPI(title="stocklang-v3", version="0.1.0")


def get_engine(data_dir: str | None = None) -> StockLanguageEngine:
    base = data_dir or "."
    return StockLanguageEngine(base)


class QueryReq(BaseModel):
    data_dir: str
    text: str
    as_of_date: str | None = None
    limit: int = 30


class AskReq(BaseModel):
    data_dir: str
    symbol: str
    question: str
    as_of_date: str | None = None


class StrategyReq(BaseModel):
    data_dir: str
    symbol: str
    strategy_name: str
    as_of_date: str | None = None


class ScreenReq(BaseModel):
    data_dir: str
    strategy_name: str
    as_of_date: str | None = None
    limit: int = 30


class BacktestReq(BaseModel):
    data_dir: str
    strategy_name: str
    start_date: str
    end_date: str
    hold_days: int = 5


class SQLReq(BaseModel):
    data_dir: str
    sql: str


class WorkspaceReadReq(BaseModel):
    data_dir: str
    path: str


class WorkspaceWriteReq(BaseModel):
    data_dir: str
    path: str
    content: str


@app.get('/healthz')
def healthz():
    return {"status": "ok"}


@app.get('/stock/{symbol}/profile')
def stock_profile(symbol: str, data_dir: str, as_of_date: str | None = None):
    try:
        return get_engine(data_dir).get_stock_profile(symbol, as_of_date=as_of_date)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get('/stock/{symbol}/segments')
def stock_segments(symbol: str, data_dir: str, limit: int = 10):
    try:
        engine = get_engine(data_dir)
        df = engine.repo.query_df("SELECT * FROM price_segment WHERE symbol = ? ORDER BY end_date DESC LIMIT ?", [str(symbol).zfill(6), limit])
        return {"items": df.to_dict(orient="records")}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/stock/ask')
def stock_ask(req: AskReq):
    try:
        return get_engine(req.data_dir).ask_stock(req.symbol, req.question, as_of_date=req.as_of_date)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/query/language')
def query_language(req: QueryReq):
    try:
        df = get_engine(req.data_dir).search_stocks_by_language(req.text, as_of_date=req.as_of_date, limit=req.limit)
        return {"items": df.to_dict(orient="records")}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/strategy/evaluate')
def evaluate_strategy(req: StrategyReq):
    try:
        return get_engine(req.data_dir).evaluate_strategy(req.symbol, req.strategy_name, as_of_date=req.as_of_date)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/strategy/screen')
def strategy_screen(req: ScreenReq):
    try:
        df = get_engine(req.data_dir).screen_by_strategy(req.strategy_name, as_of_date=req.as_of_date, limit=req.limit)
        return {"items": df.to_dict(orient="records")}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/strategy/backtest')
def strategy_backtest(req: BacktestReq):
    try:
        return get_engine(req.data_dir).backtest_strategy(req.strategy_name, req.start_date, req.end_date, hold_days=req.hold_days)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get('/catalog')
def catalog(data_dir: str):
    try:
        return get_engine(data_dir).repo.catalog()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get('/schema/{table_name}')
def schema(table_name: str, data_dir: str):
    try:
        engine = get_engine(data_dir)
        catalog = engine.repo.catalog()
        for table in catalog["tables"]:
            if table["table_name"] == table_name:
                return table
        raise HTTPException(status_code=404, detail="table not found")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/sql/readonly')
def sql_readonly(req: SQLReq):
    try:
        df = get_engine(req.data_dir).run_sql_readonly(req.sql)
        return {"items": df.to_dict(orient="records")}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/workspace/read')
def workspace_read(req: WorkspaceReadReq):
    try:
        return get_engine(req.data_dir).read_workspace_file(req.path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post('/workspace/write')
def workspace_write(req: WorkspaceWriteReq):
    try:
        return get_engine(req.data_dir).write_workspace_file(req.path, req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
