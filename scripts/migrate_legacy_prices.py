# -*- coding: utf-8 -*-
"""把两套旧库（pinksheet / akprice）迁进统一 pricedb

前提：两个旧服务必须停掉——DuckDB 只要有一个进程持有写连接，别的进程连只读都打不开。
用法：python scripts/migrate_legacy_prices.py --wb <旧库> --ak <旧库> --output <新库>
"""
from __future__ import annotations

import argparse
from pathlib import Path


import duckdb

from trade_view.pricedb import db

WB_SQL = """
-- 系列元数据
INSERT INTO series (series_id, source, code, field, freq, name, unit, category, exchange, extra)
SELECT 'wb:' || c.code || '.monthly', 'wb', c.code, 'monthly', 'M', c.name, c.unit, c.category, 'World Bank', ''
FROM oldwb.commodity c;
INSERT INTO series (series_id, source, code, field, freq, name, unit, category, exchange, extra)
SELECT 'wb:' || c.code || '.annual', 'wb', c.code, 'annual', 'A', c.name, c.unit, c.category, 'World Bank', ''
FROM oldwb.commodity c;
"""

WB_QUOTE = """
INSERT INTO quote (series_id, date, value)
SELECT 'wb:' || code || '.monthly', date, price FROM oldwb.price WHERE freq = 'monthly';
INSERT INTO quote (series_id, date, value)
SELECT 'wb:' || code || '.annual', date, price FROM oldwb.price WHERE freq = 'annual';
"""

AK_SERIES = """
INSERT INTO series (series_id, source, code, field, freq, name, unit, category, exchange, extra)
SELECT CASE kind WHEN 'spot' THEN 'ak.spot:' WHEN 'futures' THEN 'ak.fut:' ELSE 'ak.sge:' END || code || '.' ||
       CASE kind WHEN 'spot' THEN 'spot' WHEN 'futures' THEN 'close' ELSE 'close' END,
       CASE kind WHEN 'spot' THEN 'ak.spot' WHEN 'futures' THEN 'ak.fut' ELSE 'ak.sge' END,
       code,
       CASE kind WHEN 'spot' THEN 'spot' WHEN 'futures' THEN 'close' ELSE 'close' END,
       'D', name, unit,
       COALESCE(NULLIF(category, ''), '其他'),
       exchange,
       ''
FROM oldak.series;
"""

AK_QUOTE = """
INSERT INTO quote (series_id, date, value)
SELECT 'ak.spot:' || code || '.' || f, date, v FROM (
    SELECT code, date, 'spot' AS f, spot AS v FROM oldak.spot_basis
    UNION ALL SELECT code, date, 'dominant', dominant FROM oldak.spot_basis
    UNION ALL SELECT code, date, 'basis', basis FROM oldak.spot_basis
    UNION ALL SELECT code, date, 'basis_rate', basis_rate FROM oldak.spot_basis
) WHERE v IS NOT NULL;

INSERT INTO quote (series_id, date, value)
SELECT 'ak.fut:' || code || '.' || f, date, v FROM (
    SELECT code, date, 'close' AS f, close AS v FROM oldak.fut_daily
    UNION ALL SELECT code, date, 'open', open FROM oldak.fut_daily
    UNION ALL SELECT code, date, 'high', high FROM oldak.fut_daily
    UNION ALL SELECT code, date, 'low', low FROM oldak.fut_daily
    UNION ALL SELECT code, date, 'volume', volume FROM oldak.fut_daily
    UNION ALL SELECT code, date, 'open_interest', open_interest FROM oldak.fut_daily
) WHERE v IS NOT NULL;

INSERT INTO quote (series_id, date, value)
SELECT 'ak.sge:' || code || '.' || f, date, v FROM (
    SELECT code, date, 'close' AS f, close AS v FROM oldak.sge
    UNION ALL SELECT code, date, 'open', open FROM oldak.sge
    UNION ALL SELECT code, date, 'high', high FROM oldak.sge
    UNION ALL SELECT code, date, 'low', low FROM oldak.sge
) WHERE v IS NOT NULL;
"""


