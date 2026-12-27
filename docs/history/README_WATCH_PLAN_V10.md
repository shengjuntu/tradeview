# Watch Plan Alert V10

This version adds a structured plan/alert workflow:

- `watch_plan` table
- `watch_plan_alert` table
- `job_watch_plan_run` table
- YAML plan loader
- Daily plan scan CLI
- Alert query CLI
- Query-only GUI tab for plans and alerts

## Example flow

```bash
trade-view observe-init --sync-stock-master
trade-view observe-plan-create --file examples/watch_plans/000001_build_position.yaml
trade-view observe-plan-create --file examples/watch_plans/000001_manage_position.yaml
trade-view observe-scan-events --symbol 000001 --recent-days 240
trade-view observe-scan-narrative --symbol 000001 --recent-days 240
trade-view observe-analyze-narrative --symbol 000001 --provider heuristic --recent-days 240
trade-view observe-scan-plans --symbol 000001
trade-view observe-query-alerts --symbol 000001 --latest
trade-view observe-gui
```

## New commands

- `observe-plan-create --file <yaml>`
- `observe-plan-list`
- `observe-plan-show --plan-id ...` / `--symbol ...`
- `observe-scan-plans --symbol ...` / `--all-active`
- `observe-query-alerts --symbol ...` / `--all-active`

## Notes

GUI remains query-only. Plan scanning is CLI-driven.
