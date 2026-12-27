# -*- coding: utf-8 -*-
"""akshare 三条线：现货基差 / 主力连续 / 上金所

三个适配器共享同一套抓取代码，只在字段与抓取接口上不同：
  ak.spot  futures_spot_price_daily  → spot / dominant / basis / basis_rate
  ak.fut   futures_main_sina         → close / open / high / low / volume / open_interest
  ak.sge   spot_hist_sge             → close / open / high / low
"""
from __future__ import annotations

import datetime as dt
import time
import traceback
import warnings

import pandas as pd

warnings.filterwarnings("ignore")

from .. import db
from ..config import guess_category, series_id
from .base import Adapter, SourceSpec

SLEEP = 0.4


def _ak():
    import akshare as ak
    return ak


def _chunks(start: dt.date, end: dt.date, days: int = 45):
    s = start
    while s <= end:
        e = min(s + dt.timedelta(days=days), end)
        yield s, e
        s = e + dt.timedelta(days=1)


# ------------------------------------------------------------------ 现货基差
class AkSpotAdapter(Adapter):
    spec = SourceSpec(
        source="ak.spot", label="生意社 现货基差（akshare）",
        note="54 个品种的现货价 + 主力合约价 + 基差 + 基差率，日频",
        homepage="https://www.100ppi.com/sf/",
        fields=["spot", "dominant", "basis", "basis_rate"],
    )
    FIELDS = ["spot", "dominant", "basis", "basis_rate"]

    def series_specs(self, c=None) -> list[dict]:
        if c is None:
            return []
        return c.execute("SELECT * FROM series WHERE source = ? ORDER BY code, field",
                         [self.spec.source]).df().to_dict("records")

    def sync(self, c, mode: str = "incr", start: str | None = None, end: str | None = None, **_) -> dict:
        sid = db.log_start(c, self.spec.source, f"{mode}:{start}~{end}")
        t0 = time.time()
        try:
            ak = _ak()
            end_d = pd.to_datetime(end or dt.date.today()).date()
            if start:
                start_d = pd.to_datetime(start).date()
            elif mode == "incr":
                last = db._one(c, "SELECT MAX(q.date) FROM quote q JOIN series s USING (series_id) "
                                  "WHERE s.source = ?", [self.spec.source])
                dd = last[0] if last else None
                start_d = (dd + dt.timedelta(days=1)) if dd else dt.date(2023, 1, 1)
            else:
                start_d = dt.date(2013, 1, 1)

            frames, names, units = [], {}, {}
            fetched = 0
            for a, b in _chunks(start_d, end_d):
                df = None
                for attempt in range(3):
                    try:
                        df = ak.futures_spot_price_daily(start_date=a.strftime("%Y%m%d"),
                                                         end_date=b.strftime("%Y%m%d"))
                        break
                    except Exception:  # noqa: BLE001
                        print(f"[retry] spot {a}~{b}")
                        time.sleep(2 * (attempt + 1))
                if df is None or df.empty:
                    continue
                df = df.rename(columns={"spot_price": "spot", "dominant_contract_price": "dominant",
                                        "dom_basis": "basis", "dom_basis_rate": "basis_rate"})
                df["code"] = df["symbol"].astype(str).str.upper()
                frames.append(df)
                fetched += len(df)
                print(f"[ok] {self.spec.source} {a}→{b} rows={len(df)} 累计={fetched} {time.time()-t0:.0f}s")
                time.sleep(SLEEP)

            if not frames:
                db.log_finish(c, sid, "empty", 0, 0, 0, None, "窗口内无数据")
                return {"status": "empty", "source": self.spec.source}

            all_df = pd.concat(frames, ignore_index=True)
            long = []
            for f in self.FIELDS:
                t = all_df[["code", "date", f]].dropna(subset=[f]).copy()
                t["series_id"] = [series_id(self.spec.source, x, f) for x in t["code"]]
                long.append(t[["series_id", "date", f]].rename(columns={f: "value"}))
            long_df = pd.concat(long, ignore_index=True)

            specs = []
            for code in sorted(all_df["code"].unique()):
                for f in self.FIELDS:
                    specs.append({
                        "series_id": series_id(self.spec.source, code, f),
                        "source": self.spec.source, "code": code, "field": f, "freq": "D",
                        "name": f"{code} {f}", "unit": "元/吨" if f in ("spot", "dominant", "basis") else "%",
                        "category": guess_category(code), "exchange": "生意社", "extra": "",
                    })
            db.upsert_series(c, pd.DataFrame(specs))
            ins, upd = db.upsert_quotes(c, long_df)
            db.refresh_bounds(c, [s["series_id"] for s in specs])
            latest = db._one(c, "SELECT MAX(q.date) FROM quote q JOIN series s USING (series_id) "
                                "WHERE s.source = ?", [self.spec.source])[0]
            db.log_finish(c, sid, "ok", fetched, ins, upd, latest, f"{start_d}~{end_d}")
            return {"status": "ok", "source": self.spec.source, "fetched": fetched,
                    "inserted": ins, "updated": upd, "latest": str(latest)[:10]}
        except Exception as e:  # noqa: BLE001
            db.log_finish(c, sid, "failed", 0, 0, 0, None, f"{type(e).__name__}: {e}")
            traceback.print_exc()
            return {"status": "failed", "error": f"{type(e).__name__}: {e}"}


