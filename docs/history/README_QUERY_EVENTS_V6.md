# observe-query-events

New CLI for querying scanned K-line events from the observe DuckDB.

Examples:

```bash
trade-view observe-query-events --symbol 000001
trade-view observe-query-events --symbol 000001 --level structural
trade-view observe-query-events --symbol 000001 --type confirmed_breakout
trade-view observe-query-events --symbol 000001 --start 20250101 --end 20260418
trade-view observe-query-events --all-watch --type confirmed_breakout --latest-per-symbol
trade-view observe-query-events --all-watch --level structural --limit 200 --export outputs/events.csv
trade-view observe-query-events --symbol 000001 --json --export outputs/events_000001.json
```

Main filters:
- `--symbol`
- `--all-watch`
- `--include-archived`
- `--level atomic|structural` (repeatable)
- `--type <event_type>` (repeatable)
- `--start` / `--end`
- `--latest-per-symbol`
- `--limit`
- `--json`
- `--export`

The command reads from `fact_kline_event` and joins `stock_master` for stock name.
