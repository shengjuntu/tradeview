# trade_view.company_graph

首版公司—产品—行业—题材图谱子系统。

## 能力

- 公司节点：`stock_basic + stock_company`
- 产品节点与边：`fina_mainbz / fina_mainbz_vip`
- 行业节点与边：`index_classify + index_member_all`
- 题材节点与边：`ths_index + ths_member` 或 `dc_index + dc_member`
- 公告文档清单：`anns_d`

## CLI

```bash
trade-view company-graph-init
trade-view company-graph-sync-company-basics
trade-view company-graph-sync-products --symbols 600480,000001 --start-date 20220101
trade-view company-graph-sync-industries --src SW2021
trade-view company-graph-sync-themes --provider ths
trade-view company-graph-sync-anns --symbols 600480 --start-date 20240101 --end-date 20260420
trade-view company-graph-company --symbol 600480
trade-view company-graph-theme-search --theme-name 算力 --limit 50
trade-view company-graph-export-schema
```

## API

- `POST /api/company-graph/sync/company-basics`
- `POST /api/company-graph/sync/products`
- `POST /api/company-graph/sync/industries`
- `POST /api/company-graph/sync/themes`
- `POST /api/company-graph/sync/anns`
- `GET /api/company-graph/companies/{symbol}`
- `GET /api/company-graph/themes/search`
- `POST /api/company-graph/schema/export`

## 存储

- 原始表：`data_dir/company_graph/raw/.../*.parquet`
- 公告文件：`data_dir/company_graph/docs/anns_d/...`
- 图谱库：`data_dir/company_graph/company_graph.duckdb`

## V3.5.2 主营构成维度分类

`fina_mainbz` 的 `bz_item` 会混合产品、业务分部、地区和行业口径。V3.5.2 在 `company_product_edge` 中新增 `dimension_type` 字段，将主营构成标记为：

```text
product / segment / region / industry / other
```

`company-graph-company` 查询结果会额外返回：

```text
products           product + segment，兼容旧字段
business_segments  segment + industry
regions            region
mainbz             完整主营构成明细
```

这样可以保留完整主营构成，同时避免地区/行业数据污染产品节点。
