# V3.7 Limit-Up Daban Tushare Interfaces

This version adds a Tushare 打板专题数据 layer to `shortline/limit_up`.

## New Tushare APIs

Core APIs, used by default:

- `limit_list_d`: daily limit-up / limit-down / broken-board facts
- `limit_list_ths`: THS limit-up lists, including `lu_desc`, `tag`, `status`
- `limit_step`: consecutive limit-up ladder
- `limit_cpt_list`: strongest limit-up concept / sector statistics

Optional APIs:

- `top_list`: 龙虎榜 daily summary
- `top_inst`: 龙虎榜 institution / branch detail

`core` means:

```text
limit_list_d,limit_list_ths,limit_step,limit_cpt_list
```

`all` means:

```text
limit_list_d,limit_list_ths,limit_step,limit_cpt_list,top_list,top_inst
```

## Storage

Raw parquet:

```text
stock_data/shortline/limit_up/raw/daban/<api_name>/<trade_date>.parquet
```

DuckDB:

```text
stock_data/shortline/limit_up/limit_up.duckdb
```

New tables:

```text
daban_limit_list_d
daban_limit_list_ths
daban_limit_step
daban_limit_cpt_list
daban_top_list
daban_top_inst
daban_sync_manifest
```

Job status still uses:

```text
stock_data/runtime/jobs.sqlite
```

## Commands

Initialize / migrate schema:

```bat
trade-view limit-up-init
```

Sync one trade date, core APIs:

```bat
trade-view limit-up-sync-daban --trade-date 20260426
```

Sync one trade date, all APIs including 龙虎榜:

```bat
trade-view limit-up-sync-daban --trade-date 20260426 --apis all
```

Sync selected APIs:

```bat
trade-view limit-up-sync-daban --trade-date 20260426 --apis limit_list_ths,limit_step,limit_cpt_list
```

Sync a date range:

```bat
trade-view limit-up-sync-daban-range --start-date 20260401 --end-date 20260426
```

Query one day:

```bat
trade-view limit-up-daban-day --trade-date 20260426
trade-view limit-up-daban-day --trade-date 20260426 --json
```

## THS limit types

Default THS sync pulls:

```text
涨停池,连板池,炸板池,跌停池
```

Override:

```bat
trade-view limit-up-sync-daban --trade-date 20260426 --apis limit_list_ths --ths-limit-types 涨停池,连板池
```

## Permissions

Tushare permissions vary by account:

- `top_list`: usually lower threshold
- `limit_list_d`: higher threshold
- `limit_list_ths`, `limit_step`, `limit_cpt_list`: generally high threshold
- `top_inst`: higher threshold

The sync job continues by default when one API fails and records failures in `failed_items`.

## Role in TradeView

The new Daban layer is the short-line entry point:

```text
Daban / limit-up facts
  -> shortline candidate pool
  -> company_graph for theme/product/company explanation
  -> fundamentals for quality/risk filter
  -> observe for manual tracking and review
```
