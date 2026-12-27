from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Optional

import duckdb
import pandas as pd
from trade_view.common.db import database_lock


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stock_master (
    symbol VARCHAR PRIMARY KEY,
    name VARCHAR,
    market VARCHAR,
    industry VARCHAR,
    list_status VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS topic (
    id VARCHAR PRIMARY KEY,
    name VARCHAR UNIQUE,
    description VARCHAR,
    status VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS import_batch (
    id VARCHAR PRIMARY KEY,
    batch_name VARCHAR,
    source_type VARCHAR,
    source_note VARCHAR,
    imported_at TIMESTAMP,
    description VARCHAR,
    topic_id VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS import_batch_item (
    id VARCHAR PRIMARY KEY,
    import_batch_id VARCHAR,
    symbol VARCHAR,
    name VARCHAR,
    raw_source_data VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS analysis_session (
    id VARCHAR PRIMARY KEY,
    import_batch_id VARCHAR,
    title VARCHAR,
    summary VARCHAR,
    market_context VARCHAR,
    conclusion VARCHAR,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS analysis_decision (
    id VARCHAR PRIMARY KEY,
    analysis_session_id VARCHAR,
    import_batch_item_id VARCHAR,
    symbol VARCHAR,
    decision_status VARCHAR,
    watch_level VARCHAR,
    topic_id VARCHAR,
    reason VARCHAR,
    confidence DOUBLE,
    priority_score DOUBLE,
    tags_json VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS watch_item (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR,
    from_analysis_decision_id VARCHAR,
    watch_name VARCHAR,
    added_at TIMESTAMP,
    added_reason VARCHAR,
    status VARCHAR,
    watch_level VARCHAR,
    topic_id VARCHAR,
    base_trade_date TIMESTAMP,
    base_price DOUBLE,
    latest_trade_date TIMESTAMP,
    latest_price DOUBLE,
    pct_change_since_add DOUBLE,
    max_gain_since_add DOUBLE,
    max_drawdown_since_add DOUBLE,
    days_watched BIGINT,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS trade_record (
    id VARCHAR PRIMARY KEY,
    watch_item_id VARCHAR,
    symbol VARCHAR,
    trade_type VARCHAR,
    trade_date TIMESTAMP,
    price DOUBLE,
    quantity DOUBLE,
    amount DOUBLE,
    fee DOUBLE,
    note VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS note (
    id VARCHAR PRIMARY KEY,
    watch_item_id VARCHAR,
    symbol VARCHAR,
    note_type VARCHAR,
    title VARCHAR,
    content VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS attachment (
    id VARCHAR PRIMARY KEY,
    watch_item_id VARCHAR,
    symbol VARCHAR,
    file_name VARCHAR,
    file_path VARCHAR,
    mime_type VARCHAR,
    description VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);


CREATE TABLE IF NOT EXISTS fact_kline_event (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR,
    event_type VARCHAR,
    event_level VARCHAR,
    event_date TIMESTAMP,
    window_start TIMESTAMP,
    window_end TIMESTAMP,
    direction VARCHAR,
    polarity VARCHAR,
    phase VARCHAR,
    strength DOUBLE,
    confidence DOUBLE,
    market_regime VARCHAR,
    sector_regime VARCHAR,
    detector_name VARCHAR,
    rule_version VARCHAR,
    rule_params_json VARCHAR,
    features_json VARCHAR,
    summary VARCHAR,
    source_bar_date TIMESTAMP,
    is_active BOOLEAN,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fact_kline_event_link (
    id VARCHAR PRIMARY KEY,
    parent_event_id VARCHAR,
    child_event_id VARCHAR,
    link_type VARCHAR,
    weight DOUBLE,
    created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS job_kline_event_run (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR,
    start_date TIMESTAMP,
    end_date TIMESTAMP,
    detector_set VARCHAR,
    rule_version VARCHAR,
    bars_count BIGINT,
    events_count BIGINT,
    status VARCHAR,
    message VARCHAR,
    created_at TIMESTAMP,
    finished_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fact_narrative_candidate (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR NOT NULL,
    candidate_type VARCHAR NOT NULL,
    event_date TIMESTAMP NOT NULL,
    window_start TIMESTAMP,
    window_end TIMESTAMP,
    phase VARCHAR,
    direction VARCHAR,
    polarity VARCHAR,
    strength DOUBLE,
    confidence DOUBLE,
    summary VARCHAR,
    features_json VARCHAR,
    evidence_events_json VARCHAR,
    rule_version VARCHAR,
    created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fact_narrative_event (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR NOT NULL,
    event_date TIMESTAMP NOT NULL,
    narrative_event_type VARCHAR NOT NULL,
    phase VARCHAR,
    strength DOUBLE,
    confidence DOUBLE,
    title VARCHAR,
    summary VARCHAR,
    evidence_json VARCHAR,
    risks_json VARCHAR,
    next_focus_json VARCHAR,
    llm_commentary VARCHAR,
    source_candidate_id VARCHAR,
    source_rule_version VARCHAR,
    source_llm_model VARCHAR,
    created_at TIMESTAMP
);


CREATE TABLE IF NOT EXISTS job_narrative_candidate_run (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR,
    start_date TIMESTAMP,
    end_date TIMESTAMP,
    rule_version VARCHAR,
    candidate_count BIGINT,
    status VARCHAR,
    message VARCHAR,
    created_at TIMESTAMP,
    finished_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS job_narrative_event_run (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR,
    start_date TIMESTAMP,
    end_date TIMESTAMP,
    provider VARCHAR,
    rule_version VARCHAR,
    event_count BIGINT,
    status VARCHAR,
    message VARCHAR,
    created_at TIMESTAMP,
    finished_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fact_action_recommendation (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR NOT NULL,
    event_date TIMESTAMP NOT NULL,
    action VARCHAR NOT NULL,
    confidence DOUBLE,
    strength DOUBLE,
    title VARCHAR,
    summary VARCHAR,
    reasons_json VARCHAR,
    risks_json VARCHAR,
    trigger_points_json VARCHAR,
    position_mode VARCHAR,
    source_narrative_event_id VARCHAR,
    source_provider VARCHAR,
    source_model VARCHAR,
    created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS job_action_run (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR,
    start_date TIMESTAMP,
    end_date TIMESTAMP,
    provider VARCHAR,
    rule_version VARCHAR,
    action_count BIGINT,
    status VARCHAR,
    message VARCHAR,
    created_at TIMESTAMP,
    finished_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS watch_plan (
    id VARCHAR PRIMARY KEY,
    symbol VARCHAR NOT NULL,
    plan_name VARCHAR NOT NULL,
    plan_type VARCHAR,
    status VARCHAR,
    priority VARCHAR,
    topic_id VARCHAR,
    thesis VARCHAR,
    market_note VARCHAR,
    plan_note VARCHAR,
    position_mode VARCHAR,
    cost_basis DOUBLE,
    position_size DOUBLE,
    valid_from TIMESTAMP,
    valid_to TIMESTAMP,
    scan_frequency VARCHAR,
    time_horizon VARCHAR,
    rules_json VARCHAR,
    source_file VARCHAR,
    last_state VARCHAR,
    last_eval_at TIMESTAMP,
    last_triggered_at TIMESTAMP,
    current_score DOUBLE,
    current_level VARCHAR,
    rule_version VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS watch_plan_alert (
    id VARCHAR PRIMARY KEY,
    plan_id VARCHAR,
    symbol VARCHAR,
    alert_time TIMESTAMP,
    alert_date TIMESTAMP,
    alert_type VARCHAR,
    level VARCHAR,
    score DOUBLE,
    title VARCHAR,
    summary VARCHAR,
    reasons_json VARCHAR,
    risks_json VARCHAR,
    next_focus_json VARCHAR,
    payload_json VARCHAR,
    created_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS job_watch_plan_run (
    id VARCHAR PRIMARY KEY,
    plan_id VARCHAR,
    symbol VARCHAR,
    run_date TIMESTAMP,
    status VARCHAR,
    message VARCHAR,
    score DOUBLE,
    level VARCHAR,
    alert_count BIGINT,
    created_at TIMESTAMP,
    finished_at TIMESTAMP
);



CREATE TABLE IF NOT EXISTS system_job (
    job_id VARCHAR PRIMARY KEY,
    job_type VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    created_at TIMESTAMP NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    progress_current BIGINT DEFAULT 0,
    progress_total BIGINT DEFAULT 0,
    current_item VARCHAR,
    success_count BIGINT DEFAULT 0,
    failed_count BIGINT DEFAULT 0,
    skipped_count BIGINT DEFAULT 0,
    message VARCHAR,
    payload_json VARCHAR,
    result_json VARCHAR,
    error_json VARCHAR
);

CREATE TABLE IF NOT EXISTS system_job_item (
    job_id VARCHAR NOT NULL,
    seq_no BIGINT NOT NULL,
    item_key VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    rows BIGINT DEFAULT 0,
    message VARCHAR,
    detail_json VARCHAR
);

CREATE TABLE IF NOT EXISTS timeline_event (
    id VARCHAR PRIMARY KEY,
    watch_item_id VARCHAR,
    import_batch_id VARCHAR,
    symbol VARCHAR,
    event_time TIMESTAMP,
    event_type VARCHAR,
    title VARCHAR,
    summary VARCHAR,
    related_type VARCHAR,
    related_id VARCHAR,
    extra_json VARCHAR,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
"""


class ObserveDatabase:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._operation_lock = database_lock(self.db_path)

    @contextmanager
    def connect(self):
        """Serialize a complete operation and commit it as one transaction."""
        with self._operation_lock:
            conn = duckdb.connect(str(self.db_path))
            try:
                conn.execute('BEGIN TRANSACTION')
                yield conn
                conn.execute('COMMIT')
            except BaseException:
                try:
                    conn.execute('ROLLBACK')
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.execute(SCHEMA_SQL)

    def execute(self, sql: str, params: Optional[Iterable[Any]] = None) -> None:
        with self.connect() as conn:
            if params is None:
                conn.execute(sql)
            else:
                conn.execute(sql, params)

    def execute_many(self, sql: str, params_list: Iterable[Iterable[Any]]) -> None:
        with self.connect() as conn:
            conn.executemany(sql, list(params_list))

    def fetch_df(self, sql: str, params: Optional[Iterable[Any]] = None) -> pd.DataFrame:
        with self.connect() as conn:
            if params is None:
                return conn.execute(sql).fetchdf()
            return conn.execute(sql, params).fetchdf()

    def fetch_one(self, sql: str, params: Optional[Iterable[Any]] = None) -> Optional[dict[str, Any]]:
        df = self.fetch_df(sql, params)
        if df.empty:
            return None
        row = df.iloc[0]
        return {col: row[col] for col in df.columns}
