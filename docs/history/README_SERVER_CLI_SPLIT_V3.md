# TradeView V3：server / cli 严格分离版

本版的核心目标是把 TradeView 从“本地脚本集合”收口成一个清晰的本地研究服务平台。

## 一、核心原则

从 V3 开始，工程遵守一条硬规则：

```text
trade-view-server 是唯一数据持有者和任务执行者。
trade-view-cli 是纯 HTTP 客户端，只访问 trade-view-server API。
```

也就是说：

```text
CLI / GUI / Agent / 自动任务
  ↓ HTTP
trade-view-server
  ↓
Engine / JobManager / Tushare / LLM / DuckDB / Parquet
```

CLI 不再直接打开 DuckDB，不再直接实例化业务 Engine，也不直接访问 Tushare、Parquet 写入层或 LLM Provider。

## 二、入口程序

安装后会得到三个入口：

```bash
trade-view-server   # server 进程，负责持有 DuckDB/Parquet 和执行任务
trade-view-cli      # 纯 HTTP 客户端
trade-view          # 兼容别名，等价于 trade-view-cli
```

旧命令：

```bash
trade-view server-run
```

已经废弃。请改用：

```bash
trade-view-server run --config config/settings.yaml
```

## 三、推荐启动方式

第一个终端启动服务：

```bash
trade-view-server run --config config/settings.yaml --host 127.0.0.1 --port 8718
```

第二个终端访问服务：

```bash
trade-view-cli --base-url http://127.0.0.1:8718 server-health
```

也可以用环境变量：

Windows PowerShell：

```powershell
$env:TRADE_VIEW_API="http://127.0.0.1:8718"
trade-view-cli server-health
```

Windows CMD：

```bat
set TRADE_VIEW_API=http://127.0.0.1:8718
trade-view-cli server-health
```

## 四、配置职责

### server 配置

`config/settings.yaml` 是 server 配置，包含：

```text
本地 data_dir / outputs_dir
DuckDB / Parquet 数据路径
Tushare token 环境变量
LLM provider 参数
JobManager 运行环境
server host / port
```

只有 server 需要读取这些写入型配置。

### cli 配置

CLI 只需要知道 API 地址：

```yaml
server:
  base_url: http://127.0.0.1:8718
  timeout: 180
```

也可以完全不用配置文件，直接用：

```bash
trade-view-cli --base-url http://127.0.0.1:8718 server-health
```

## 五、长任务模式

重任务统一走 job：

```text
POST /api/.../submit
  ↓
返回 job_id
  ↓
CLI 轮询 /api/jobs/{job_id}
```

例如：

```bash
trade-view-cli company-graph-sync-products --symbols 600480 --start-date 20220101 --end-date 20260420
```

默认会等待任务结束。如果只提交任务：

```bash
trade-view-cli company-graph-sync-products --symbols 600480 --no-wait
```

查看任务：

```bash
trade-view-cli job-show --job-id <job_id>
trade-view-cli job-items --job-id <job_id>
```

## 六、本版已经远程化的模块

V3 中以下模块由 CLI 通过 HTTP 访问 server：

```text
market / sync
observe
stocklang
fundamentals
knowledge
company_graph
limit_up
multibagger
```

其中 `fundamentals / knowledge / company_graph / limit_up` 的重任务已经接入 JobManager。`stocklang / multibagger` 不再由 CLI 直接打开本地 Engine，而是统一通过 server route 执行。

## 七、典型初始化流程

```bash
trade-view-server run --config config/settings.yaml
```

另开终端：

```bash
trade-view-cli server-health
trade-view-cli observe-init --sync-stock-master
trade-view-cli stocklang-init
trade-view-cli fundamentals-init
trade-view-cli knowledge-init
trade-view-cli company-graph-init
trade-view-cli limit-up-init
trade-view-cli multibagger-init
```

## 八、策略研究推荐流程

### 1. 同步行情

```bash
trade-view-cli sync-list --provider tushare
trade-view-cli sync-daily --provider tushare --mode incremental --end 20260426
```

### 2. 市场画像

```bash
trade-view-cli market-profile --date 2026-04-26
```

### 3. StockLang 特征层

```bash
trade-view-cli stocklang-build-features
trade-view-cli stocklang-build-segments
trade-view-cli stocklang-build-signals
trade-view-cli stocklang-build-profiles
```

### 4. 基本面层

```bash
trade-view-cli fundamentals-sync --table-name indicator --symbols 600480 --start-date 20220101 --end-date 20260426
trade-view-cli fundamentals-build-snapshot --symbols 600480
```

### 5. 公司图谱层

```bash
trade-view-cli company-graph-sync-company-basics
trade-view-cli company-graph-sync-products --symbols 600480 --start-date 20220101 --end-date 20260426
trade-view-cli company-graph-sync-industries --src SW2021
trade-view-cli company-graph-sync-themes --provider ths
```

### 6. 涨停研究层

```bash
trade-view-cli limit-up-daily-run --trade-date 20260426
trade-view-cli limit-up-ladder --trade-date 20260426 --group-by theme
```

### 7. 多倍股研究层

```bash
trade-view-cli multibagger-scan --start-date 20180101 --end-date 20260426 --min-gain 10
trade-view-cli multibagger-runs
```

## 九、工程边界检查

新增脚本：

```bash
python scripts/check_cli_remote_only.py
```

它会检查 `src/trade_view/app/cli.py` 是否误引入 server、业务 Engine、DuckDB 等本地写入依赖。

## 十、后续建议

下一步可以继续做：

```text
1. 把 stocklang / multibagger 的重任务也 job 化
2. 增加 server 内部 scheduler，实现每日自动采集
3. GUI 统一连接 server，不再关心本地数据路径
4. Agent 只调用 server API，不直接访问文件和数据库
5. 增加 OpenAPI 文档与 smoke test
```

## 十二、V3.2：Job 状态库迁移到 SQLite

V3.2 开始，Job 状态表不再写入 `stock_data/observe/observe.duckdb`，而是独立保存到：

```text
stock_data/runtime/jobs.sqlite
```

原因：`system_job` / `system_job_item` 属于运行时任务状态，不属于观察池业务数据。Windows 下 DuckDB 在后台 job 写进度、前台 CLI/GUI 高频轮询 `/api/jobs/{job_id}` 时，容易出现文件锁冲突。SQLite 更适合这种小事务、高频读写的任务状态场景。

新的职责边界：

```text
stock_data/observe/observe.duckdb
  观察池、交易记录、笔记、K线事件、叙事、操作建议等业务数据

stock_data/runtime/jobs.sqlite
  system_job、system_job_item 等运行时任务状态
```

配置项：

```yaml
paths:
  runtime_dir: runtime
  jobs_db: jobs.sqlite
```

对应完整路径为：

```text
{data_dir}/{runtime_dir}/{jobs_db}
```

`trade-view-cli job-show`、`trade-view-cli job-items`、GUI 和未来 Agent 的 job 查询接口不变，仍然访问 server 的：

```text
GET /api/jobs/{job_id}
GET /api/jobs/{job_id}/items
GET /api/jobs/query
```

也就是说，这是 server 内部存储调整，对 CLI/API 使用者基本透明。
