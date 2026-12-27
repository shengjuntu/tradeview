# trade_view V1

这版不是继续堆策略脚本，而是把系统主干先立起来：

- **日线同步层**：刷新股票列表、全量同步、增量更新、本地数据校验
- **行情统计分布层**：生成日度个股 snapshot，并聚合成 `market_profile`
- **工程管理**：加入 `pyproject.toml`（标准 Python 工程）与 `pyproject.yaml`（项目结构清单）

## 安装

```bash
pip install -e .
```

若需要联网拉 A 股数据，可按数据源安装可选依赖：

```bash
pip install -e .[data_sources]
```

## 主要命令

```bash
trade-view sync-list
trade-view sync-daily --mode full --start 20180101 --end 20260403
trade-view sync-daily --mode incremental --end 20260403
trade-view validate-daily
trade-view market-profile --date 2026-04-03
```

## 关键输出

- `stock_data/daily/*.parquet`：统一日线数据
- `outputs/market_stats/daily_stock_snapshot_YYYY-MM-DD.parquet`：日度个股快照
- `outputs/market_stats/market_profile_YYYY-MM-DD.json`：市场画像
- `outputs/market_stats/plots/*.png`：分布图

## 日线 schema

| 字段 | 含义 |
|---|---|
| trade_date | 交易日 |
| symbol | 股票代码 |
| name | 股票名称 |
| open/high/low/close | OHLC |
| pre_close | 前收 |
| change | 涨跌额 |
| pct_chg | 涨跌幅(%) |
| volume | 成交量 |
| amount | 成交额 |
| turnover_rate | 换手率 |
| source | 数据源 |
| updated_at | 本地更新时间 |

## market_profile 当前内容

- 收益分布：1日/5日/20日
- 市场广度：上涨下跌家数、大涨大跌占比
- 波动结构：振幅、长上影、长下影、大实体阴阳线
- 成交量结构：量比、放量/缩量占比
- 趋势结构：新高新低、站上均线、连阳连阴
- 市场标签：`market_bias` / `market_strength` / `market_volatility`


## New merged modules

- `trade_view.shortline.limit_up`
- `trade_view.research.multibagger`
- `trade_view.fundamentals`
