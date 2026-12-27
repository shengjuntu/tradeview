# V4.9.2：短线 GUI 结构重排

这一版把 `trade-view-shortline` 的入口重新整理为三个清晰页面，避免把“事实查询”和“研究池判断”混在一起。

核心边界：

```text
当日涨停梯队：回答某一天发生了什么。
研究池股票研究：回答哪些股票曾经强过，现在模型怎么看。
条件查询：回答指定窗口内哪些股票涨停过。
```

## 1. 当日涨停梯队

页面名称：`当日涨停梯队`

用途：指定一个交易日，直观看当天所有涨停股票。

特点：

- 这是事实视图，不做生命周期判断。
- 按梯队展示：高板、二板、首板。
- 可选择显示炸板、跌停。
- 点击股票后，右侧快速查看：研究池/模型、K线、资金面、公告题材。

新增 API：

```text
GET /api/shortline/limit-up/day-ladder?trade_date=YYYYMMDD
```

## 2. 研究池股票研究

页面名称：`研究池股票研究`

用途：持续研究所有曾经涨停过的股票。

特点：

- 研究池只回答“哪些股票曾经强过”。
- 模型状态来自 `shortline_stock_state_snapshot` 的每日评估。
- 人工状态来自 `focus_level`。
- 支持按关注级别、模型动作、是否隐藏排除/屏蔽过滤。

关注级别：

```text
priority   重点关注
normal     一般关注
review     重新复查
low        低关注
excluded   已排除，但再次涨停可复查
blocked    硬屏蔽
```

## 3. 条件查询

页面名称：`条件查询`

用途：查询指定窗口内所有涨停过的股票。

典型使用：

```text
指定 end_date = 20260430
lookback = 120
查询过去 120 个交易日所有涨停样本
```

支持条件：

- 回看天数
- 最少涨停次数
- 最高连板数
- 代码/名称/题材/原因关键词
- 板块包含
- 涨停原因包含
- 当前关注级别

新增 API：

```text
GET /api/shortline/limit-up/limit-history?end_date=YYYYMMDD&lookback=120
```

返回字段包括：

```text
区间首次涨停日
最近涨停日
区间涨停次数
区间最高连板数
最近涨停原因
最近题材/板块
当前关注级别
当前模型状态
```

## 4. GUI 顶部同步按钮

顶部按钮：

```text
同步当日→构建→入池→评估
```

现在执行顺序是：

```text
1. limit-up-sync-daban
2. limit-up-build-canonical
3. limit-up-update-research-pool
4. limit-up-evaluate-research-pool
```

## 5. 右侧个股详情

三个页面点击股票后，右侧共用详情区：

```text
快速摘要
研究池/模型
K线结构
资金面
公告题材
```

## 6. 人工关注分级

右侧动作区保留人工分级：

```text
重点关注
一般关注
重新复查
低关注
排除
硬屏蔽
加入观察池
```

这与模型判断分离：

```text
模型判断：今天怎么看
人工关注：我准备怎么处理
```

## 7. 使用方式

```bat
pip install -e ".[gui]"
trade-view-server --config config/settings.yaml run
trade-view-shortline
```

