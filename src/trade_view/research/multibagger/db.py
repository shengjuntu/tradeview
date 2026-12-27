
from __future__ import annotations

from pathlib import Path
import json
import duckdb
import pandas as pd
from trade_view.common.db import serialized_repository

SCHEMA_SQL = r"""
CREATE TABLE IF NOT EXISTS run (
  run_id TEXT PRIMARY KEY,
  created_at TIMESTAMP,
  status TEXT,
  params_json TEXT,
  error TEXT
);

CREATE TABLE IF NOT EXISTS scan_result (
  run_id TEXT,
  code TEXT,
  name TEXT,
  start_date DATE,
  end_date DATE,
  min_close DOUBLE,
  min_date DATE,
  max_close DOUBLE,
  max_date DATE,
  gain DOUBLE,
  bars INTEGER,
  hold_bars INTEGER,
  avg_amount DOUBLE,
  start_price DOUBLE,
  end_price DOUBLE,
  latest_close DOUBLE,
  latest_from_peak_pct DOUBLE,
  gain_to_latest DOUBLE,
  notes TEXT,
  PRIMARY KEY(run_id, code)
);

CREATE TABLE IF NOT EXISTS run_event (
  run_id TEXT,
  ts TIMESTAMP,
  stage TEXT,
  level TEXT,
  event TEXT,
  payload_json TEXT,
  message TEXT
);
"""

@serialized_repository
class MultibaggerRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))
        self.conn.execute(SCHEMA_SQL)

    def create_run(self, run_id: str, created_at, params_json: str):
        self.conn.execute("INSERT INTO run(run_id, created_at, status, params_json, error) VALUES (?, ?, 'running', ?, NULL)", [run_id, created_at, params_json])

    def finish_run(self, run_id: str, status: str, error: str | None = None):
        self.conn.execute('UPDATE run SET status=?, error=? WHERE run_id=?', [status, error, run_id])

    def insert_run_event(self, run_id: str, ts, stage: str, level: str, event: str, payload: dict | None = None, message: str = ''):
        self.conn.execute('INSERT INTO run_event(run_id, ts, stage, level, event, payload_json, message) VALUES (?, ?, ?, ?, ?, ?, ?)', [run_id, ts, stage, level, event, json.dumps(payload or {}, ensure_ascii=False), message])

    def replace_scan_result(self, run_id: str, df: pd.DataFrame):
        self.conn.execute('DELETE FROM scan_result WHERE run_id = ?', [run_id])
        if df is None or df.empty:
            return
        self.conn.register('_scan_df', df)
        try:
            self.conn.execute('INSERT INTO scan_result SELECT * FROM _scan_df')
        finally:
            self.conn.unregister('_scan_df')

    def list_runs(self) -> pd.DataFrame:
        return self.conn.execute('SELECT * FROM run ORDER BY created_at DESC').df()

    def get_results(self, run_id: str, limit: int = 100) -> pd.DataFrame:
        return self.conn.execute('SELECT * FROM scan_result WHERE run_id = ? ORDER BY gain DESC, bars DESC LIMIT ?', [run_id, limit]).df()

    def get_run_events(self, run_id: str, limit: int = 200) -> pd.DataFrame:
        return self.conn.execute('SELECT * FROM run_event WHERE run_id = ? ORDER BY ts ASC LIMIT ?', [run_id, limit]).df()

    def query_df(self, sql: str, params=None) -> pd.DataFrame:
        return self.conn.execute(sql, params or []).df()

    def export_catalog(self, schema_dir: Path) -> None:
        schema_dir.mkdir(parents=True, exist_ok=True)
        tables = self.query_df("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' ORDER BY table_name")
        catalog = {'tables': []}
        for table_name in tables['table_name'].tolist():
            cols = self.query_df("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position", [table_name])
            catalog['tables'].append({'table_name': table_name, 'columns': cols.to_dict(orient='records')})
        (schema_dir / 'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')
        for table in catalog['tables']:
            lines = [f"# {table['table_name']}", '', '| column | type |', '|---|---|']
            for col in table['columns']:
                lines.append(f"| {col['column_name']} | {col['data_type']} |")
            (schema_dir / f"{table['table_name']}.md").write_text('\n'.join(lines), encoding='utf-8')
