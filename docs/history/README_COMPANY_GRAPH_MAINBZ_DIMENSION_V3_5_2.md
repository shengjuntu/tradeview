# V3.5.2 company_graph mainbz dimension fix

本版针对 `fina_mainbz` 主营业务构成数据做一次小范围修复，目标是避免“产品图谱”被地区口径、行业口径污染。

## 背景

Tushare `fina_mainbz` 的 `bz_item` 并不全是产品。它可能混合：

- 产品 / 具体业务：如 `减速离合器`、`代理分销商品`
- 业务分部：如 `电子元器件业务`、`其他业务`
- 地区构成：如 `国外`、`中国大陆`、`其他业务(地区)`
- 行业口径：如 `电子元器件分销(行业)`、`房产及租赁服务业`

如果全部写入 `product_node`，后续公司—产品图谱会被污染。

## 改动

### 1. `company_product_edge` 新增字段

```text
 dimension_type TEXT
```

取值：

```text
product   具体产品
segment   业务分部 / 经营口径
region    地区构成
industry  行业构成
other     其他未归类
```

已有 DuckDB 会在 server 启动或 engine 初始化时自动补列。

### 2. `product_node` 只写入 product / segment

`region` 和 `industry` 类型仍保留在 `company_product_edge`，但不再写入 `product_node`，避免污染产品节点。

### 3. `company-graph-company` 返回分组

返回结构新增：

```json
{
  "products": [],
  "business_segments": [],
  "regions": [],
  "mainbz": []
}
```

含义：

- `products`: product + segment，用于兼容旧字段，但不再包含 region。
- `business_segments`: segment + industry，用于看业务/行业构成。
- `regions`: region，用于看地区构成。
- `mainbz`: 完整主营构成明细。

### 4. `sync_products` 返回维度统计

例如：

```json
{
  "product_edges": 20,
  "dimension_counts": {
    "industry": 4,
    "product": 1,
    "region": 4,
    "segment": 11
  }
}
```

## 测试建议

重启 server：

```bash
trade-view-server --config config/settings.yaml run
```

重新同步产品：

```bash
trade-view company-graph-sync-products --symbols 300475 --start-date 20220101 --end-date 20260426
```

查询：

```bash
trade-view company-graph-company --symbol 300475
```

重点检查：

- `regions` 中应出现 `国外`、`中国大陆` 等。
- `products` 中不应再出现纯地区口径。
- `mainbz` 中仍保留全部构成，方便排查。

