# 海外指标与事件窗口

5.2.1 修复了补采缺口时已有日线及复权版本被覆盖的问题。上游返回无效格式时保留本地数据并记录失败。事件窗口遇到缺字段、缺日历或缺复权数据时保留缺口状态。同一标的作为基准时复用同一份行情快照。

Trade View 的海外指标是可选的本地研究数据源。安装 `pip install -e ".[overseas]"`，在服务环境中设置 `TRADE_VIEW_YFINANCE_ENABLED=1` 和现有的 `TRADE_VIEW_API_KEY` 后重启。控制台的「连接设置」填写相同密钥。

在「数据浏览 → 海外指标」选日期，点击「查本地数据」查看已有交易日和缺口。点击「采集缺口」调用 Yahoo Finance 补齐已有交易日历中的缺口。勾选「重采整个窗口」可对分批获得的 ETF 行情统一复权版本。查询和事件窗口只读取本地数据。来源、抓取版本、已存日期、待发布日期和失败尝试可以通过 API 查阅。

| 指标 ID | Yahoo 代码 | 事件窗口单位 |
| --- | --- | --- |
| `SPY` | `SPY` | 复权收盘的累计百分比 |
| `XLE` | `XLE` | 复权收盘的累计百分比 |
| `VIX` | `^VIX` | 指数点 |
| `WTI` | `CL=F` | 近月滚动报价变动百分比，换月规则待核 |
| `US10Y` | `^TNX` | 收益率基点 |

## 接口

- `GET /api/v1/overseas/series` 读取指标目录。
- `GET /api/v1/overseas/series/{series_id}?start=2025-01-29&end=2025-02-10` 读取本地日线、来源和覆盖，两端日期包含在内。
- `POST /api/v1/overseas/series/{series_id}/refresh` 提交 `{"start":"2025-01-29","end":"2025-02-10","force":false}` 采集缺口。日期窗口最多 366 天，使用服务端 API key。
- `GET /api/v1/interop/event-window?series_id=XLE&benchmark_id=SPY&anchor_at=2025-02-01&precision=date` 计算事件窗口。A 股可以直接填 `600519.SH` 等现有证券代码。

## 窗口口径

`precision=timestamp` 须带时区。用目标市场的日历确定首个可反映事件的收盘，前一交易日收盘作为基点。`precision=date` 按市场日期粗对齐。WTI 与 US10Y 的 Yahoo 日线收值截止时点尚未核实，可以按日期查看。US10Y 使用美国债券市场参考日历。

第 1、3、5 个交易日固定按日历计数。缺价格或基点时结果留空，前面缺一天也不会把后面的日期提前。只有可比的百分比序列才计算相对基准百分点。A 股优先使用已存复权因子，返回口径随结果提供。

yfinance 是独立的第三方程序，与 Yahoo Finance 的数据使用条款分别适用。此可选来源的用途和展示范围取决于实际数据许可。[yfinance 说明](https://github.com/ranaroussi/yfinance)
