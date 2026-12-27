# -*- coding: utf-8 -*-
"""统一价格库 DuckDB 层

设计要点
--------
1. 只有两张事实表：
   · series —— 元数据（一个"可画线的对象"= 源 + 代码 + 字段）
   · quote  —— (series_id, date, value)，所有源、所有频率都落这一张表
2. 频率不同不拆表：月频/年频把"期间起始日"当日期（1960M01→1960-01-01），
   查询时用 date_trunc 重采样对齐（raw / month / quarter / year）。
3. 主键 (series_id, date) 一律 upsert —— 各源都会回改历史值，"增量"必须覆盖而非追加。
"""
from __future__ import annotations

import datetime as dt
from typing import Iterable

import duckdb
import pandas as pd

from . import config
from .config import guess_category, normalize_category

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    source    VARCHAR PRIMARY KEY,
    label     VARCHAR,
    note      VARCHAR,
    homepage  VARCHAR,
    added_at  TIMESTAMP
);

CREATE TABLE IF NOT EXISTS series (
    series_id VARCHAR PRIMARY KEY,     -- source:code.field
    source    VARCHAR NOT NULL,
    code      VARCHAR NOT NULL,
    field     VARCHAR NOT NULL,
    freq      VARCHAR NOT NULL,        -- D / M / A
    name      VARCHAR,
    unit      VARCHAR,
    category  VARCHAR,
    exchange  VARCHAR,
    extra     VARCHAR,                 -- JSON 字符串，留给各源的私有信息
    first_date DATE,
    last_date  DATE,
    n_obs      INTEGER
);

CREATE TABLE IF NOT EXISTS quote (
    series_id VARCHAR NOT NULL,
    date      DATE    NOT NULL,
    value     DOUBLE,
    PRIMARY KEY (series_id, date)
);

CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER, started_at TIMESTAMP, finished_at TIMESTAMP,
    status VARCHAR, source VARCHAR, mode VARCHAR,
    rows_fetched INTEGER, rows_inserted INTEGER, rows_updated INTEGER,
    latest_date DATE, message VARCHAR,
    PRIMARY KEY (id)
);

