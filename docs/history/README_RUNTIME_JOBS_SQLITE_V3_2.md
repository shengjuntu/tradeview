# TradeView V3.2：Job 状态库迁移到 SQLite

本版把 JobManager 的状态存储从：

```text
stock_data/observe/observe.duckdb
```

迁移为：

```text
stock_data/runtime/jobs.sqlite
```

## 为什么迁移

`system_job` / `system_job_item` 是运行时状态，不是观察池业务数据。之前它们放在 `observe.duckdb` 里，会导致一个实际问题：

```text
后台 job worker 更新任务进度
  +
前台 CLI/GUI 高频轮询 /api/jobs/{job_id}
  ↓
Windows 下 DuckDB 文件锁冲突
```

典型报错：

```text
Cannot open file "...stock_data\observe\observe.duckdb": 另一个程序正在使用此文件，进程无法访问。
```

SQLite 更适合这种小事务、高频读写、任务状态轮询场景。

## 新的数据边界

```text
stock_data/observe/observe.duckdb
  观察池业务数据：watch_item、trade_record、note、fact_kline_event、fact_narrative_event 等

stock_data/runtime/jobs.sqlite
  运行时任务状态：system_job、system_job_item
```

## 新增配置

`config/settings.yaml`：

```yaml
paths:
  runtime_dir: runtime
  jobs_db: jobs.sqlite
```

默认完整路径：

```text
stock_data/runtime/jobs.sqlite
```

## API 和 CLI 不变

CLI 仍然使用：

```bash
trade-view-cli job-show --job-id <JOB_ID>
trade-view-cli job-items --job-id <JOB_ID>
```

HTTP API 仍然是：

```text
GET /api/jobs/{job_id}
GET /api/jobs/{job_id}/items
GET /api/jobs/query
```

这是 server 内部存储调整，对 CLI、GUI、Agent 基本透明。

## 调试建议

启动 server 后先检查：

```bash
trade-view-cli server-health
```

返回里应包含：

```text
jobs_db_path: .../stock_data/runtime/jobs.sqlite
```

再提交一个 job，例如：

```bash
trade-view-cli fundamentals-build-snapshot --symbols 300475
```

如果 job 轮询正常，不再出现 `observe.duckdb` 文件锁错误，说明迁移生效。
