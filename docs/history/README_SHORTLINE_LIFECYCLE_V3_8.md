# Trade View V3.8: shortline lifecycle research pool

V3.8 adds the shortline lifecycle research pool.  It keeps the V3.7 Tushare daban raw tables, but adds a canonical layer and an automatic lifecycle pool for all recent limit-up stocks.

## Why

A limit-up event is not a one-day list.  It is often the beginning of a strong-stock lifecycle:

```
first limit-up -> advance / high board -> break board -> pullback -> second wave -> cooldown
```

V3.8 separates the layers:

```
daban raw tables
  -> canonical fact tables
  -> shortline_research_pool
  -> research events / alerts
  -> optional promotion to observe
```

`observe` remains the manually curated watch pool.  The new research pool is the automatic broad-coverage sample library.

## New canonical tables

Stored in:

```
stock_data/shortline/limit_up/limit_up.duckdb
```

Tables:

```
fact_limit_stock_day
fact_limit_ladder_day
fact_sector_heat_day
fact_dragon_tiger_day
fact_dragon_tiger_seat
```

The most important table is `fact_limit_stock_day`: one stock per day with limit-up / open-board / limit-down status, board count, reason, tags, sector, seal amount, open times, turnover, and source flags.

## New lifecycle tables

```
shortline_research_pool
shortline_research_event
shortline_alert
```

`shortline_research_pool` tracks each recent strong stock by symbol:

```
first_limit_date
last_limit_date
last_seen_date
recent_limit_count_5d / 10d / 20d
max_board_count_20d
latest_board_count
latest_reason / latest_tags / latest_sector
research_stage
research_status
active_score
action_bias
exclude_flag / exclude_reason
promoted_to_observe / observe_item_id
```

Lifecycle stages in this first version include:

```
new_limit_up
first_board_watch
advance_watch
high_board
broken_board
cooldown
promoted
excluded
long_bear
```

Action bias values:

```
watch
alert
buy_candidate
hold
abandon
```

These are research hints, not automatic trading instructions.

## New commands

Build canonical facts for one day:

```bat
trade-view limit-up-build-canonical --trade-date 20260426
```

Build canonical facts over a range:

```bat
trade-view limit-up-build-canonical-range --start-date 20260401 --end-date 20260426
```

Update lifecycle research pool:

```bat
trade-view limit-up-update-research-pool --trade-date 20260426
```

Update lifecycle pool over a range:

```bat
trade-view limit-up-update-research-pool-range --start-date 20260401 --end-date 20260426
```

List research pool:

```bat
trade-view limit-up-research-pool
trade-view limit-up-research-pool --stage advance_watch
trade-view limit-up-research-pool --action-bias buy_candidate
trade-view limit-up-research-pool --active-only
```

Show one stock lifecycle detail:

```bat
trade-view limit-up-research-stock --symbol 300475
```

Manually mark a stock:

```bat
trade-view limit-up-mark-research --symbol 300475 --status excluded --reason "长期弱势，暂不跟踪"
trade-view limit-up-mark-research --symbol 300475 --status long_bear --reason "长期熊市形态"
```

Promote to observe watch pool:

```bat
trade-view limit-up-promote-observe --symbol 300475 --reason "强题材核心，二波观察"
```

This creates or updates an active `observe.watch_item`, then marks the research-pool item as promoted.

## Suggested daily workflow

```bat
trade-view limit-up-sync-daban --trade-date 20260426 --apis core
trade-view limit-up-build-canonical --trade-date 20260426
trade-view limit-up-update-research-pool --trade-date 20260426
trade-view limit-up-research-pool --active-only
```

A helper script is included:

```bat
sync_shortline_lifecycle_day.bat 20260426
```

## Notes

V3.8 intentionally does not add the final GUI yet.  The GUI should read the canonical tables and research pool in V3.9.
