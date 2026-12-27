# V4.9.1：研究池入池逻辑与每日模型评估解耦

这一版修正短线研究池的底层边界：

```text
研究池回答：哪些股票曾经强过？
模型评估回答：这些股票今天怎么看？
人工标记回答：我准备怎么处理？
```

## 1. 研究池只负责“涨停入池”

`limit-up-update-research-pool` 现在只做：

```text
读取 fact_limit_stock_day
只选择 is_limit_up = true 的股票
写入 / 更新 shortline_research_pool
更新涨停事实统计
写入涨停入池事件
```

它不再负责判断：

```text
冷却
退潮
二波
趋势破位
买入候选
放弃
```

这些判断由新的每日模型评估完成。

## 2. 被排除股票再次涨停会重新进入复查

涨停是强信号。以前人工标记为“排除 / 低关注”的股票，如果再次涨停，现在会：

```text
继续更新研究池
focus_level = review
写入 reactivated_by_limit_up 事件
生成复查提醒
```

只有 `focus_level = blocked` 才表示硬屏蔽，不自动复活。

## 3. 新增关注分级

`shortline_research_pool` 新增：

```text
focus_level
manual_status
manual_tags
manual_note
last_reactivated_at
limit_count_total
```

`focus_level` 支持：

```text
priority   重点关注
normal     一般关注
review     重新复查
low        低关注
excluded   已排除，可被再次涨停唤回
blocked    硬屏蔽/黑名单，不自动唤回
```

## 4. 新增每日模型评估表

新增表：

```text
shortline_stock_state_snapshot
```

每只研究池股票每天一条模型判断：

```text
trade_date
symbol
model_name
model_version
state
sub_state
action_bias
trend_score
capital_score
sector_score
catalyst_score
risk_score
final_score
confidence
reason
features_json
created_at
```

第一版模型：

```text
trend_lifecycle_v1
```

它会结合：

```text
涨停历史
最近涨停距离
连板高度
K线 MA20 / MA20 斜率
20日涨幅
回踩幅度
关注等级
```

输出类似：

```text
first_board_watch
strong_continuation
pullback_watch
second_wave_watch
cooldown_watch
trend_breakdown
blocked
```

## 5. 新增命令

每天正常流程：

```bat
trade-view limit-up-sync-daban --trade-date 20260430 --apis core
trade-view limit-up-build-canonical --trade-date 20260430
trade-view limit-up-update-research-pool --trade-date 20260430
trade-view limit-up-evaluate-research-pool --trade-date 20260430 --lookback 120
trade-view limit-up-research-pool --trade-date 20260430 --active-only
```

更新研究池的职责变成：

```bat
trade-view limit-up-update-research-pool --trade-date 20260430
```

每日模型评估单独执行：

```bat
trade-view limit-up-evaluate-research-pool --trade-date 20260430 --lookback 120
```

查看研究池时可以带模型日期：

```bat
trade-view limit-up-research-pool --trade-date 20260430 --active-only --limit 100
```

查看复活复查股票：

```bat
trade-view limit-up-research-pool --focus-level review --trade-date 20260430
```

人工标记关注级别：

```bat
trade-view limit-up-mark-research --symbol 300475 --focus-level priority --reason "强主线核心"
trade-view limit-up-mark-research --symbol 300475 --focus-level low --reason "封板质量一般"
trade-view limit-up-mark-research --symbol 300475 --focus-level excluded --reason "暂不符合交易习惯"
trade-view limit-up-mark-research --symbol 300475 --focus-level blocked --reason "硬风险，长期屏蔽"
```

## 6. GUI 调整

`trade-view-shortline` 的“同步当日→构建→更新”现在会多跑一步：

```text
同步打板数据
构建 canonical
更新研究池成员
每日模型评估
```

研究池列表新增展示：

```text
关注级别
模型状态
模型动作
模型分
累计涨停
```

动作按钮含义调整为关注分级：

```text
观察       -> normal
提醒       -> review
买入候选   -> priority
持有       -> priority
放弃       -> excluded
长期熊市   -> blocked
```

## 7. 兼容说明

为了不破坏旧 GUI 和旧 API，`shortline_research_pool` 中仍保留：

```text
research_stage
research_status
action_bias
active_score
exclude_flag
```

但 V4.9.1 以后它们只是兼容字段，不再代表真正的模型生命周期判断。真正状态以 `shortline_stock_state_snapshot` 为准。
