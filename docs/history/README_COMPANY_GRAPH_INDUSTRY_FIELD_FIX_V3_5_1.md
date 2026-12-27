# V3.5.1 company_graph 行业同步字段兼容修复

## 背景

`company-graph-sync-industries --src SW2021 --symbols 300475` 在部分 Tushare `index_member_all` 返回中会失败：

```text
index_member_all result missing required column: con_code
```

原因是 `index_member_all` 不同版本/不同参数下返回字段不完全一致。申万行业常见返回包含：

```text
ts_code, l1_code, l1_name, l2_code, l2_name, l3_code, l3_name, in_date, out_date, is_new
```

而不是旧代码假设的：

```text
con_code, index_code
```

## 修复

新增字段兼容逻辑：

- 股票代码列按优先级识别：`con_code` / `ts_code` / `code` / `symbol`
- 行业代码列按优先级识别：`index_code` / `industry_code` / `l3_code` / `l2_code` / `l1_code`
- 行业名称列按对应层级识别：`industry_name` / `l3_name` / `l2_name` / `l1_name`
- 对 SW2021，默认使用最深层级 `l3_code` 作为公司行业边
- 错误信息会输出实际 columns，便于继续调试不同 Tushare 返回格式

## 测试建议

```bash
trade-view-server --config config/settings.yaml run
```

另开终端：

```bash
trade-view company-graph-sync-industries --src SW2021 --symbols 300475
trade-view company-graph-company --symbol 300475
```

如果成功，`company_graph/company_graph.duckdb` 中应写入：

```text
industry_node
industry_hierarchy_edge
company_industry_edge
```
