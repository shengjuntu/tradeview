# TradeView 工程收口版变更说明

本版本聚焦“统一服务化架构”，主要改动如下：

## 1. 新增统一 API 工具

文件：

```text
src/trade_view/server/utils.py
```

新增：

```python
ok_response(data)
job_response(job_id, job_type)
```

用于统一返回：

```json
{"ok": true, "data": {...}}
```

## 2. fundamentals 纳入 server/job/client

文件：

```text
src/trade_view/server/routes/fundamentals.py
src/trade_view/clients/http_client.py
src/trade_view/app/cli.py
```

新增：

```text
POST /api/fundamentals/init
GET  /api/fundamentals/status
POST /api/fundamentals/sync/{table_name}/submit
POST /api/fundamentals/sync-all/submit
POST /api/fundamentals/build/snapshot/submit
```

CLI 新增并接通：

```text
fundamentals-init
fundamentals-sync
fundamentals-sync-all
fundamentals-build-snapshot
fundamentals-stock
fundamentals-explain-stock
fundamentals-export-schema
```

## 3. knowledge 纳入统一 envelope/job/client

文件：

```text
src/trade_view/server/routes/knowledge.py
src/trade_view/clients/http_client.py
src/trade_view/app/cli.py
```

`knowledge-sync` 走 job，查询类接口返回统一 `ok/data`。

## 4. company_graph 纳入统一 envelope/job/client

文件：

```text
src/trade_view/server/routes/company_graph.py
src/trade_view/clients/http_client.py
src/trade_view/app/cli.py
```

新增 submit 接口：

```text
/sync/company-basics/submit
/sync/products/submit
/sync/industries/submit
/sync/themes/submit
/sync/anns/submit
```

其中 products 按 symbol 记录 job item，便于失败定位。

## 5. limit_up 纳入统一 envelope/job/client

文件：

```text
src/trade_view/server/routes/limit_up.py
src/trade_view/clients/http_client.py
src/trade_view/app/cli.py
```

以下任务接入 job：

```text
limit-up-build-pool
limit-up-build-next-day-labels
limit-up-daily-run
limit-up-eval-day
```

## 6. 新增功能总 README

文件：

```text
README_FUNCTIONS.md
```

作为后续策略研究基础文档，说明安装、启动、模块功能、推荐工作流和主要 CLI 命令。

## 7. 清理工程杂物

删除：

```text
__pycache__/
*.egg-info/
outputs/logs/
```

避免把运行缓存和日志带入源码包。
