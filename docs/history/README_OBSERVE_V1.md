# trade_view Observe Workbench V1

本版本在原有 `trade_view` 日线同步基础上，新增了一个桌面版股票研究与观察工作台，技术栈如下：

- 数据库：DuckDB
- GUI：PyQt6
- K线：PyQtGraph（桌面原生方案）
- 行情来源：直接读取 `stock_data/daily/*.parquet`

## 已实现的核心能力

- 外部股票文件导入（CSV / Excel / TXT）
- 导入批次管理
- 分析会话与单票分析决策
- 决策分流：不观察 / 普通观察 / 重点观察
- 专题管理
- 观察池管理
- 交易流水记录
- 笔记记录
- 图片/附件导入
- 时间线记录
- 加入观察后表现统计：
  - 基准价
  - 当前价
  - 累计涨跌幅
  - 观察后最高涨幅
  - 最大回撤
  - 观察天数
- 股票详情页 K 线展示，并叠加：
  - 加入观察点
  - 买卖点
  - 笔记标记

## 新增 CLI 命令

### 1. 初始化观察数据库

```bash
trade-view observe-init --sync-stock-master
```

### 2. 从文件导入批次

```bash
trade-view observe-import --file ./candidates.csv --batch-name 2026-04-06候选池 --topic AI算力
```

### 3. 启动桌面工作台

```bash
trade-view observe-gui
```

## 文件格式建议

导入文件建议至少包含一列：

- `symbol`

可选：

- `name`

也兼容常见列名：

- `code`
- `ts_code`

TXT 文件则按每行一个股票代码处理。

## 目录说明

默认数据目录：

- `stock_data/observe/observe.duckdb`：观察系统数据库
- `stock_data/observe/attachments/`：附件目录
- `stock_data/daily/*.parquet`：trade_view 已同步的日线数据

## 依赖

`pyproject.toml` 已新增：

- `duckdb`
- `PyQt6`
- `pyqtgraph`

安装依赖后即可运行。

## 当前边界

这版是桌面单机 V1，重点保证：

- 研究流程闭环
- 观察记录完整
- 复盘链路清楚
- 与 `trade_view` 日线数据直接联动

目前尚未做：

- 多进程后台任务
- Web 图表
- 自动策略信号联动
- 多用户协作
- 更复杂的技术指标体系

这些能力可以在后续版本继续演化。
