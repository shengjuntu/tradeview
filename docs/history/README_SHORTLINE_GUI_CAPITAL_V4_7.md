# V4.7 短线 GUI 资金面 / 龙虎榜摘要

本版在 V4.6 的短线 GUI 基础上，补齐独立的资金面与龙虎榜摘要能力，服务于打板、回踩通道、强势股生命周期跟踪。

## 新增 API

```text
GET /api/shortline/limit-up/stock/{symbol}/capital
```

参数：

```text
end_date   可选，截止日期，格式 YYYYMMDD 或 YYYY-MM-DD
lookback   可选，默认 60，读取最近 N 条涨停事实和龙虎榜日汇总
seat_limit 可选，默认 80，读取最近 N 条龙虎榜席位明细
```

返回内容包括：

```text
capital_score              资金面综合分
quality_level              强 / 较强 / 中性 / 弱
board_quality              封板质量摘要
latest_fact                最近涨停事实
  first_limit_time         首封时间
  last_limit_time          末封时间
  open_times               炸板次数
  seal_amount              封单金额
  amount                   成交额
  turnover_rate            换手率

dragon_tiger_summary       龙虎榜日汇总摘要
  buy_amount_sum           龙虎榜买入合计
  sell_amount_sum          龙虎榜卖出合计
  net_buy_sum              龙虎榜净买合计
  reasons                  上榜原因

seat_summary               龙虎榜席位结构
  institution_net_buy      机构净买
  top_net_buy_seats        净买席位 Top
  top_net_sell_seats       净卖席位 Top
  seat_type_stats          席位类型汇总

checklist                  资金面检查清单
timeline                   资金事件时间线
facts                      涨停事实明细
dragon_tiger               龙虎榜日汇总明细
seats                      席位明细
```

## GUI 变化

启动：

```bat
trade-view-server --config config/settings.yaml run
trade-view-shortline
```

点击任意股票后，右侧 `资金面` 页签现在会优先读取新 API，显示：

```text
资金面状态 / 资金分 / 质量等级
封板质量判断
龙虎榜判断
席位结构判断
资金面检查清单
净买席位 Top
净卖席位 Top
席位类型汇总
资金事件时间线
龙虎榜日汇总明细
席位明细
```

如果新 API 读取失败，会自动回退到 V4.5 的四维闭环资金摘要。

## 数据来源

V4.7 不新增数据库表，直接读取已有 canonical 表：

```text
fact_limit_stock_day
fact_dragon_tiger_day
fact_dragon_tiger_seat
shortline_research_pool
```

这些表来自：

```bat
trade-view limit-up-sync-daban --trade-date YYYYMMDD --apis all
trade-view limit-up-build-canonical --trade-date YYYYMMDD
trade-view limit-up-update-research-pool --trade-date YYYYMMDD
```

如果没有龙虎榜接口权限或未同步 `top_list/top_inst`，资金面仍会显示封板质量，但龙虎榜和席位部分会提示缺失。

## 建议实战用法

短线候选股优先看：

```text
1. 封板质量是否强：早封、少炸板、封单/成交额较好、换手健康
2. 龙虎榜是否正反馈：净买为正、上榜原因合理
3. 席位结构是否加分：机构或强势席位净买，净卖压力不大
4. 与 K线和题材是否共振：资金强，但 K线破位或题材退潮时要降级
```

## 检查

本版已通过：

```text
python -m compileall src scripts
python scripts/check_gui_remote_only.py
```