def run(wb_path: str, ak_path: str, output: Path) -> None:
    if output.exists():
        raise FileExistsError(f"目标文件已存在：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    c = duckdb.connect(str(output))
    c.execute(db.SCHEMA)

    sources = [
        ("wb", "世界银行 Pink Sheet", "71 种大宗商品月/年度价格，1960→今", "https://www.worldbank.org/en/research/commodity-markets"),
        ("ak.spot", "生意社 现货基差（akshare）", "54 品种现货价 + 主力合约价 + 基差 + 基差率，日频", "https://www.100ppi.com/sf/"),
        ("ak.fut", "新浪 主力连续（akshare）", "83 品种主力连续日线 OHLC + 量仓", "https://finance.sina.com.cn/futuremarket/"),
        ("ak.sge", "上海黄金交易所（akshare）", "Au99.99 / Au95 / Au100g / Au(T+D) / Ag(T+D)", "https://www.sge.com.cn/"),
    ]
    for s in sources:
        c.execute("INSERT INTO sources (source,label,note,homepage,added_at) VALUES (?,?,?,?,now())", list(s))

    if wb_path:
        c.execute(f"ATTACH '{wb_path}' AS oldwb (READ_ONLY)")
        c.execute(WB_SQL).fetchall()
        for stmt in WB_QUOTE.strip().split(";"):
            if stmt.strip():
                c.execute(stmt).fetchall()
        print(f"[wb] 迁移完成")
        c.execute("DETACH oldwb")

    if ak_path:
        c.execute(f"ATTACH '{ak_path}' AS oldak (READ_ONLY)")
        c.execute(AK_SERIES).fetchall()
        # 补上 spot/futures/sge 的其余字段（上面那条只建了主字段，这里补齐其余字段的元数据）
        extra = [
            ("ak.spot", ["dominant", "basis", "basis_rate"]),
            ("ak.fut", ["open", "high", "low", "volume", "open_interest"]),
            ("ak.sge", ["open", "high", "low"]),
        ]
        for src, fields in extra:
            for f in fields:
                c.execute(f"""
                    INSERT INTO series (series_id, source, code, field, freq, name, unit, category, exchange, extra)
                    SELECT '{src}:' || code || '.{f}', '{src}', code, '{f}', 'D',
                           name || ' {f}', unit, COALESCE(NULLIF(category,''),'其他'), exchange, ''
                    FROM series WHERE source = '{src}' AND field = '{ "spot" if src=="ak.spot" else "close" }'
                    ON CONFLICT (series_id) DO NOTHING
                """).fetchall()
        for stmt in AK_QUOTE.strip().split(";"):
            if stmt.strip():
                c.execute(stmt).fetchall()
        print("[ak] 迁移完成")
        c.execute("DETACH oldak")

    # 单位修正（spot 类把基差率改成 %）
    c.execute("UPDATE series SET unit = '%' WHERE source = 'ak.spot' AND field IN ('basis_rate')").fetchall()
    c.execute("UPDATE series SET unit = '手' WHERE source = 'ak.fut' AND field IN ('volume','open_interest')").fetchall()
    c.execute("UPDATE series SET unit = '元/吨' WHERE source = 'ak.spot' AND field IN ('spot','dominant','basis')").fetchall()

    n = db.refresh_bounds(c)
    print(f"系列边界已刷新：{n}")
    print("行数：", c.execute("SELECT COUNT(*) FROM quote").fetchall())
    print("系列：", c.execute("SELECT source, COUNT(*) FROM series GROUP BY 1 ORDER BY 1").fetchall())
    c.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--wb", required=True)
    ap.add_argument("--ak", required=True)
    ap.add_argument("--output", required=True, type=Path)
    a = ap.parse_args()
    run(a.wb, a.ak, a.output)
