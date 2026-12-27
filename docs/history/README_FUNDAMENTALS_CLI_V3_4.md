# V3.4 fundamentals CLI 输出整理

本版目标是让 `fundamentals` 进入更适合策略研究日常使用的状态：默认输出更短、更清楚；完整原始 JSON 仍然可以通过显式参数查看。

## 核心变化

### 1. `fundamentals-stock` 默认输出简洁画像

```bash
trade-view fundamentals-stock --symbol 300475
```

默认只输出：

- 报告期 / 公告日
- summary
- tags
- strengths 前 3 条
- risks 前 3 条
- watch_points 前 3 条
- scores
- key_metrics
- snapshot_version

完整原始快照仍可查看：

```bash
trade-view fundamentals-stock --symbol 300475 --raw
```

也可以输出人类可读格式：

```bash
trade-view fundamentals-stock --symbol 300475 --text
```

### 2. `fundamentals-explain-stock` 默认不再返回完整 snapshot

```bash
trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司成长性和现金流质量怎么样？"
```

默认返回结构化解释，但不再把完整 `snapshot` 嵌入结果中，避免 CLI 输出过长。

需要完整 snapshot 时：

```bash
trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司成长性和现金流质量怎么样？" --with-snapshot
```

需要人类可读格式：

```bash
trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司成长性和现金流质量怎么样？" --text
```

### 3. 中文标点清理

修复了之前出现的：

```text
。；
。。
```

现在使用统一的中文列表拼接逻辑。

### 4. 风险分语义更清楚

保留底层字段：

```text
financial_risk_score
```

但在解释和 summary 里标注：

```text
财务风险分（越高风险越高）
```

同时 explain 的 `scores` 中新增展示字段：

```text
financial_safety_score = 1 - financial_risk_score
```

### 5. 业绩预告展示口径优化

业绩预告现在会展示成类似：

```text
业绩预告：2026Q1 归母净利润预计 11.40 亿元–14.80 亿元，同比 6714.72%–8747.18%，类型 预增，公告日 2026-04-07。
```

其中 Tushare `forecast.net_profit_min/max` 保持原始 `万元` 口径保存，仅在解释层转换为亿元展示。

### 6. 业绩快报不再默认混入不同报告期解释

如果：

```text
snapshot.end_date != express_end_date
```

则业绩快报只保留在原始 snapshot 中，不进入默认解释文本，避免把年报快报和一季报混在一起。

## 建议测试

```bash
trade-view fundamentals-build-snapshot --symbols 300475

trade-view fundamentals-stock --symbol 300475
trade-view fundamentals-stock --symbol 300475 --text
trade-view fundamentals-stock --symbol 300475 --raw

trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司成长性和现金流质量怎么样？"
trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司成长性和现金流质量怎么样？" --text
trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司成长性和现金流质量怎么样？" --with-snapshot
```
