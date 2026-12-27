# Narrative strict dependency + time window update (V7)

This version adds:
- `observe-scan-narrative` support for `--start/--end/--recent-days/--warmup-days`
- `observe-analyze-narrative` support for `--start/--end/--recent-days/--warmup-days`
- strict dependency checks:
  - `observe-scan-narrative` requires event scan coverage for the requested window
  - `observe-analyze-narrative` requires narrative candidate coverage for the requested window
- no automatic fallback scanning of the previous pipeline stage
- new run tables:
  - `job_narrative_candidate_run`
  - `job_narrative_event_run`

Recommended order:
1. `observe-scan-events`
2. `observe-scan-narrative`
3. `observe-analyze-narrative`
4. `observe-gui`
