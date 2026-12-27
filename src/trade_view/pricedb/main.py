# -*- coding: utf-8 -*-
"""FastAPI 入口：统一价格库"""
from __future__ import annotations

import io
import json
import math
import threading
from contextlib import asynccontextmanager
from typing import Any, Literal

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import adapters, db
from .config import FREQ_LABEL, STATIC_DIR

PAGES = {"/": "index.html", "/query": "query.html", "/sources": "sources.html"}
_SYNC_LOCK = threading.Lock()


def _sanitize(o: Any) -> Any:
    """NaN/NaT/inf/numpy 标量 → JSON 合法值（DuckDB 出的 NULL 混进 dict 时必需）"""
    if isinstance(o, dict):
        return {k: _sanitize(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_sanitize(v) for v in o]
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, pd.Timestamp) or hasattr(o, "isoformat"):
        return str(o)[:10] if len(str(o)) >= 10 else str(o)
    return o


class SafeJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return json.dumps(_sanitize(content), ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")


@asynccontextmanager
async def lifespan(app: FastAPI):
    c = db.conn()
    for spec in adapters.all_specs():
        db.upsert_source(c, spec.source, spec.label, spec.note, spec.homepage)
    c.close()
    yield


app = FastAPI(title="统一价格库", version="1.0", lifespan=lifespan,
              default_response_class=SafeJSONResponse)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _ids(s: str | None) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


# ------------------------------------------------------------------ 元数据
@app.get("/api/health")
def health():
    c = db.conn(read_only=True)
    try:
        return {"status": "ok", "rows": db._one(c, "SELECT COUNT(*) FROM quote")[0],
                "series": db._one(c, "SELECT COUNT(*) FROM series")[0]}
    finally:
        c.close()


@app.get("/api/sources")
def api_sources():
    c = db.conn(read_only=True)
    try:
        rows = db.list_sources(c)
        for r in rows:
            r["fields"] = adapters.get(r["source"]).spec.fields if r["source"] in adapters.ADAPTERS else []
            r["freq_label"] = FREQ_LABEL.get(r.get("freq") or "", "")
        return rows
    finally:
        c.close()


@app.get("/api/series")
def api_series(source: str | None = None, freq: str | None = None,
               category: str | None = None, q: str | None = None, limit: int | None = None):
    c = db.conn(read_only=True)
    try:
        return db.list_series(c, source, freq, category, q, limit)
    finally:
        c.close()


@app.get("/api/categories")
def api_categories(source: str | None = None):
    c = db.conn(read_only=True)
    try:
        sql, args = "SELECT category, COUNT(*) n FROM series WHERE 1=1", []
        if source:
            sql += " AND source = ?"
            args.append(source)
        sql += " GROUP BY 1 ORDER BY n DESC"
        return c.execute(sql, args).df().to_dict("records")
    finally:
        c.close()


# ------------------------------------------------------------------ 数据
@app.get("/api/wide")
def api_wide(ids: str, start: str | None = None, end: str | None = None,
             align: Literal["raw", "m", "q", "a"] = "raw",
             transform: Literal["none", "index", "yoy", "mom"] = "none"):
    idl = _ids(ids)
    if not idl:
        raise HTTPException(status_code=400, detail="ids 为空")
    c = db.conn(read_only=True)
    try:
        return db.wide(c, idl, start, end, align, transform)
    finally:
        c.close()


@app.get("/api/latest")
def api_latest(ids: str | None = None, source: str | None = None, limit: int = 400):
    c = db.conn(read_only=True)
    try:
        return db.latest(c, _ids(ids) or None, source, limit)
    finally:
        c.close()


@app.get("/api/stats")
def api_stats(ids: str, start: str | None = None, end: str | None = None):
    idl = _ids(ids)
    c = db.conn(read_only=True)
    try:
        meta = db.series_meta(c, idl)
        out = []
        for sid in idl:
            s = db.stats(c, sid, start, end)
            m = meta.get(sid, {})
            s.update({"name": m.get("name"), "source": m.get("source"), "unit": m.get("unit"),
                      "freq": m.get("freq"), "category": m.get("category")})
            out.append(s)
        return out
    finally:
        c.close()


@app.get("/api/export")
def api_export(ids: str, start: str | None = None, end: str | None = None,
               align: Literal["raw", "m", "q", "a"] = "raw",
               transform: Literal["none", "index", "yoy", "mom"] = "none",
               fmt: Literal["csv", "xlsx"] = "csv"):
    idl = _ids(ids)
    if not idl:
        raise HTTPException(status_code=400, detail="ids 为空")
    c = db.conn(read_only=True)
    try:
        w = db.wide(c, idl, start, end, align, transform)
    finally:
        c.close()
    if not w["series"]:
        raise HTTPException(status_code=404, detail="无数据")
    df = pd.DataFrame({s["id"]: s["data"] for s in w["series"]})
    df.insert(0, "date", w["dates"])
    if fmt == "csv":
        buf = io.StringIO()
        df.to_csv(buf, index=False, encoding="utf-8-sig")
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                                 headers={"Content-Disposition": 'attachment; filename="pricedb.csv"'})
    b = io.BytesIO()
    df.to_excel(b, index=False, engine="openpyxl")
    b.seek(0)
    return StreamingResponse(
        b, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="pricedb.xlsx"'})


# ------------------------------------------------------------------ 同步
@app.post("/api/sync")
def api_sync(source: str, mode: Literal["incr", "full"] = "incr",
             start: str | None = None, end: str | None = None, limit: int | None = None,
             since: str | None = None):
    if source not in adapters.ADAPTERS:
        raise HTTPException(status_code=404, detail=f"未知数据源：{source}")
    if not _SYNC_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="已有同步任务在运行")
    c = None
    try:
        c = db.conn()
        ad = adapters.get(source)
        kw = {}
        if start:
            kw["start"] = start
        if end:
            kw["end"] = end
        if limit:
            kw["limit"] = limit
        if since:
            kw["since"] = since
        res = ad.sync(c, mode=mode, **kw)
    finally:
        try:
            if c is not None:
                c.close()
        finally:
            _SYNC_LOCK.release()
    if res.get("status") == "failed":
        raise HTTPException(status_code=502, detail=res)
    return res


@app.get("/api/sync/status")
def api_status():
    c = db.conn(read_only=True)
    try:
        return db.status(c)
    finally:
        c.close()


@app.post("/api/admin/refresh-bounds")
def api_refresh_bounds():
    if not _SYNC_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="已有同步任务在运行")
    c = None
    try:
        c = db.conn()
        return {"status": "ok",
                "series_with_bounds": db.refresh_bounds(c),
                "categories": db.normalize_all_categories(c)}
    finally:
        try:
            if c is not None:
                c.close()
        finally:
            _SYNC_LOCK.release()


# ------------------------------------------------------------------ 页面
@app.get("/")
def serve_index():
    return FileResponse(STATIC_DIR / PAGES["/"])


@app.get("/{page}")
def serve_page(page: str):
    if f"/{page}" in PAGES:
        return FileResponse(STATIC_DIR / PAGES[f"/{page}"])
    return JSONResponse({"detail": "not found"}, status_code=404)
