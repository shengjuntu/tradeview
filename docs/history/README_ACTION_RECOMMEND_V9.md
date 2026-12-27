# Action Recommendation V9

This version adds an action recommendation layer on top of scanned events and formal narratives.

## New CLI

```bash
trade-view observe-analyze-action --symbol 000001
trade-view observe-analyze-action --all-watch --provider heuristic
trade-view observe-analyze-action --all-watch --provider openai_compatible --recent-days 240
trade-view observe-query-action --symbol 000001
trade-view observe-query-action --all-watch --json
```

## Dependency chain

```text
sync-daily
-> observe-scan-events
-> observe-scan-narrative
-> observe-analyze-narrative
-> observe-analyze-action
-> observe-gui
```

`observe-analyze-action` requires formal narrative runs to be ready for the requested window.

## Storage

- `fact_action_recommendation`
- `job_action_run`

## GUI

The query-only GUI now shows an **操作建议** section in stock detail and `action_status/action_label/action_summary` in the watch pool table.
