# Trade View V4.5 - Shortline GUI Four-Dimension Detail Panel

V4.5 extends the shortline desktop GUI from a lifecycle/strategy browser into a practical stock review screen.

## What changed

### 1. New four-dimension stock detail API

Added:

```text
GET /api/shortline/limit-up/stock/{symbol}/four-dim
```

Query parameters:

```text
end_date=YYYYMMDD
strategy_name=pullback_channel_v1
```

The API assembles one read-only detail payload from existing modules:

```text
shortline lifecycle / limit-up facts
K-line indicators
strategy signals
fundamentals snapshot
company_graph themes / industries / products / announcements
sector heat
龙虎榜 / 席位数据 when available
```

It returns:

```text
overall
checklist
technical
capital
fundamental
catalyst
research
strategy_signals
```

### 2. GUI adds four-dimension tabs

`trade-view-shortline` now adds these right-side tabs:

```text
四维闭环
基本面
资金面
消息题材
```

Together with the existing tabs:

```text
摘要
K线结构
策略
事件
涨停事实
提醒
```

### 3. Four-dimension checklist

The `四维闭环` tab shows a simple decision checklist:

```text
基本面：通过 / 警惕 / 缺失
K线趋势：通过 / 观察 / 警惕
资金面：通过 / 观察 / 缺失
消息题材：通过 / 缺失
```

It also summarizes the overall state:

```text
强匹配
可观察
信息不足
谨慎
```

### 4. Basic/funds/message detail panels

The new panels expose the evidence behind the checklist:

- 基本面：growth/quality/cashflow/risk scores, ROE, gross margin, debt ratio, audit opinion, dividend, disclosure date.
- 资金面：first/last seal time, open-board count, seal amount, turnover, amount, dragon-tiger net buy, seats.
- 消息题材：sector heat, concepts/events, industries, products/business segments, recent announcements.

### 5. Bug fix included

Fixed a V4.4 route helper bug:

```python
_payload(req)
```

was accidentally recursive in `limit_up.py`. It now uses:

```python
req.model_dump()
```

This matters for `/submit` jobs.

## How to run

Install GUI dependencies:

```bat
pip install -e ".[gui]"
```

Start server:

```bat
trade-view-server --config config/settings.yaml run
```

Start GUI:

```bat
trade-view-shortline
```

Click a stock in the research pool or strategy candidate list, then inspect the right-side tabs.

## Notes

This version does not add new databases or strategy rules. It only adds a read-only stock review API and GUI detail panels.

If fundamentals/company_graph data is missing for a stock, the GUI will show `缺失` rather than failing.
