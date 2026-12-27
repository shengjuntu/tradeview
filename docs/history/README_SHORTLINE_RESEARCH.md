# trade_view shortline + research notes

## limit_up 新增能力

- 直接读取 `data_dir/daily/*.parquet`，不再复制原始日线入 DuckDB。
- DuckDB 只保存派生业务表：
  - `fact_limit_event_daily`
  - `fact_label_next_day`
  - `screening_decision`
  - `note_research`
  - `screening_eval_stock`
  - `screening_eval_daily`
- 新 CLI：
  - `trade-view limit-up-decide`
  - `trade-view limit-up-note`
  - `trade-view limit-up-eval-day`
  - `trade-view limit-up-review-summary`
  - `trade-view limit-up-list-missed`

## multibagger 新增能力

- 继续直接读取 `data_dir/daily/*.parquet`
- 扫描新增过滤条件：
  - `--max-start-price`
  - `--min-latest-close`
- 结果新增字段：
  - `start_price`
  - `end_price`
  - `latest_close`
  - `latest_from_peak_pct`
