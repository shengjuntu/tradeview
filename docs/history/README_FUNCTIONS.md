# TradeView 功能总览

> V3 架构原则：`trade-view-server` 是唯一数据持有者和任务执行者；`trade-view-cli` / `trade-view` 是纯 HTTP 客户端。启动服务请使用 `trade-view-server run`，不要再用旧的 `trade-view server-run`。详细说明见 `README_SERVER_CLI_SPLIT_V3.md`。

# TradeView 功能与统一架构 README

本版本是一次 **工程收口版**：不继续堆新的策略脚本，而是把 `fundamentals`、`knowledge`、`company_graph`、`limit_up` 这几个新合并模块纳入统一的 **server / job / HTTP client / CLI** 架构，作为后续策略研究、公司图谱、短线复盘和 LLM 分析的稳定基础。

---

## 1. 总体定位

TradeView 是一个本地单用户 A 股研究工作台，核心目标是：

1. 建立本地行情与研究数据库；
2. 用 CLI 执行长任务和批量计算；
3. 用 FastAPI server 统一管理 DuckDB、Parquet、任务状态和查询接口；
4. 用 GUI / CLI / 未来 agent 作为客户端，不直接并发写本地数据库；
5. 为策略研究、题材研究、公司图谱、基本面分析和短线复盘提供共同底座。

推荐主线：

```text
数据源 / 本地文件
  ↓
Parquet 原始行情与原始资料
  ↓
DuckDB 分析库
  ↓
FastAPI server
  ↓
CLI / GUI / HTTP client / Agent
```

---

## 2. 本版工程收口内容

本版重点完成四件事：

### 2.1 统一 API 返回格式

所有新合并模块的 server route 统一返回：

```json
{
  "ok": true,
  "data": {}
}
```

HTTP client 统一解析 `ok/data`。为了方便过渡，client 保留了兼容逻辑：如果遇到旧 route 的裸 JSON，也可以直接返回。

### 2.2 统一长任务机制

以下模块的重任务已接入 `/submit` job 模式：

```text
fundamentals
knowledge
company_graph
limit_up
```

任务提交后统一进入 `system_job` / `system_job_item`，可用：

```bash
trade-view job-show --job-id <JOB_ID>
trade-view job-items --job-id <JOB_ID>
```

查询进度和失败明细。

### 2.3 CLI 默认走 server/client

这几个模块的 CLI 不再直接实例化本地 Engine 写 DuckDB，而是通过：

```text
CLI -> TradeViewHttpClient -> FastAPI route -> Engine -> DuckDB/Parquet
```

这样可以避免后续 GUI、CLI、agent 多端同时写库导致状态混乱。

### 2.4 补齐 fundamentals CLI

新增并接通：

```bash
trade-view fundamentals-init
trade-view fundamentals-sync
trade-view fundamentals-sync-all
trade-view fundamentals-build-snapshot
trade-view fundamentals-stock
trade-view fundamentals-explain-stock
trade-view fundamentals-export-schema
```

---

## 3. 安装与启动

### 3.1 安装

```bash
pip install -e .
```

如需 Tushare、AkShare、Baostock 等数据源，按项目环境安装对应依赖。

### 3.2 配置

默认配置文件：

```text
config/settings.yaml
```

关键配置：

```yaml
data_dir: stock_data
outputs_dir: outputs

server:
  host: 127.0.0.1
  port: 8718
  base_url: http://127.0.0.1:8718
  timeout: 180
```

Tushare token 建议放环境变量：

```bash
set TUSHARE_TOKEN=你的token
```

或在当前 shell / bat 中设置。

### 3.3 启动 server

先启动本地服务：

```bash
trade-view server-run
```

另开一个终端检查：

```bash
trade-view server-health
```

后续 CLI 命令默认调用本地 server。

---

## 4. 基础行情与市场画像

### 4.1 股票列表与日线同步

