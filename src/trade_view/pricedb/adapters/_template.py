# -*- coding: utf-8 -*-
"""新增数据源模板 —— 复制本文件改名后，在 adapters/__init__.py 里注册一行即可。

步骤：
1. cp _template.py my_source.py，改 class 名与 spec
2. 在 __init__.py 的 ADAPTERS 里加上 MySourceAdapter()
3. 前端不用改：源列表、筛选、图表都由 series 元数据驱动

约定提醒：
· series_id 必须用 config.series_id(source, code, field) 生成，全局唯一
· 月频/年频的 date 要落在期间起始日（1960M01 → 1960-01-01）
· 写库只用 db.upsert_series / db.upsert_quotes，最后 db.refresh_bounds(ids)
· 源会回改历史值，"增量"要 upsert 覆盖而不是追加
"""
from __future__ import annotations

import traceback

import pandas as pd

from .. import db
from ..config import guess_category, series_id
from .base import Adapter, SourceSpec


class MySourceAdapter(Adapter):
    spec = SourceSpec(
        source="mysrc",                 # 唯一短名，会成为 series_id 前缀
        label="我的数据源",
        note="说明：口径、频率、覆盖范围",
        homepage="https://example.com",
        fields=["value"],               # 可画线的字段
    )

    def series_specs(self, c=None) -> list[dict]:
        if c is None:
            return []
        return c.execute("SELECT * FROM series WHERE source = ?", [self.spec.source]).df().to_dict("records")

    def sync(self, c, mode: str = "incr", **_) -> dict:
        sid = db.log_start(c, self.spec.source, mode)
        try:
            raw = self._fetch()                       # ← 换成真实抓取
            rows, specs = [], []
            for code, name, df in raw:
                for f in self.spec.fields:
                    if f not in df.columns:
                        continue
                    t = df[["date", f]].dropna(subset=[f]).copy()
                    t["series_id"] = series_id(self.spec.source, code, f)
                    rows.append(t[["series_id", "date", f]].rename(columns={f: "value"}))
                    specs.append({
                        "series_id": series_id(self.spec.source, code, f),
                        "source": self.spec.source, "code": code, "field": f,
                        "freq": "D",                   # D / M / A / Q
                        "name": f"{name} {f}", "unit": "", "category": guess_category(name),
                        "exchange": "", "extra": "",
                    })
            if not rows:
                db.log_finish(c, sid, "empty", 0, 0, 0, None, "无数据")
                return {"status": "empty", "source": self.spec.source}

            db.upsert_series(c, pd.DataFrame(specs))
            ins, upd = db.upsert_quotes(c, pd.concat(rows, ignore_index=True))
            db.refresh_bounds(c, [s["series_id"] for s in specs])
            latest = db._one(c, "SELECT MAX(q.date) FROM quote q JOIN series s USING (series_id) WHERE s.source = ?",
                             [self.spec.source])[0]
            db.log_finish(c, sid, "ok", len(rows), ins, upd, latest, "")
            return {"status": "ok", "source": self.spec.source, "fetched": len(rows),
                    "inserted": ins, "updated": upd, "latest": str(latest)[:10]}
        except Exception as e:  # noqa: BLE001
            db.log_finish(c, sid, "failed", 0, 0, 0, None, f"{type(e).__name__}: {e}")
            traceback.print_exc()
            return {"status": "failed", "error": f"{type(e).__name__}: {e}"}

    def _fetch(self):
        """返回 [(code, name, dataframe(date, field...) )]"""
        raise NotImplementedError
