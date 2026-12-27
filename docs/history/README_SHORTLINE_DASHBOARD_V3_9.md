# V3.9 短线强势股生命周期看板 GUI

V3.9 新增 PyQt6 桌面看板：`trade-view-shortline`。

它不直接读取 DuckDB，而是通过 HTTP 访问 `trade-view-server`，用于实战浏览和处理 V3.8 建立的短线研究池。

## 启动

先启动 server：

```bat
trade-view-server --config config/settings.yaml run
```

另开窗口启动 GUI：

```bat
trade-view-shortline
```

或：

```bat
trade_view_shortline.bat
```

指定 server：

```bat
trade-view-shortline --base-url http://127.0.0.1:8718
```

## 功能范围

### 1. 研究池浏览

GUI 读取：

```text
GET /api/shortline/limit-up/research-pool
```

支持按生命周期和动作倾向筛选：

- 今日新涨停
- 首板观察
- 晋级观察
- 高标
- 断板
- 退潮冷却
- 已入观察池
- 已放弃
- 长期熊市

动作倾向：

- 观察
- 提醒
- 买入候选
- 持有
- 放弃

### 2. 个股详情

点击股票后读取：

```text
GET /api/shortline/limit-up/research-pool/{symbol}
```

显示：

- 生命周期摘要
- 研究事件时间线
- 最近涨停事实
- 生成的提醒

### 3. 最后动作

右侧动作区提供：

- 加入观察池
- 放弃
- 标记长期熊市
- 继续观察
- 设置提醒
- 买入候选
- 持有

对应 API：

```text
POST /api/shortline/limit-up/research-pool/mark
POST /api/shortline/limit-up/research-pool/promote-observe
```

### 4. 当日一键刷新

顶部“同步当日→构建→更新”会依次执行：

1. `limit_up_daban_sync_day_submit`
2. `limit_up_build_canonical_day_submit`
3. `limit_up_update_research_pool_day_submit`

适合盘后或实战前一键刷新数据。

## 明天实战建议

```bat
trade-view-server --config config/settings.yaml run
trade-view-shortline
```

在 GUI 中输入交易日，点击“同步当日→构建→更新”，然后重点看：

1. 买入候选
2. 高标
3. 晋级观察
4. 断板
5. 提醒

第一版 GUI 暂不做 K 线图和复杂题材热力图，目标是先把“分类浏览 + 最后动作”跑通。
