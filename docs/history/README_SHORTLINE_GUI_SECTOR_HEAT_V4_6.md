# V4.6 shortline GUI sector heat / market brief

本版继续保持 GUI 独立包结构，只通过 `trade-view-server` HTTP API 读取数据，不直接访问 DuckDB。

## 新增能力

### 1. 市场/板块热度 API

新增只读接口：

```text
GET /api/shortline/limit-up/market/brief?trade_date=YYYYMMDD
GET /api/shortline/limit-up/sector-heat?trade_date=YYYYMMDD&lookback=20&limit=80
GET /api/shortline/limit-up/sector-stocks?sector_name=xxx&trade_date=YYYYMMDD&lookback=20&limit=200
```

用于支撑短线 GUI 的市场概览、板块热度排行、板块内涨停股票浏览。

### 2. GUI 增加“市场/板块热度”模式

启动：

```bat
trade-view-shortline
```

在顶部点击：

```text
市场/板块热度
```

中间表格会切换到板块热度列表，字段包括：

```text
板块/题材
涨停数
变化
热度
热度变化
趋势
龙头
近N日出现
来源
```

点击某个板块后，右侧“市场板块”页会显示：

```text
近期热度历史
板块龙头
板块内相关涨停/研究池股票
```

### 3. 支撑 0→1 板块延拓

这版不直接生成 0→1 股票策略信号，但为后续策略提供人工研究入口：

```text
先看强势板块
  ↓
看板块内涨停扩散与龙头
  ↓
再回到研究池/策略候选看个股 K线与四维闭环
```

## 建议使用流程

```bat
trade-view-server --config config/settings.yaml run
trade-view-shortline
```

在 GUI 中：

```text
1. 输入交易日
2. 点击 市场/板块热度
3. 查看最强题材及涨停数量变化
4. 点击板块查看板块内涨停股
5. 回到研究池或策略候选，逐只查看 K线结构和四维闭环
```

## 检查

```bat
python scripts/check_gui_remote_only.py
python -m compileall src scripts
```
