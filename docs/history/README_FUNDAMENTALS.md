# trade_view.fundamentals

`trade_view.fundamentals` 是 `trade_view` 下的结构化基本面子系统，当前提供：

- `fundamentals-sync`：同步单张财务表到 `data_dir/fundamentals/raw/<table>/<symbol>.parquet`
- `fundamentals-sync-all`：同步六张常用财务表
- `fundamentals-build-snapshot`：从本地原始表构建最新 `fundamental_snapshot`
- `fundamentals-stock`：查看单只股票的基本面快照
- `fundamentals-explain-stock`：基于基本面快照进行解释
- `fundamentals-export-schema`：导出 fundamentals DuckDB schema 文档

当前同步的六张表：

- `income`
- `balancesheet`
- `cashflow`
- `indicator`（`fina_indicator`）
- `forecast`
- `express`

## 常用命令

```bash
trade-view fundamentals-sync-all --symbols 600480,000001 --start-date 20220101
trade-view fundamentals-build-snapshot --symbols 600480,000001
trade-view fundamentals-stock --symbol 600480
trade-view fundamentals-explain-stock --symbol 600480 --question "这家公司财务风险大吗？"
trade-view fundamentals-export-schema
```

## 数据落地

- 原始表：`<data_dir>/fundamentals/raw/<table>/<symbol>.parquet`
- DuckDB：`<data_dir>/fundamentals/fundamentals.duckdb`
- Schema 文档：`<data_dir>/fundamentals/workspace/schema/`

## 当前 snapshot 重点字段

- 营收、营收同比
- 净利润、净利同比
- 扣非净利润、扣非净利同比
- 经营现金流、现金流/利润比
- 毛利率、ROE、ROE_DT
- 资产负债率、流动比率、速动比率
- 业绩预告与业绩快报摘要字段
- `growth_score` / `quality_score` / `value_score` / `financial_risk_score`

---

## V3.3 解释层增强

V3.3 对 `fundamentals` 做了基本面画像打磨：

- `fundamental_snapshot.snapshot_version` 升级为 `v2`。
- 新增 `strengths_json`、`risks_json`、`watch_points_json`、`warning_flags_json`。
- 新增业绩预告/快报的报告期和公告日期字段。
- `fundamentals-explain-stock` 现在返回结构化字段：`summary`、`tags`、`strengths`、`risks`、`watch_points`、`warning_flags`、`scores`。
- 金额在解释层显示为 `亿元 / 万元`，不再直接输出难读的原始数字。
- 当前仍为规则解释层，不调用 LLM，也不依赖 prompt。

详见 `README_FUNDAMENTALS_POLISH_V3_3.md`。


## V3.4 fundamentals CLI 输出整理

详见 `README_FUNDAMENTALS_CLI_V3_4.md`。本版将 `fundamentals-stock` 默认输出改为简洁画像，`--raw` 查看完整 snapshot；`fundamentals-explain-stock` 默认不再返回完整 snapshot，`--with-snapshot` 可显式开启。

## V3.6 extra tables

新增支持：

```text
dividend          分红送股
fina_audit        财务审计意见
disclosure_date   财报披露计划
```

同步示例：

```bat
trade-view fundamentals-sync --table-name dividend --symbols 300475 --start-date 20200101 --end-date 20260426
trade-view fundamentals-sync --table-name fina_audit --symbols 300475 --start-date 20200101 --end-date 20260426
trade-view fundamentals-sync --table-name disclosure_date --symbols 300475 --start-date 20200101 --end-date 20260426
trade-view fundamentals-build-snapshot --symbols 300475
```

`fundamental_snapshot` 会增加最近分红、最近审计意见和下一次财报披露计划摘要。
