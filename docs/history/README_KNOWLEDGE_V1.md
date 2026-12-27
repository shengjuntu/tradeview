# Trade View Knowledge V1

新增 `trade_view.knowledge` 子系统，统一承接 Tushare 文本类数据：

- `anns_d` 上市公司公告元数据与原文链接
- `research_report` 券商研报
- `news` 新闻快讯
- `irm_qa_sh` 上证 e 互动问答
- `irm_qa_sz` 深证互动易问答

## 存储设计

- 原始/归一化文本文件：`data_dir/knowledge/raw` 与 `data_dir/knowledge/normalized`
- DuckDB 索引：`data_dir/knowledge/knowledge.duckdb`
- schema 导出：`data_dir/knowledge/workspace/schema`

## CLI

```bash
trade-view knowledge-init
trade-view knowledge-sync --source-type anns_d --symbols 600480,000001 --start-date 20240101 --end-date 20260420
trade-view knowledge-sync --source-type research_report --symbols 600480 --start-date 20250101 --end-date 20260420
trade-view knowledge-sync --source-type news --start-date "2026-04-20 09:00:00" --end-date "2026-04-20 15:30:00" --src cls
trade-view knowledge-sync --source-type irm_qa_sh --symbols 600480 --start-date 20250101 --end-date 20260420
trade-view knowledge-search --keyword 算力 --limit 20
trade-view knowledge-stock --symbol 600480 --limit 50
trade-view knowledge-manifests
trade-view knowledge-export-schema
```

## API

- `POST /api/knowledge/sync/{source_type}`
- `POST /api/knowledge/sync/{source_type}/submit`
- `POST /api/knowledge/search`
- `GET /api/knowledge/stocks/{symbol}/docs`
- `GET /api/knowledge/manifests`
- `POST /api/knowledge/schema/export`

## Job 化

本轮也给 `limit_up` 增加了服务端 job 提交入口：

- `POST /api/shortline/limit-up/build/pool/submit`
- `POST /api/shortline/limit-up/build/next-day-labels/submit`
- `POST /api/shortline/limit-up/daily-run/submit`
- `POST /api/shortline/limit-up/eval/day/submit`

这样以后前端、桌面端或后续 agent 都可以直接走长任务接口。
