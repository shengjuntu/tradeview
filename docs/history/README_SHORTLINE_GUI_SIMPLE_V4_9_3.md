# V4.9.3：短线 GUI 简洁化与涨停票资料同步对话框

本版针对 `trade-view-shortline` 做 GUI 收口：字体加大、减少主界面按钮、把复杂功能移动到菜单和对话框里。

## 主要变化

### 1. 字体与表格放大

- 默认字体提升到 11pt。
- 表格行高、表头、Tab、输入框、按钮整体加大。
- 右侧详情区使用一个下拉框切换内容，不再堆很多详情 Tab。

### 2. 主界面更简单

主界面只保留三个核心页面：

1. 当日涨停梯队
2. 研究池股票研究
3. 条件查询

复杂功能转移到菜单：

- `数据同步 -> 同步当天打板→构建→入池→评估`
- `数据同步 -> 同步指定日期涨停票资料...`
- `人工标记 -> 重点关注 / 一般关注 / 重新复查 / 低关注 / 排除 / 硬屏蔽 / 加入观察池`

### 3. 新增“同步指定日期涨停票资料”对话框

路径：

```text
数据同步 -> 同步指定日期涨停票资料...
```

流程：

```text
读取指定日期涨停梯队
  ↓
提取当天涨停股票列表
  ↓
可选同步：
  - 基本面全表
  - 基本面 snapshot
  - 主营/产品/业务
  - 行业归属
  - 同花顺题材
  - 东财题材
  - 巨潮公告索引
  - 公告 PDF
```

建议首次测试时把“最多同步股票数”设为 `3` 或 `5`。

## 使用方式

```bat
pip install -e ".[gui]"
trade-view-server --config config/settings.yaml run
trade-view-shortline
```

## 检查

```bat
python -m compileall -q src scripts
python scripts/check_gui_remote_only.py
```

预期：

```text
OK: trade_view_gui imports only GUI/client-safe modules.
```
