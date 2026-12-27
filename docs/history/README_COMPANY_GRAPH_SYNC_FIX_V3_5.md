# V3.5 Company Graph Sync Fix

本版目标是把 `company_graph` 的同步链路先做稳，方便后续同步 Tushare 公司图谱相关数据。

## 核心边界

- Job 状态仍然写入 `stock_data/runtime/jobs.sqlite`
- company graph 业务数据仍然写入 `stock_data/company_graph/company_graph.duckdb`
- raw 数据仍然写入 `stock_data/company_graph/raw/`
- 本版不引入 warehouse，不引入 LLM，不改变 server/cli 分离架构

## 主要修复

### 1. 修复 Pandas DataFrame 判空问题

原代码中存在类似：

```python
df = adapter.fetch_xxx() or pd.DataFrame()
```

Pandas DataFrame 不能直接用于布尔判断，容易报：

```text
ValueError: The truth value of a DataFrame is ambiguous
```

本版新增 `_safe_df()`，统一处理 adapter 返回值。

### 2. 修复 `sync_themes` 重复函数定义残留

清理了 `services.py` 中重复的 `def sync_themes(...)` 残留，避免后续解析/运行风险。

### 3. 修复 company_graph job 统计字段

统一 engine 返回字段和 job runner 读取字段：

- `product_edges`
- `industry_edges`
- `theme_edges`
- `source_rows`
- `failed`
- `failed_items`

job item 的 `rows` 现在会正确记录边数量。

### 4. 增加 sync_manifest 覆盖

以下同步都会写 `company_graph.sync_manifest`：

- `company_basic`
- `products`
- `industries`
- `themes`
- `announcements`

manifest 会记录参数、raw 路径、状态和失败项摘要。

### 5. 增加 failed_items

行业和题材全量同步时，如果某个行业/题材接口失败，不再完全静默吞掉。

返回结果中会包含：

```json
{
  "failed": 2,
  "failed_items": [
    {
      "item_key": "index_member_all:index_code:801010.SI",
      "error": "...",
      "error_type": "..."
    }
  ]
}
```

### 6. 修复多股票公告索引同步

`fetch_anns_d(symbols=[...])` 现在会按 symbol 分别请求后合并，避免多个股票参数被忽略后退化成全市场公告查询。

### 7. 优化 `fina_mainbz_vip` 同步

`use_vip=True` 且指定 `period` 时，会先按 period 拉一次全量 VIP 数据，再按 symbol 切分，避免每个 symbol 重复请求一次同一 period。

## 建议调试顺序

启动 server：

```bash
trade-view-server --config config/settings.yaml run
```

另开终端：

```bash
trade-view server-health
trade-view company-graph-init
```

先测公司基础信息：

```bash
trade-view company-graph-sync-company-basics
trade-view company-graph-company --symbol 300475
```

测单股产品：

```bash
trade-view company-graph-sync-products --symbols 300475 --start-date 20220101 --end-date 20260426
trade-view company-graph-company --symbol 300475
```

测单股行业：

```bash
trade-view company-graph-sync-industries --src SW2021 --symbols 300475
trade-view company-graph-company --symbol 300475
```

测单股题材：

```bash
trade-view company-graph-sync-themes --provider ths --symbols 300475
trade-view company-graph-sync-themes --provider dc --symbols 300475
trade-view company-graph-company --symbol 300475
```

测公告索引：

```bash
trade-view company-graph-sync-anns --symbols 300475 --start-date 20240101 --end-date 20260426
trade-view company-graph-company --symbol 300475
```

确认单股跑通后，再尝试全量行业/题材：

```bash
trade-view company-graph-sync-industries --src SW2021 --no-wait
trade-view company-graph-sync-themes --provider ths --no-wait
trade-view company-graph-sync-themes --provider dc --no-wait
```

## 查询 job

```bash
trade-view job-show <job_id>
trade-view job-items <job_id>
```

job 数据库路径：

```text
stock_data/runtime/jobs.sqlite
```

业务数据库路径：

```text
stock_data/company_graph/company_graph.duckdb
```