```bash
trade-view sync-list
trade-view sync-daily --mode full --start 20180101 --end 20260420
trade-view sync-daily --mode incremental --end 20260420
trade-view validate-daily
```

`sync-daily` 是 job 任务。默认等待完成；如只提交任务：

```bash
trade-view sync-daily --mode incremental --end 20260420 --no-wait
```

### 4.2 市场画像

```bash
trade-view market-profile --date 2026-04-20
```

输出：

```text
outputs/market_stats/daily_stock_snapshot_YYYY-MM-DD.parquet
outputs/market_stats/market_profile_YYYY-MM-DD.json
outputs/market_stats/plots/
```

---

## 5. Observe 观察池与事件研究

Observe 是当前系统的核心研究工作台，负责候选股、观察池、K 线事件、叙事分析、操作建议、观察计划和提醒。

初始化：

```bash
trade-view observe-init --sync-stock-master
```

导入候选：

```bash
trade-view observe-import --file candidates.csv --batch-name 20260420候选 --topic 商业航天
```

扫描 K 线事件：

```bash
trade-view observe-scan-events --all-watch --recent-days 240
```

生成叙事候选：

```bash
trade-view observe-scan-narrative --all-watch --recent-days 240
```

LLM 叙事分析：

```bash
trade-view observe-analyze-narrative --all-watch --recent-days 240
```

LLM 操作建议：

```bash
trade-view observe-analyze-action --all-watch --recent-days 240
```

启动 GUI：

```bash
trade-view observe-gui
```

---

## 6. Fundamentals 基本面模块

模块目录：

```text
src/trade_view/fundamentals/
```

本地库：

```text
stock_data/fundamentals/fundamentals.duckdb
```

支持表：

```text
income
balancesheet
cashflow
indicator
forecast
express
```

初始化：

```bash
trade-view fundamentals-init
```

同步单表：

```bash
trade-view fundamentals-sync \
  --table-name indicator \
  --symbols 600480,000001 \
  --start-date 20220101 \
  --end-date 20260420
```

同步全部支持表：

```bash
trade-view fundamentals-sync-all \
  --symbols 600480,000001 \
  --start-date 20220101 \
  --end-date 20260420
```

构建基本面快照：

```bash
trade-view fundamentals-build-snapshot --symbols 600480,000001 --as-of-date 2026-04-20
```

查看单股快照：

```bash
trade-view fundamentals-stock --symbol 600480 --as-of-date 2026-04-20
```

导出 schema：

```bash
trade-view fundamentals-export-schema
```

说明：`fundamentals-sync*` 和 `fundamentals-build-snapshot` 已接入 job，可以加 `--no-wait` 只提交任务。

---

## 7. Knowledge 文本知识库模块

模块目录：

```text
src/trade_view/knowledge/
```

本地库：

```text
stock_data/knowledge/knowledge.duckdb
```

目标是管理公告、研报、新闻和互动问答，为后续 LLM / RAG / 公司图谱提供文本资料。

初始化：

```bash
trade-view knowledge-init
```

同步公告：

```bash
trade-view knowledge-sync \
  --source-type anns_d \
  --symbols 600480,000001 \
  --start-date 20240101 \
  --end-date 20260420
```

同步研报：

```bash
trade-view knowledge-sync \
  --source-type research_report \
  --symbols 600480 \
  --start-date 20240101 \
  --end-date 20260420
```

搜索资料：

```bash
trade-view knowledge-search --keyword 算力 --limit 50
trade-view knowledge-stock --symbol 600480 --limit 100
trade-view knowledge-manifests
```

导出 schema：

```bash
trade-view knowledge-export-schema
```

说明：`knowledge-sync` 已接入 job，可以加 `--no-wait`。

---

## 8. Company Graph 公司图谱模块

模块目录：

```text
src/trade_view/company_graph/
```

本地库：

```text
stock_data/company_graph/company_graph.duckdb
```

当前图谱节点：

```text
company_node
product_node
industry_node
theme_node
```

当前图谱边：

