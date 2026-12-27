# Trade View V4.3 - Desktop GUI Split

V4.3 把短线 GUI 从 `trade_view.shortline.limit_up.gui` 正式拆到独立桌面客户端包：

```text
src/trade_view_gui/
  shortline/
    api_client.py
    main.py
```

核心目标：

```text
trade-view-server 负责数据、任务、DuckDB、策略和 API
trade-view-cli    负责命令行 HTTP 客户端
trade-view-shortline 负责 PyQt6 桌面 GUI
```

GUI 只通过 HTTP 访问 `trade-view-server`，不直接 import server、engine、DuckDB、Tushare 等内部模块。

---

## 1. 安装方式

只用 server/CLI：

```bat
pip install -e .
```

需要 GUI：

```bat
pip install -e ".[gui]"
```

`PyQt6` 和 `pyqtgraph` 已经移到 optional dependency：

```toml
[project.optional-dependencies]
gui = [
  "PyQt6>=6.7.0",
  "pyqtgraph>=0.13.7"
]
```

---

## 2. 启动方式

先启动 server：

```bat
trade-view-server --config config/settings.yaml run
```

另开窗口启动 GUI：

```bat
trade-view-shortline
```

或指定 server：

```bat
trade-view-shortline --base-url http://127.0.0.1:8718
```

也可以用：

```bat
trade_view_shortline.bat
trade_view_shortline.bat http://127.0.0.1:8718
```

---

## 3. 新的代码边界

推荐边界：

```text
src/trade_view/
  server/                 # FastAPI server
  app/                    # CLI
  clients/                # 通用 HTTP client / observe remote adapter
  shortline/limit_up/     # 数据、策略、研究池、回测
  fundamentals/
  company_graph/

src/trade_view_gui/
  shortline/              # 桌面前端，只访问 HTTP API
```

`trade-view-shortline` 入口已经改为：

```toml
trade-view-shortline = "trade_view_gui.shortline.main:main"
```

旧路径仍保留兼容 wrapper：

```text
src/trade_view/shortline/limit_up/gui/shortline_dashboard.py
```

它只转发到 `trade_view_gui.shortline.main`。

---

## 4. 远程-only 检查

新增脚本：

```bat
python scripts/check_gui_remote_only.py
```

它会检查 `src/trade_view_gui` 是否误 import 了以下内部模块或数据源：

```text
trade_view.server
trade_view.shortline.limit_up.db
trade_view.shortline.limit_up.services
trade_view.fundamentals
trade_view.company_graph
duckdb
tushare
akshare
baostock
```

预期输出：

```text
OK: trade_view_gui imports only GUI/client-safe modules.
```

---

## 5. V4.3 做了什么

1. 新增 `src/trade_view_gui/` 独立 GUI 包。
2. 短线 GUI 主程序移动到 `src/trade_view_gui/shortline/main.py`。
3. 新增 GUI 专用 HTTP client：`src/trade_view_gui/shortline/api_client.py`。
4. `trade-view-shortline` 入口改到新的 GUI 包。
5. 旧 GUI 路径保留 wrapper，避免旧引用直接失效。
6. `PyQt6` / `pyqtgraph` 从核心依赖移入 `[gui]` optional dependency。
7. 新增 `scripts/check_gui_remote_only.py`，防止 GUI 重新耦合到 server/db。

---

## 6. V4.3 没做什么

这版只做结构拆分，不改变业务功能：

```text
不新增策略
不改研究池 schema
不改回测逻辑
不改 company_graph / fundamentals
不做复杂 K 线图
```

GUI 功能仍然是 V3.9 的短线生命周期看板：

```text
刷新研究池
同步当日→构建 canonical→更新研究池
生命周期分类浏览
个股详情
加入观察池
放弃
长期熊市
提醒 / 买入候选 / 持有
```

---

## 7. 后续建议

V4.3 之后，GUI 可以独立演进：

```text
V4.4：GUI 增加策略候选 Tab
V4.5：GUI 增加 pullback_channel_v1 信号视图
V4.6：GUI 增加板块热度图 / 涨停梯队图
```

等 5 月实战一段时间，API 稳定后，再考虑是否拆成独立仓库。
