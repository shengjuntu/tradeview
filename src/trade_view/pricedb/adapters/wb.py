# -*- coding: utf-8 -*-
"""世界银行 Pink Sheet（月度 + 年度）适配器

源：worldbank-commodities 包（自动发现 CMO-Historical-Data-Monthly.xlsx）
序列：wb:{commodity_slug}.monthly / wb:{commodity_slug}.annual，共 ~71 商品
"""
from __future__ import annotations

import datetime as dt
import traceback

import pandas as pd

from .. import db
from .. import config
from ..config import guess_category, series_id, slug
from .base import Adapter, SourceSpec


class WorldBankAdapter(Adapter):
    spec = SourceSpec(
        source="wb", label="世界银行 Pink Sheet",
        note="71 种大宗商品月/年度价格，1960→今；月频与年频各一条序列",
        homepage="https://www.worldbank.org/en/research/commodity-markets",
        fields=["monthly", "annual"],
    )

    FREQ_OF = {"monthly": "M", "annual": "A"}

    def _client(self):
        from worldbank_commodities import WorldBankCommodities
        return WorldBankCommodities(cache_dir=str(config.DATA_DIR / "cache"), cache_ttl_hours=12.0)

    # ------------------------------------------------------------ 抓取
    def sync(self, c, mode: str = "incr", freq: str | None = None, **_) -> dict:
        freqs = [freq] if freq else ["monthly", "annual"]
        sid = db.log_start(c, self.spec.source, f"{mode}:{','.join(freqs)}")
        try:
            cli = self._client()
            total_fetch = total_ins = total_upd = 0
            frame = []
            for f in freqs:
                meta = cli.list_commodities(f)          # commodity, unit
                specs = self._specs_from_meta(meta, f)
                db.upsert_series(c, specs)

                start = None
                if mode == "incr":
                    last = db._one(c, "SELECT MAX(q.date) FROM quote q JOIN series s USING (series_id) "
                                      "WHERE s.source = ? AND s.freq = ?", [self.spec.source, self.FREQ_OF[f]])
                    if last and last[0]:
                        start = (last[0].replace(day=1) - dt.timedelta(days=365)).strftime("%Y-%m-%d")
                df = cli.get_prices(freq=f, start=start)
                if df is None or df.empty:
                    continue
                d = df.copy()
                fq = self.FREQ_OF[f]
                d["series_id"] = [series_id(self.spec.source, slug(str(x).strip()), f)
                                  for x in d["commodity"]]
                frame.append(d[["series_id", "date", "price"]].rename(columns={"price": "value"}))
                total_fetch += len(d)
            ins = upd = 0
            if frame:
                ins, upd = db.upsert_quotes(c, pd.concat(frame, ignore_index=True))
                total_ins, total_upd = ins, upd
                db.refresh_bounds(c, [r["series_id"] for r in self.series_specs(c)])
            latest = db._one(c, "SELECT MAX(q.date) FROM quote q JOIN series s USING (series_id) "
                                "WHERE s.source = ?", [self.spec.source])[0]
            db.log_finish(c, sid, "ok", total_fetch, total_ins, total_upd, latest, f"freqs={freqs} mode={mode}")
            return {"status": "ok", "source": self.spec.source, "fetched": total_fetch,
                    "inserted": total_ins, "updated": total_upd,
                    "latest": str(latest)[:10] if latest else None}
        except Exception as e:  # noqa: BLE001
            db.log_finish(c, sid, "failed", 0, 0, 0, None, f"{type(e).__name__}: {e}")
            traceback.print_exc()
            return {"status": "failed", "error": f"{type(e).__name__}: {e}"}

    # ------------------------------------------------------------ 元数据
    def _specs_from_meta(self, meta: pd.DataFrame, freq: str) -> pd.DataFrame:
        rows = []
        for _, r in meta.iterrows():
            name = str(r["commodity"]).strip()
            code = slug(name)
            rows.append({
                "series_id": series_id(self.spec.source, code, freq),
                "source": self.spec.source, "code": code, "field": freq,
                "freq": self.FREQ_OF[freq], "name": name,
                "unit": (str(r.get("unit") or "").strip() or ""),
                "category": guess_category(name), "exchange": "World Bank",
                "extra": "",
            })
        return pd.DataFrame(rows)

    def series_specs(self, c=None) -> list[dict]:
        """从本地库反查（离线用）"""
        if c is None:
            return []
        df = c.execute("SELECT * FROM series WHERE source = ? ORDER BY code, field", [self.spec.source]).df()
        return df.to_dict("records")
