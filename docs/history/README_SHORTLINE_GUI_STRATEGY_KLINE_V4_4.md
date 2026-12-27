# V4.4 shortline GUI strategy candidates + K-line detail

本版继续保持 GUI 与 server 分离：`trade_view_gui` 只通过 HTTP API 访问 `trade-view-server`，不直接打开 DuckDB / parquet / Tushare。

## 新增功能

### 1. GUI 策略候选区

`trade-view-shortline` 顶部新增策略控制条：

- 策略：`pullback_channel_v1` / `1to2_v1`
- 最低分
- 数量
- `加载策略候选`
- `生成当日策略信号`
- `回到研究池`

常用流程：

```bat
trade-view-shortline
```

在 GUI 中选择交易日，例如 `20260430`，选择策略 `首板回踩通道`，点击：

```text
生成当日策略信号
加载策略候选
```

### 2. GUI K线结构详情

点击任意研究池股票或策略候选股票后，右侧新增 `K线结构` 页签。

显示：

- 收盘价
- MA5 / MA10 / MA20 / MA60
- 是否站上 MA20
- MA20 是否上行
- 20日 / 60日涨幅
- 20日 / 60日涨停次数
- 涨停 / 触板标记
- 策略信号标记
- 最近80根K线结构文本

如果安装了 `pyqtgraph`，会显示价格曲线和均线；否则会自动降级为文本面板。

安装 GUI 依赖：

```bat
pip install -e ".[gui]"
```

### 3. 新增只读 K线 API

新增 server API：

```text
GET /api/shortline/limit-up/stock/{symbol}/kline
```

参数：

```text
end_date=YYYYMMDD
lookback=180
strategy_name=pullback_channel_v1
```

返回：

- daily bars
- MA 指标
- 涨停/触板标记
- canonical 涨停事实
- strategy signals
- 简要趋势摘要

### 4. 修复 V4.3 GUI 两个小问题

- `_reset_client()` 中错误引用 `TradeViewHttpClient`，已改为 `TradeViewGuiApiClient`。
- job submit 返回结构为 `{'job': {'job_id': ...}}` 时，GUI 已兼容解析。

## 启动方式

先启动 server：

```bat
trade-view-server --config config/settings.yaml run
```

另开窗口：

```bat
trade-view-shortline
```

或：

```bat
trade-view-shortline --base-url http://127.0.0.1:8718
```

## 建议实战用法

1. 先同步/构建/更新当日研究池。
2. 加载 `pullback_channel_v1` 策略候选。
3. 点击候选股票。
4. 看右侧 `K线结构` 是否符合：首板后缩量回踩、MA20上行、重新站回通道。
5. 最后动作：观察 / 提醒 / 买入候选 / 放弃 / 加入观察池。