```text
company_product_edge
company_industry_edge
industry_hierarchy_edge
company_theme_edge
company_doc_manifest
```

初始化：

```bash
trade-view company-graph-init
```

同步公司基础信息：

```bash
trade-view company-graph-sync-company-basics
```

同步主营产品 / 业务构成：

```bash
trade-view company-graph-sync-products \
  --symbols 600480,000001 \
  --start-date 20220101 \
  --end-date 20260420
```

同步行业树与行业成分：

```bash
trade-view company-graph-sync-industries --src SW2021
```

同步题材成分：

```bash
trade-view company-graph-sync-themes --provider ths
trade-view company-graph-sync-themes --provider dc
```

同步公告 manifest：

```bash
trade-view company-graph-sync-anns \
  --symbols 600480 \
  --start-date 20240101 \
  --end-date 20260420
```

查看单公司图谱画像：

```bash
trade-view company-graph-company --symbol 600480
```

按题材查公司：

```bash
trade-view company-graph-theme-search --theme-name 算力
```

导出 schema：

```bash
trade-view company-graph-export-schema
```

说明：`company-graph-sync-*` 已接入 job，可以加 `--no-wait`。其中 `sync-products` 会按 symbol 写 job item，便于定位失败股票。

---

## 9. Limit-Up 涨停与短线研究模块

模块目录：

```text
src/trade_view/shortline/limit_up/
```

本地库：

```text
stock_data/shortline/limit_up/limit_up.duckdb
```

初始化：

```bash
trade-view limit-up-init
```

构建涨停池：

```bash
trade-view limit-up-build-pool \
  --start-date 20260401 \
  --end-date 20260420 \
  --include-broken
```

构建次日标签：

```bash
trade-view limit-up-build-next-day-labels \
  --start-date 20260401 \
  --end-date 20260420
```

每日运行：

```bash
trade-view limit-up-daily-run --trade-date 2026-04-20
```

查看某日涨停池：

```bash
trade-view limit-up-list-pool --trade-date 2026-04-20
```

查看梯队图：

```bash
trade-view limit-up-ladder --trade-date 2026-04-20 --group-by board
trade-view limit-up-ladder --trade-date 2026-04-20 --group-by theme
```

手工决策：

```bash
trade-view limit-up-decide \
  --trade-date 2026-04-20 \
  --symbol 600480 \
  --status observe \
  --reason "题材强，次日看弱转强" \
  --manual-score 8 \
  --action-plan "只做放量换手回封"
```

写研究笔记：

```bash
trade-view limit-up-note \
  --trade-date 2026-04-20 \
  --symbol 600480 \
  --title "首板复盘" \
  --thesis "商业航天叠加军工" \
  --risk-points "缩量一字后承接未知" \
  --conclusion "观察1进2" \
  --rating 4
```

复盘评估：

```bash
trade-view limit-up-eval-day --trade-date 2026-04-20 --positive-rule high_7
trade-view limit-up-review-summary --trade-date 2026-04-20
trade-view limit-up-list-missed --trade-date 2026-04-20
```

导入题材映射：

```bash
trade-view limit-up-import-theme-csv --csv theme_mapping.csv
trade-view limit-up-list-themes --trade-date 2026-04-20
```

说明：`limit-up-build-pool`、`limit-up-build-next-day-labels`、`limit-up-daily-run`、`limit-up-eval-day` 已接入 job，可以加 `--no-wait`。

---

## 10. StockLang 股票语言模块

模块目录：

```text
src/trade_view/stocklang/
```

功能是把日线转成更高层的走势语言：

```text
daily_feature_snapshot
price_segment
strategy_signal
language_profile_history
```

主要命令：

```bash
trade-view stocklang-init
trade-view stocklang-build-features
trade-view stocklang-build-segments
trade-view stocklang-build-signals
trade-view stocklang-build-profiles
trade-view stocklang-query --text "低位转强 放量突破"
trade-view stocklang-stock --symbol 600480
trade-view stocklang-explain-stock --symbol 600480 --question "这只股票是否低位转强？"
```