CREATE SEQUENCE IF NOT EXISTS seq_sync START 1;
"""

ALIGN_UNIT = {"m": "month", "q": "quarter", "a": "year"}


def conn(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(str(config.DATA_DIR / "pricedb.duckdb"))
    if not read_only:
        c.execute(SCHEMA)
    return c


# ------------------------------------------------------------------ 助手
def _exec(c, sql, args=None) -> None:
    """DuckDB execute() 留下未耗尽的结果集，混用 register() 前必须 fetch 掉。"""
    c.execute(sql, args or []).fetchall()


def _rows(c, sql, args=None) -> list:
    return c.execute(sql, args or []).fetchall()


def _one(c, sql, args=None):
    r = _rows(c, sql, args)
    return r[0] if r else None


# ------------------------------------------------------------------ 写入
def upsert_source(c, source: str, label: str, note: str = "", homepage: str = "") -> None:
    _exec(c, """
        INSERT INTO sources (source, label, note, homepage, added_at)
        VALUES (?, ?, ?, ?, now())
        ON CONFLICT (source) DO UPDATE SET label = excluded.label,
            note = excluded.note, homepage = excluded.homepage
    """, [source, label, note, homepage])


def upsert_series(c, df: pd.DataFrame) -> int:
    """df 需要列：series_id, source, code, field, freq, name, unit, category, exchange, extra"""
    if df is None or df.empty:
        return 0
    d = df.copy()
    for col, default in (("unit", ""), ("category", ""), ("exchange", ""), ("extra", ""), ("name", "")):
        if col not in d.columns:
            d[col] = default
    d["category"] = d["category"].fillna("")
    d["category"] = [normalize_category(c, n) for c, n in zip(d["category"], d["name"].fillna(""))]
    d = d[["series_id", "source", "code", "field", "freq", "name", "unit", "category", "exchange", "extra"]]
    d = d.drop_duplicates("series_id")
    c.register("df_s", d)
    _exec(c, """
        INSERT INTO series (series_id, source, code, field, freq, name, unit, category, exchange, extra)
        SELECT series_id, source, code, field, freq, name, unit, category, exchange, extra FROM df_s
        ON CONFLICT (series_id) DO UPDATE SET
            name = excluded.name, unit = excluded.unit, category = excluded.category,
            exchange = excluded.exchange, extra = excluded.extra
    """)
    c.unregister("df_s")
    return len(d)


def upsert_quotes(c, df: pd.DataFrame) -> tuple[int, int]:
    """df: series_id, date, value。返回 (新增, 更新)。按 200k 行分批，避免一次注册过大。"""
    if df is None or df.empty:
        return 0, 0
    d = df[["series_id", "date", "value"]].copy()
    d["date"] = pd.to_datetime(d["date"]).dt.date
    d = d.dropna(subset=["value"]).drop_duplicates(["series_id", "date"])

    ins = upd = 0
    BATCH = 200_000
    for i in range(0, len(d), BATCH):
        chunk = d.iloc[i:i + BATCH]
        c.register("df_q", chunk)
        existing = _rows(c, """
            SELECT q.series_id, q.date FROM quote q
            JOIN df_q n ON n.series_id = q.series_id AND n.date = q.date
        """)
        upd += len(existing)
        ins += len(chunk) - len(existing)
        _exec(c, """
            INSERT INTO quote (series_id, date, value)
            SELECT series_id, date, value FROM df_q
            ON CONFLICT (series_id, date) DO UPDATE SET value = excluded.value
        """)
        c.unregister("df_q")
    return ins, upd


def refresh_bounds(c, series_ids: Iterable[str] | None = None) -> int:
    """重算每系列的 first/last/n_obs。必须在 series 元数据与 quote 都写完之后调用。"""
    if series_ids is None:
        _exec(c, """
            UPDATE series AS s SET first_date = a.mn, last_date = a.mx, n_obs = a.n
            FROM (SELECT series_id, MIN(date) AS mn, MAX(date) AS mx, COUNT(*) AS n
                  FROM quote GROUP BY series_id) AS a
            WHERE s.series_id = a.series_id
        """)
    else:
        ids = list(series_ids)
        if not ids:
            return 0
        ph = ",".join(["?"] * len(ids))
        _exec(c, f"""
            UPDATE series AS s SET first_date = a.mn, last_date = a.mx, n_obs = a.n
            FROM (SELECT series_id, MIN(date) AS mn, MAX(date) AS mx, COUNT(*) AS n
                  FROM quote WHERE series_id IN ({ph}) GROUP BY series_id) AS a
            WHERE s.series_id = a.series_id
        """, ids)
    return _one(c, "SELECT COUNT(*) FROM series WHERE n_obs IS NOT NULL")[0]


def normalize_all_categories(c) -> int:
    """把已有的英文/别名品类统一成中文（迁移或新增源之后跑一次）"""
    from .config import CATEGORY_ALIAS
    for old, new in CATEGORY_ALIAS.items():
        _exec(c, "UPDATE series SET category = ? WHERE lower(category) = ?", [new, old])
    return _one(c, "SELECT COUNT(DISTINCT category) FROM series")[0]


# ------------------------------------------------------------------ 同步日志
def log_start(c, source: str, mode: str) -> int:
    sid = _one(c, "SELECT nextval('seq_sync')")[0]
    _exec(c, "INSERT INTO sync_log (id, started_at, status, source, mode) VALUES (?, now(), 'running', ?, ?)",
          [sid, source, mode])
    return sid


def log_finish(c, sid: int, status: str, fetched: int, ins: int, upd: int, latest, msg: str = "") -> None:
    _exec(c, """UPDATE sync_log SET finished_at = now(), status = ?, rows_fetched = ?,
                rows_inserted = ?, rows_updated = ?, latest_date = ?, message = ? WHERE id = ?""",
          [status, fetched, ins, upd, latest, msg, sid])


# ------------------------------------------------------------------ 查询
def list_sources(c) -> list[dict]:
    df = c.execute("""
        SELECT s.source, s.label, s.note, s.homepage,
               COUNT(DISTINCT se.series_id) AS n_series,
               SUM(se.n_obs) AS n_obs, MAX(se.last_date) AS last_date
        FROM sources s LEFT JOIN series se ON se.source = s.source
        GROUP BY s.source, s.label, s.note, s.homepage ORDER BY n_obs DESC NULLS LAST
    """).df()
    for col in ("last_date",):
        if col in df.columns:
            df[col] = df[col].astype(str).str.slice(0, 10).replace("NaT", None)
    return df.to_dict("records")


def list_series(c, source: str | None = None, freq: str | None = None,
                category: str | None = None, q: str | None = None, limit: int | None = None) -> list[dict]:
    sql = ["SELECT * FROM series WHERE 1=1"]
    args: list = []
    if source:
        srcs = source.split(",")
        sql.append(f"AND source IN ({','.join(['?'] * len(srcs))})")
        args += srcs
    if freq:
        sql.append("AND freq = ?"); args.append(freq)
    if category:
        sql.append("AND category = ?"); args.append(category)
    if q:
        sql.append("AND (lower(name) LIKE ? OR lower(code) LIKE ? OR lower(series_id) LIKE ?)")
        args += [f"%{q.lower()}%"] * 3
    sql.append("ORDER BY source, category, code, field")
    if limit:
        sql.append("LIMIT ?"); args.append(int(limit))
    df = c.execute(" ".join(sql), args).df()
    for col in ("first_date", "last_date"):
        if col in df.columns:
            df[col] = df[col].astype(str).str.slice(0, 10).replace("NaT", None)
    return df.to_dict("records")


def series_meta(c, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    ph = ",".join(["?"] * len(ids))
    df = c.execute(f"SELECT * FROM series WHERE series_id IN ({ph})", ids).df()
    return {r["series_id"]: r for r in df.to_dict("records")}


def values(c, ids: list[str], start: str | None = None, end: str | None = None,
           align: str = "raw") -> pd.DataFrame:
    """返回长表 series_id, date, value；align=m/q/a 时按期间取期末值。"""
    if not ids:
        return pd.DataFrame(columns=["series_id", "date", "value"])
    ph = ",".join(["?"] * len(ids))
    args: list = list(ids)
    where = f"WHERE series_id IN ({ph})"
    if start:
        where += " AND date >= ?"; args.append(pd.to_datetime(start).date())
    if end:
        where += " AND date <= ?"; args.append(pd.to_datetime(end).date())

    if align in ALIGN_UNIT:
        unit = ALIGN_UNIT[align]
        df = c.execute(f"""
            SELECT series_id, date_trunc('{unit}', date)::DATE AS date,
                   arg_max(value, date) AS value
            FROM quote {where} GROUP BY 1, 2 ORDER BY 1, 2
        """, args).df()
    else:
        df = c.execute(f"SELECT series_id, date, value FROM quote {where} ORDER BY 1, 2", args).df()
    if not df.empty:
        df["date"] = df["date"].astype(str).str.slice(0, 10)
    return df


def wide(c, ids: list[str], start: str | None = None, end: str | None = None,
         align: str = "raw", transform: str = "none") -> dict:
    """transform: none | index（首值=100） | yoy（同比%） | mom（环比%）"""
    df = values(c, ids, start, end, align)
    if df.empty:
        return {"dates": [], "series": []}
    meta = series_meta(c, ids)
    dates = sorted(df["date"].unique())
    out = []
    for sid, g in df.groupby("series_id"):
        m = meta.get(sid, {})
        s = g.set_index("date")["value"].astype(float).reindex(dates)
        if transform == "index":
            base = s.dropna()
            base_v = float(base.iloc[0]) if len(base) else None
            s = s / base_v * 100 if base_v else s
        elif transform in ("yoy", "mom"):
            # 同比按自然年位移，环比按上一期；频率不同一视同仁
            lag = 12 if transform == "yoy" else 1
            if m.get("freq") == "A":
                lag = 1
            elif m.get("freq") == "D" and transform == "yoy":
                lag = 244            # 约一年交易日
            s = s.pct_change(lag) * 100
        out.append({
            "id": sid, "source": m.get("source"), "code": m.get("code"), "field": m.get("field"),
            "name": m.get("name") or sid, "unit": m.get("unit") or "", "freq": m.get("freq"),
            "category": m.get("category"),
            "data": [None if pd.isna(v) else round(float(v), 6) for v in s.tolist()],
        })
    return {"dates": dates, "series": out}


def latest(c, ids: list[str] | None = None, source: str | None = None, limit: int = 400) -> list[dict]:
    where, args = "WHERE 1=1", []
    if ids:
        where += f" AND q.series_id IN ({','.join(['?'] * len(ids))})"
        args += ids
    if source:
        where += " AND s.source = ?"
        args.append(source)
    df = c.execute(f"""
        WITH last AS (
            SELECT q.series_id, MAX(q.date) AS d FROM quote q
            JOIN series s ON s.series_id = q.series_id {where} GROUP BY q.series_id
        )
        SELECT q.series_id, s.name, s.unit, s.freq, s.source, s.category, q.date, q.value
        FROM quote q JOIN last l ON l.series_id = q.series_id AND l.d = q.date
        JOIN series s ON s.series_id = q.series_id
        ORDER BY s.source, s.category, s.code
        LIMIT {int(limit)}
    """, args).df()
    if df.empty:
        return []
    df["date"] = df["date"].astype(str).str.slice(0, 10)
    return df.to_dict("records")


def stats(c, sid: str, start: str | None = None, end: str | None = None) -> dict:
    df = values(c, [sid], start, end)
    if df.empty:
        return {"id": sid, "n": 0}
    df = df.sort_values("date")
    p = df["value"].astype(float)
    chg = p.pct_change().dropna()
    fv, lv = float(p.iloc[0]), float(p.iloc[-1])
    return {
        "id": sid, "n": int(len(p)),
        "first_date": str(df["date"].iloc[0]), "last_date": str(df["date"].iloc[-1]),
        "first_value": fv, "last_value": lv,
        "range_chg": None if not fv else (lv / fv - 1) * 100,
        "mean": float(p.mean()), "min": float(p.min()), "max": float(p.max()),
        "vol": None if chg.empty else float(chg.std() * 100),
    }


def overview(c) -> dict:
    rows = _one(c, "SELECT COUNT(*) FROM quote")[0]
    n_series = _one(c, "SELECT COUNT(*) FROM series")[0]
    n_src = _one(c, "SELECT COUNT(*) FROM sources")[0]
    latest = _one(c, "SELECT MAX(date) FROM quote")[0]
    by_src = c.execute("""
        SELECT s.source, s.label, COUNT(DISTINCT se.series_id) n, SUM(se.n_obs) obs
        FROM sources s LEFT JOIN series se ON se.source = s.source
        GROUP BY 1,2 ORDER BY obs DESC NULLS LAST
    """).df().to_dict("records")
    by_freq = c.execute("SELECT freq, COUNT(*) n FROM series GROUP BY 1 ORDER BY 1").df().to_dict("records")
    by_cat = c.execute("SELECT category, COUNT(*) n FROM series GROUP BY 1 ORDER BY n DESC").df().to_dict("records")
    return {"rows": rows, "series": n_series, "sources": n_src,
            "latest": str(latest)[:10] if latest else None,
            "by_source": by_src, "by_freq": by_freq, "by_category": by_cat}


def status(c) -> dict:
    hist = c.execute("""SELECT id, started_at, finished_at, status, source, mode,
                               rows_fetched, rows_inserted, rows_updated, latest_date, message
                        FROM sync_log ORDER BY id DESC LIMIT 12""").df()
    return {"overview": overview(c), "history": hist.to_dict("records")}
