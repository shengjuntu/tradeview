# V3.5.5 company_graph cninfo announcements

本版把 `company-graph-sync-anns` 的默认公告来源从 Tushare `anns_d` 改为巨潮资讯 `cninfo`。

## 背景

Tushare 的 `anns_d` 是单独权限接口，不属于普通积分接口。很多 token 调用时可能不报错但返回 0 行。

巨潮资讯公开公告查询可作为第一阶段的免费公告索引通道。本版只同步公告索引和 PDF URL，不默认下载 PDF，也不做正文解析。

## 命令

默认使用巨潮：

```bat
trade-view company-graph-sync-anns --symbols 300475 --start-date 20240101 --end-date 20260426
```

等价于：

```bat
trade-view company-graph-sync-anns --provider cninfo --symbols 300475 --start-date 20240101 --end-date 20260426
```

如果已经购买 Tushare 公告权限，可以显式使用：

```bat
trade-view company-graph-sync-anns --provider tushare --symbols 300475 --start-date 20240101 --end-date 20260426
```

## 数据落盘

巨潮 raw 数据：

```text
stock_data/company_graph/raw/cninfo_anns/<symbol>_<start>_<end>.parquet
```

公告文档索引：

```text
stock_data/company_graph/docs/cninfo/<symbol>/<doc_id>.json
stock_data/company_graph/docs/cninfo/<symbol>/<doc_id>.md
```

数据库表：

```text
stock_data/company_graph/company_graph.duckdb
  company_doc_manifest
```

其中 `source_type = cninfo`。

## 注意事项

1. 本版只同步公告索引和 PDF URL。
2. 不默认下载 PDF，避免全市场同步时文件量过大。
3. 全量同步时建议控制节奏，先从观察池或候选股开始。
4. 如果巨潮网页接口变化，适配器可能需要调整参数。
5. 免费网页接口请控制频率，不要高并发抓取。

## 批处理脚本

本版附带：

```text
sync_company_graph_one_sync_only_v3.bat
sync_company_graph_full_no_init.bat
```

二者公告同步默认显式使用：

```bat
--provider cninfo
```
