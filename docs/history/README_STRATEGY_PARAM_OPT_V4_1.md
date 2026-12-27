# V4.1 策略参数配置化与参数扫描

V4.1 把 V4.0 固定参数的 `1to2_v1` 改造成“策略函数 + 参数配置 + 回测扫描”的形态。

## 1. 核心理念

```text
策略 = 函数 + 参数
信号 = 策略函数在某个交易日的输出
回测 = 用历史数据评估一组参数
优化 = 扫描多组参数，比较胜率、收益、回撤
```

## 2. 策略配置文件

默认示例：

```text
config/strategies/1to2_v1.yaml
```

主要配置块：

```yaml
filters:
  exclude_long_bear: true
  max_open_times: 3
  max_turnover_rate: 45

score_weights:
  trend: 0.25
  capital: 0.30
  sector: 0.30
  fundamental: 0.15

thresholds:
  candidate: 65
  strong: 80
  weak: 50

execution:
  entry_mode: next_open
  exit_mode: next_close
  fee_rate: 0.0005
  slippage_rate: 0.001
```

## 3. 生成信号

```bat
trade-view limit-up-strategy-signal ^
  --strategy 1to2_v1 ^
  --trade-date 20260426 ^
  --config config/strategies/1to2_v1.yaml
```

临时覆盖参数：

```bat
trade-view limit-up-strategy-signal ^
  --strategy 1to2_v1 ^
  --trade-date 20260426 ^
  --config config/strategies/1to2_v1.yaml ^
  --param thresholds.candidate=70 ^
  --param filters.max_open_times=2
```

## 4. 回测

```bat
trade-view limit-up-strategy-backtest ^
  --strategy 1to2_v1 ^
  --start-date 20250101 ^
  --end-date 20260426 ^
  --config config/strategies/1to2_v1.yaml
```

## 5. 参数扫描

使用配置文件里的 `optimization.grid`：

```bat
trade-view limit-up-strategy-optimize ^
  --strategy 1to2_v1 ^
  --start-date 20250101 ^
  --end-date 20260426 ^
  --config config/strategies/1to2_v1.yaml
```

命令行指定扫描网格：

```bat
trade-view limit-up-strategy-optimize ^
  --strategy 1to2_v1 ^
  --start-date 20250101 ^
  --end-date 20260426 ^
  --config config/strategies/1to2_v1.yaml ^
  --grid-param thresholds.candidate=60,65,70,75 ^
  --grid-param filters.max_open_times=1,2,3 ^
  --grid-param score_weights.sector=0.25,0.30,0.35
```

辅助脚本：

```bat
run_strategy_1to2_optimize.bat 20250101 20260426
```

## 6. 结果指标

优化结果按 `--sort-by` 排序，默认 `total_return_pct`。常用字段：

```text
total_trades
win_rate
avg_return_pct
total_return_pct
max_drawdown_pct
hit_next_limit_up_rate
params_json
```

## 7. 注意

参数扫描容易过拟合。建议拆分：

```text
训练期：调参
验证期：验证
模拟实战期：固定参数观察
```