---

## 11. Multibagger 多倍股研究模块

模块目录：

```text
src/trade_view/research/multibagger/
```

用于历史多倍股扫描和样本库建设。

```bash
trade-view multibagger-init
trade-view multibagger-scan \
  --start-date 20180101 \
  --end-date 20260420 \
  --min-gain 10
trade-view multibagger-runs
trade-view multibagger-results --run-id <RUN_ID>
trade-view multibagger-events --run-id <RUN_ID>
```

---

## 12. Job 使用方式

提交 job 后，CLI 默认等待完成。加 `--no-wait` 可以只提交任务：

```bash
trade-view company-graph-sync-products --symbols 600480,000001 --no-wait
```

会返回：

```text
Submitted job -> company_graph_sync_products_...
```

查看任务状态：

```bash
trade-view job-show --job-id company_graph_sync_products_...
```

查看任务明细：

```bash
trade-view job-items --job-id company_graph_sync_products_...
```

`system_job` 和 `system_job_item` 从 V3.2 开始保存在 `stock_data/runtime/jobs.sqlite`，不再保存在 `observe.duckdb`。这样可以避免 Windows 下 job worker 写状态和 CLI/GUI 轮询状态时抢 DuckDB 文件锁。

`system_job_item` 用来定位批处理失败项，例如某个 symbol、某个 table、某个 source type。

---

## 13. 当前推荐工作流

### 13.1 每日行情与市场状态

```bash
trade-view sync-daily --mode incremental --end 20260420
trade-view market-profile --date 2026-04-20
```

### 13.2 观察池事件更新

```bash
trade-view observe-scan-events --all-watch --recent-days 240
trade-view observe-scan-narrative --all-watch --recent-days 240
trade-view observe-analyze-action --all-watch --recent-days 240
```

### 13.3 公司与基本面资料更新

```bash
trade-view fundamentals-sync-all --symbols 600480,000001 --start-date 20220101 --end-date 20260420
trade-view fundamentals-build-snapshot --symbols 600480,000001 --as-of-date 2026-04-20

trade-view company-graph-sync-company-basics
trade-view company-graph-sync-products --symbols 600480,000001 --start-date 20220101 --end-date 20260420
trade-view company-graph-sync-industries --src SW2021
trade-view company-graph-sync-themes --provider ths
```

### 13.4 短线复盘

```bash
trade-view limit-up-daily-run --trade-date 2026-04-20
trade-view limit-up-ladder --trade-date 2026-04-20 --group-by theme
trade-view limit-up-eval-day --trade-date 2026-04-20
```

---

## 14. 目录结构

```text
src/trade_view/
  app/                 CLI 入口
  clients/             HTTP client
  server/              FastAPI server、routes、JobManager
  common/              配置、路径、日志、日期工具
  data/                股票列表与日线同步
  market/              市场画像
  observe/             观察池、K线事件、叙事、操作建议、GUI
  stocklang/           股票语言层
  fundamentals/        基本面
  knowledge/           文本知识库
  company_graph/       公司—产品—行业—题材图谱
  shortline/limit_up/  涨停与短线研究
  research/multibagger/ 多倍股研究
```

---

## 15. 后续建议

下一步建议不要马上继续堆功能，而是做三件事：

1. 给 server routes 增加最小 smoke test；
2. 给 `company_graph` 增加更细的失败 manifest、限速、重试和 resume；
3. 把 product/theme/industry 的标准化、别名、手工映射表做起来，为后续“事件 → 产品 → 公司”的传播分析做准备。

这一版的重点是：**先把系统变成可靠的研究基础设施**。

## V3.3 fundamentals polish

本版进一步增强 `fundamentals`：

