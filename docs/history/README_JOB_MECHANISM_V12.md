# TradeView Job Mechanism v12

This version introduces a unified background job mechanism for long-running tasks.

## Jobified commands

- sync-daily
- observe-scan-events
- observe-scan-narrative
- observe-analyze-narrative
- observe-analyze-action
- observe-scan-plans

## New CLI helpers

- `trade-view job-show --job-id <JOB_ID>`
- `trade-view job-items --job-id <JOB_ID>`

## Behavior

Long-running commands now submit a job to the local server and poll `/api/jobs/{job_id}`.
Use `--no-wait` to submit and return immediately.

## New tables

The observe database now includes:

- `system_job`
- `system_job_item`

## Notes

- `sync-daily` now reports per-symbol progress through a callback path in `DailySyncService`.
- Pure query commands remain synchronous and are not jobified.
