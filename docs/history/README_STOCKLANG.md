# trade_view.stocklang

`trade_view.stocklang` 是并入 `trade_view` 的股票分析子系统。

## 主要命令

```bash
trade-view stocklang-init
trade-view stocklang-build-features --symbols 600480,000001
trade-view stocklang-build-segments --symbols 600480
trade-view stocklang-build-signals --symbols 600480
trade-view stocklang-build-profiles --symbols 600480
trade-view stocklang-query --text "最近稳步上升的低位股票"
trade-view stocklang-stock --symbol 600480
trade-view stocklang-explain-stock --symbol 600480 --question "这只股票是不是低位转强？"
trade-view stocklang-eval-strategy --symbol 600480 --strategy-name shrink_pullback
trade-view stocklang-screen-strategy --strategy-name bull_trend
trade-view stocklang-readonly-sql --sql "select * from daily_feature_snapshot limit 5"
```

## build 流程

1. `build-features`：计算每只股票最新特征快照，写入 `daily_feature_snapshot`。
2. `build-segments`：按历史波段切分走势，写入 `price_segment`。
3. `build-signals`：基于 snapshot + segments 评估策略，写入 `strategy_signal`。
4. `build-profiles`：把 snapshot 转成语言画像，写入 `language_profile_history`。

## 增量/局部更新说明

- 传 `--symbols` 时，只替换这些 symbol 对应记录，不会清空整表。
- `build-features` 和 `build-segments` 支持 `--workers` 与进度条。

## 命名说明

`stocklang-explain-stock` 是分析服务层的“单股解释”接口，不是 agent。
未来的 `stocklang_agent` 会把它作为高层工具之一。
