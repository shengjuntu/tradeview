# V4.2 首板后回踩上升通道策略

策略名：`pullback_channel_v1`

## 定位

`1to2_v1` 是高压接力策略，依赖次日情绪和封板强度。`pullback_channel_v1` 则把首板视为强势股生命周期入口，等待首板后的回踩、缩量企稳和均线通道重新上行，寻找二次机会。

核心假设：

```text
首板出现 -> 市场确认强势/题材 -> 回踩不破结构 -> 缩量企稳 -> 上升通道延续/二波机会
```

## 样本池

来自 `fact_limit_stock_day`：

- 最近 N 日出现过涨停；
- 默认只取最近一次 `board_count <= 1` 的首板事件；
- 默认排除信号当天再次涨停的股票；
- 默认首板后 2 到 20 个交易日内才参与筛选。

## 打分维度

```text
score_total =
  0.25 * pullback_score
+ 0.30 * channel_score
+ 0.20 * strength_score
+ 0.15 * sector_catalyst_score
+ 0.10 * fundamental_score
```

含义：

- `pullback_score`：回踩幅度是否适中，是否缩量；
- `channel_score`：是否站上 MA10/MA20，MA20 是否上行，均线是否多头；
- `strength_score`：首板新鲜度、首板原因和标签；
- `sector_catalyst_score`：题材/板块热度；
- `fundamental_score`：基本面风险过滤。

## 配置文件

```text
config/strategies/pullback_channel_v1.yaml
```

关键参数：

```yaml
universe:
  lookback_days: 30
  min_days_after_limit: 2
  max_days_after_limit: 20

filters:
  min_pullback_pct: 3.0
  max_pullback_pct: 18.0
  max_volume_ratio_to_limit_day: 0.75
  require_close_above_ma20: true
  require_ma20_slope_up: true

execution:
  hold_days: 5
```

## 生成信号

```bat
trade-view limit-up-strategy-signal ^
  --strategy pullback_channel_v1 ^
  --trade-date 20260426 ^
  --config config/strategies/pullback_channel_v1.yaml
```

查看信号：

```bat
trade-view limit-up-strategy-signals ^
  --strategy pullback_channel_v1 ^
  --trade-date 20260426 ^
  --min-score 65
```

## 回测

```bat
trade-view limit-up-strategy-backtest ^
  --strategy pullback_channel_v1 ^
  --start-date 20250101 ^
  --end-date 20260426 ^
  --config config/strategies/pullback_channel_v1.yaml
```

或者：

```bat
run_strategy_pullback_channel_backtest.bat 20250101 20260426 65
```

## 参数扫描

```bat
trade-view limit-up-strategy-optimize ^
  --strategy pullback_channel_v1 ^
  --start-date 20250101 ^
  --end-date 20260426 ^
  --config config/strategies/pullback_channel_v1.yaml
```

或者：

```bat
run_strategy_pullback_channel_optimize.bat 20250101 20260426
```

## 注意

第一版执行模型是：次日开盘买入，持有 `hold_days` 个交易日后按收盘价退出。后续可以扩展为突破买入、回踩买入、止损/止盈、趋势持有等更接近实战的执行模型。