- `fundamental_snapshot` 升级到 `snapshot_version=v2`。
- 新增 `strengths_json / risks_json / watch_points_json / warning_flags_json`。
- 新增业绩预告/快报报告期字段：`forecast_end_date / forecast_ann_date / express_end_date / express_ann_date`。
- `fundamentals-explain-stock` 返回结构化的 `summary / tags / strengths / risks / watch_points / warning_flags / scores`。
- 金额解释从原始数字升级为 `亿元 / 万元` 等中文单位。
- 当前仍然是规则解释，不调用大模型，不使用 prompt。

详见 `README_FUNDAMENTALS_POLISH_V3_3.md`。



## V3.4 fundamentals CLI 输出整理

详见 `README_FUNDAMENTALS_CLI_V3_4.md`。本版将 `fundamentals-stock` 默认输出改为简洁画像，`--raw` 查看完整 snapshot；`fundamentals-explain-stock` 默认不再返回完整 snapshot，`--with-snapshot` 可显式开启。

## V3.5 company_graph sync fix

详见 `README_COMPANY_GRAPH_SYNC_FIX_V3_5.md`。本版重点修复 `company_graph` 同步稳定性：修复 Pandas DataFrame 判空、清理 `sync_themes` 重复定义、统一 job rows 统计字段、补齐 `sync_manifest`、增加 `failed_items`，修复多股票公告索引同步，并优化 `fina_mainbz_vip(period)` 的同步方式。

## V3.5.3 company_graph theme dimension

`company_graph` now classifies THS/DC theme labels with `theme_type` to separate true concepts from indices, styles, regions, industries, market-channel labels and short-term event labels. `company-graph-company` keeps a clean default `themes` list and exposes `theme_all` plus grouped lists such as `theme_concepts`, `theme_indices`, `theme_styles`, and `theme_regions`.

Example:

```bash
trade-view company-graph-sync-themes --provider ths --symbols 300475
trade-view company-graph-company --symbol 300475
trade-view company-graph-theme-search --theme-name 算力 --theme-type concept
```

## V3.5.5 company_graph cninfo announcements

`company-graph-sync-anns` 默认公告 provider 改为 `cninfo`，用于免费同步巨潮公告索引和 PDF URL；Tushare `anns_d` 保留为 `--provider tushare` 可选通道。

```bat
trade-view company-graph-sync-anns --provider cninfo --symbols 300475 --start-date 20240101 --end-date 20260426
trade-view company-graph-sync-anns --provider tushare --symbols 300475 --start-date 20240101 --end-date 20260426
```

## V3.6 fundamentals extra tables

`fundamentals` now supports three additional Tushare tables:

```text
dividend
fina_audit
disclosure_date
```

Use:

```bat
trade-view fundamentals-sync --table-name dividend --symbols 300475 --start-date 20200101 --end-date 20260426
trade-view fundamentals-sync --table-name fina_audit --symbols 300475 --start-date 20200101 --end-date 20260426
trade-view fundamentals-sync --table-name disclosure_date --symbols 300475 --start-date 20200101 --end-date 20260426
trade-view fundamentals-build-snapshot --symbols 300475
```

Snapshot now includes dividend, audit and disclosure-plan summaries. See `README_FUNDAMENTALS_EXTRA_TABLES_V3_6.md`.

---

## V4.0 短线策略研究：1进2信号与回测

新增第一版策略实验能力：`1to2_v1`。

核心流程：

```text
daban raw -> canonical facts -> strategy_signal -> strategy_backtest_run / strategy_backtest_trade
```

常用命令：

```bat
trade-view limit-up-strategy-signal --strategy 1to2_v1 --trade-date YYYYMMDD
trade-view limit-up-strategy-signals --strategy 1to2_v1 --trade-date YYYYMMDD --min-score 65
trade-view limit-up-strategy-backtest --strategy 1to2_v1 --start-date YYYYMMDD --end-date YYYYMMDD --min-score 65
trade-view limit-up-strategy-backtest-runs --strategy 1to2_v1
trade-view limit-up-strategy-backtest-show --run-id <run_id>
```

策略文档见：`README_STRATEGY_1TO2_V4_0.md`。
