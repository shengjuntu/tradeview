# V4.0：1进2策略信号 + 回测引擎第一版

这一版把短线模块从“生命周期研究池”推进到“策略研究平台”的第一步：

```text
打板 raw 数据
  ↓
canonical 统一事实表
  ↓
1to2_v1 策略信号
  ↓
次日标签
  ↓
回测交易与统计
```

## 一、策略定位

`1to2_v1` 用于从当日首板股票中筛选次日可能晋级二板的候选。

它不是交易指令，而是研究信号。默认第一版执行模型是：

```text
信号日：T 日首板
入场日：T+1 开盘价
退出日：T+1 收盘价
```

同时记录：

```text
T+1 是否收盘涨停
T+1 是否触及涨停
T+1 开盘到最高收益
T+1 开盘到最低回撤
```

## 二、四维打分

`1to2_v1` 使用规则版四维打分：

```text
score_total =
  0.25 * trend_score
+ 0.30 * capital_score
+ 0.30 * sector_catalyst_score
+ 0.15 * fundamental_score
```

### 1. 趋势面 trend_score

主要看：

```text
是否站上 MA20
MA5 / MA10 / MA20 是否多头
是否接近 20 日新高
近 20 / 60 日涨幅
是否长期弱势
涨停日成交额放大是否适中
```

### 2. 资金面 capital_score

主要看：

```text
首次封板时间
炸板次数 / 开板次数
封单金额与成交额比例
换手率区间
```

### 3. 题材/消息面 sector_catalyst_score

主要看：

```text
是否有涨停原因
是否有 tag
是否命中当日强势板块
板块热度 hot_score / 涨停数量
```

### 4. 基本面 fundamental_score

主要是风险过滤，不是价值选股：

```text
quality_score
cashflow_quality_score
financial_risk_score
audit_risk_flag
```

如果没有 fundamentals 数据，默认给中性分，不阻塞短线策略。

## 三、新增表

写入：

```text
stock_data/shortline/limit_up/limit_up.duckdb
```

新增表：

```text
strategy_feature_snapshot
strategy_signal
strategy_label_stock_day
strategy_backtest_run
strategy_backtest_trade
```

## 四、命令

初始化 / schema migration：

```bat
trade-view limit-up-init
```

同步打板数据并构建 canonical：

```bat
trade-view limit-up-sync-daban --trade-date 20260426 --apis core
trade-view limit-up-build-canonical --trade-date 20260426
```

生成 1进2 信号：

```bat
trade-view limit-up-strategy-signal --strategy 1to2_v1 --trade-date 20260426
```

查看信号：

```bat
trade-view limit-up-strategy-signals --strategy 1to2_v1 --trade-date 20260426 --min-score 65
```

回测：

```bat
trade-view limit-up-strategy-backtest --strategy 1to2_v1 --start-date 20250101 --end-date 20260426 --min-score 65
```

查看回测列表：

```bat
trade-view limit-up-strategy-backtest-runs --strategy 1to2_v1
```

查看某次回测交易明细：

```bat
trade-view limit-up-strategy-backtest-show --run-id <run_id>
```

## 五、建议实战流程

每天盘后：

```bat
trade-view limit-up-sync-daban --trade-date YYYYMMDD --apis core
trade-view limit-up-build-canonical --trade-date YYYYMMDD
trade-view limit-up-update-research-pool --trade-date YYYYMMDD
trade-view limit-up-strategy-signal --trade-date YYYYMMDD
trade-view limit-up-strategy-signals --trade-date YYYYMMDD --min-score 65
```

阶段性研究：

```bat
trade-view limit-up-strategy-backtest --start-date 20250101 --end-date 20260426 --min-score 65
```

## 六、注意

第一版回测使用的是简化执行模型：次日开盘买、次日收盘卖。后续可以继续扩展：

```text
回封买入
突破买入
竞价过滤
封单强度过滤
炸板卖出
次日不及预期卖出
持有 N 日
```