# ------------------------------------------------------------------ 主力连续
class AkFutAdapter(Adapter):
    spec = SourceSpec(
        source="ak.fut", label="新浪 主力连续（akshare）",
        note="83 个境内品种主力连续，日频 OHLC + 成交量 + 持仓量，2015→今",
        homepage="https://finance.sina.com.cn/futuremarket/",
        fields=["close", "open", "high", "low", "volume", "open_interest"],
    )
    FIELDS = ["close", "open", "high", "low", "volume", "open_interest"]

    def series_specs(self, c=None) -> list[dict]:
        if c is None:
            return []
        return c.execute("SELECT * FROM series WHERE source = ? ORDER BY code, field",
                         [self.spec.source]).df().to_dict("records")

    def sync(self, c, mode: str = "incr", since: str | None = None, limit: int | None = None, **_) -> dict:
        sid = db.log_start(c, self.spec.source, f"{mode}:since={since} limit={limit}")
        t0 = time.time()
        try:
            ak = _ak()
            table = ak.futures_display_main_sina()      # symbol, exchange, name
            items = list(table.itertuples(index=False))
            if limit:
                items = items[:limit]
            long, specs, fetched = [], [], 0
            for it in items:
                sym = str(it.symbol)
                code = sym.rstrip("0").upper() or sym.upper()
                name = str(getattr(it, "name", code))
                try:
                    df = ak.futures_main_sina(symbol=sym,
                                              start_date=(since or "2015-01-01").replace("-", ""),
                                              end_date=dt.date.today().strftime("%Y%m%d"))
                except Exception as e:  # noqa: BLE001
                    print(f"[fail] {sym} {type(e).__name__}: {str(e)[:50]}")
                    time.sleep(SLEEP * 2)
                    continue
                if df is None or df.empty:
                    continue
                df = df.rename(columns={"日期": "date", "开盘价": "open", "最高价": "high",
                                        "最低价": "low", "收盘价": "close",
                                        "成交量": "volume", "持仓量": "open_interest"})
                for f in self.FIELDS:
                    t = df[["date", f]].dropna(subset=[f]).copy()
                    t["series_id"] = series_id(self.spec.source, code, f)
                    long.append(t[["series_id", "date", f]].rename(columns={f: "value"}))
                for f in self.FIELDS:
                    specs.append({
                        "series_id": series_id(self.spec.source, code, f),
                        "source": self.spec.source, "code": code, "field": f, "freq": "D",
                        "name": f"{name} {f}", "unit": {"volume": "手", "open_interest": "手"}.get(f, "元"),
                        "category": guess_category(code), "exchange": str(getattr(it, "exchange", "")),
                        "extra": "",
                    })
                fetched += len(df)
                print(f"[ok] {code:5s} {name:12s} rows={len(df):5d} 累计={fetched:7d} {time.time()-t0:.0f}s")
                time.sleep(SLEEP)

            if not long:
                db.log_finish(c, sid, "empty", 0, 0, 0, None, "无数据")
                return {"status": "empty", "source": self.spec.source}

            db.upsert_series(c, pd.DataFrame(specs))
            ins, upd = db.upsert_quotes(c, pd.concat(long, ignore_index=True))
            db.refresh_bounds(c, [s["series_id"] for s in specs])
            latest = db._one(c, "SELECT MAX(q.date) FROM quote q JOIN series s USING (series_id) "
                                "WHERE s.source = ?", [self.spec.source])[0]
            db.log_finish(c, sid, "ok", fetched, ins, upd, latest, f"品种={len(set(s['code'] for s in specs))}")
            return {"status": "ok", "source": self.spec.source, "fetched": fetched,
                    "inserted": ins, "updated": upd, "latest": str(latest)[:10]}
        except Exception as e:  # noqa: BLE001
            db.log_finish(c, sid, "failed", 0, 0, 0, None, f"{type(e).__name__}: {e}")
            traceback.print_exc()
            return {"status": "failed", "error": f"{type(e).__name__}: {e}"}


