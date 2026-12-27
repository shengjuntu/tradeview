# V3.3 Fundamentals Polish：基本面画像增强版

本版在 V3.2 `jobs.sqlite` 运行时任务库基础上，继续打磨 `fundamentals` 模块的解释层和 snapshot 结构。

## 1. 目标

V3.3 不改变 server/cli 分离架构，不改 Tushare 同步主流程，重点解决两个问题：

1. `fundamentals-explain-stock` 之前偏“原始数据直出”，金额单位和风险提示不够适合人读。
2. `fundamental_snapshot` 之前只有 `tags_json`，缺少可被策略研究、GUI、Agent 直接消费的结构化诊断字段。

## 2. 新增 snapshot 字段

`fundamental_snapshot` 新增以下字段：

| 字段 | 含义 |
|---|---|
| `forecast_end_date` | 业绩预告报告期 |
| `forecast_ann_date` | 业绩预告发布日期 |
| `forecast_type` | 业绩预告类型 |
| `forecast_unit` | 业绩预告净利润原始单位，当前按 `万元` 标注 |
| `express_end_date` | 业绩快报报告期 |
| `express_ann_date` | 业绩快报发布日期 |
| `warning_flags_json` | 机器可读风险/异常 flag |
| `strengths_json` | 结构化亮点列表 |
| `risks_json` | 结构化风险列表 |
| `watch_points_json` | 后续跟踪要点列表 |

`snapshot_version` 从 `v1` 升级为 `v2`。

## 3. 兼容旧数据库

`FundamentalsRepository.ensure_schema()` 会自动执行：

```sql
ALTER TABLE fundamental_snapshot ADD COLUMN IF NOT EXISTS ...
```

因此已有的：

```text
stock_data/fundamentals/fundamentals.duckdb
```

不需要手工删除。重启 server 后重新执行：

```bash
trade-view fundamentals-build-snapshot --symbols 300475
```

即可生成 v2 snapshot。

本版同时修复了插入逻辑：`replace_table()` / `replace_symbols()` 现在使用显式列名插入，避免旧表列顺序与新 DataFrame 列顺序不一致时出错。

## 4. explain 输出增强

`fundamentals-explain-stock` 现在返回：

```json
{
  "symbol": "300475",
  "question": "这家公司成长性和现金流质量怎么样？",
  "answer": "...",
  "summary": "...",
  "tags": [],
  "strengths": [],
  "risks": [],
  "watch_points": [],
  "warning_flags": [],
  "scores": {},
  "snapshot": {}
}
```

主要变化：

- 金额从原始数字变为 `亿元 / 万元 / 元`。
- 百分比和比率统一格式化。
- 增加亮点、风险、跟踪要点三段结构化输出。
- 增加机器可读 `warning_flags`，方便后续 GUI/Agent/策略筛选使用。
- 业绩预告净利润按 `万元` 口径显示，同时保留 raw snapshot 原始值。

## 5. 当前诊断规则

当前是规则模型，不调用大模型。

亮点规则包括：

- 成长分高。
- 收入同比高增长。
- 净利润同比高增长。
- 单季净利润同比高增长。
- ROE 较高。
- 经营现金流/利润比大于 1。

风险和 warning 规则包括：

| flag | 触发条件 |
|---|---|
| `HIGH_DEBT_TO_ASSETS` | 资产负债率 >= 70% |
| `LOW_QUICK_RATIO` | 速动比率 < 1 |
| `LOW_CURRENT_RATIO` | 流动比率 < 1 |
| `HIGH_INVENTORY_GROWTH` | 存货同比 >= 100% |
| `HIGH_AR_GROWTH` | 应收同比 >= 50% |
| `LOW_GROSS_MARGIN` | 毛利率 < 10% |
| `LOW_OCF_TO_PROFIT` | 经营现金流/利润比 < 0.5 |
| `EXTREME_PROFIT_YOY` | 净利润同比或单季净利润同比 >= 500% |
| `LOW_MARGIN_HIGH_GROWTH` | 毛利率低且收入高增长 |
| `HIGH_FINANCIAL_RISK_SCORE` | 财务风险分 >= 0.65 |

## 6. 推荐测试

```bash
trade-view-server --config config/settings.yaml run
```

另开终端：

```bash
trade-view fundamentals-build-snapshot --symbols 300475
trade-view fundamentals-stock --symbol 300475
trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司成长性和现金流质量怎么样？"
```

期望看到：

- `snapshot_version = v2`
- 输出中出现 `strengths / risks / watch_points / warning_flags`
- 金额显示为 `亿元` 等中文单位
- 风险标签能够覆盖高负债、存货快速上升、低毛利高增长等情况

## 7. 仍未引入 LLM

本版没有调用大模型，也没有新增 prompt。原因是：基本面解释应先有稳定、可回测、可测试的规则摘要。后续可以新增：

```bash
trade-view fundamentals-llm-explain-stock --symbol 300475
```

让 LLM 在规则摘要基础上做研报式润色，但不建议替代当前规则解释层。