# ------------------------------------------------------------------ 上金所
class AkSgeAdapter(Adapter):
    spec = SourceSpec(
        source="ak.sge", label="上海黄金交易所（akshare）",
        note="Au99.99 / Au99.95 / Au100g / Au(T+D) / Ag(T+D) 日频现货",
        homepage="https://www.sge.com.cn/",
        fields=["close", "open", "high", "low"],
    )
    FIELDS = ["close", "open", "high", "low"]
    SYMBOLS = ["Au99.99", "Au99.95", "Au100g", "Au(T+D)", "Ag(T+D)"]

    def series_specs(self, c=None) -> list[dict]:
        if c is None:
            return []
        return c.execute("SELECT * FROM series WHERE source = ? ORDER BY code, field",
                         [self.spec.source]).df().to_dict("records")

    def sync(self, c, mode: str = "incr", symbols: list[str] | None = None, **_) -> dict:
        sid = db.log_start(c, self.spec.source, mode)
        try:
            ak = _ak()
            long, specs, fetched = [], [], 0
            for sym in (symbols or self.SYMBOLS):
                try:
                    df = ak.spot_hist_sge(symbol=sym)
                except Exception as e:  # noqa: BLE001
                    print(f"[fail] sge {sym} {type(e).__name__}")
                    continue
                if df is None or df.empty:
                    continue
                for f in self.FIELDS:
                    if f not in df.columns:
                        continue
                    t = df[["date", f]].dropna(subset=[f]).copy()
                    t["series_id"] = series_id(self.spec.source, sym, f)
                    long.append(t[["series_id", "date", f]].rename(columns={f: "value"}))
                for f in self.FIELDS:
                    specs.append({
                        "series_id": series_id(self.spec.source, sym, f),
                        "source": self.spec.source, "code": sym, "field": f, "freq": "D",
                        "name": f"上金所 {sym} {f}", "unit": "元/克",
                        "category": "贵金属", "exchange": "上海黄金交易所", "extra": "",
                    })
                fetched += len(df)
                print(f"[ok] sge {sym:9s} rows={len(df)}")
                time.sleep(SLEEP)

            if not long:
                db.log_finish(c, sid, "empty", 0, 0, 0, None, "无数据")
                return {"status": "empty", "source": self.spec.source}
            db.upsert_series(c, pd.DataFrame(specs))
            ins, upd = db.upsert_quotes(c, pd.concat(long, ignore_index=True))
            db.refresh_bounds(c, [s["series_id"] for s in specs])
            latest = db._one(c, "SELECT MAX(q.date) FROM quote q JOIN series s USING (series_id) "
                                "WHERE s.source = ?", [self.spec.source])[0]
            db.log_finish(c, sid, "ok", fetched, ins, upd, latest, "")
            return {"status": "ok", "source": self.spec.source, "fetched": fetched,
                    "inserted": ins, "updated": upd, "latest": str(latest)[:10]}
        except Exception as e:  # noqa: BLE001
            db.log_finish(c, sid, "failed", 0, 0, 0, None, f"{type(e).__name__}: {e}")
            traceback.print_exc()
            return {"status": "failed", "error": f"{type(e).__name__}: {e}"}
