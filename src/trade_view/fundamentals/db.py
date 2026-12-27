from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

import duckdb
import pandas as pd
from trade_view.common.db import serialized_repository

DDL = {
    'fundamental_snapshot': """
        CREATE TABLE IF NOT EXISTS fundamental_snapshot (
            symbol TEXT,
            trade_date DATE,
            end_date DATE,
            ann_date DATE,
            revenue DOUBLE,
            revenue_yoy DOUBLE,
            netprofit DOUBLE,
            netprofit_yoy DOUBLE,
            deducted_netprofit DOUBLE,
            deducted_netprofit_yoy DOUBLE,
            ocf DOUBLE,
            ocf_to_profit_ratio DOUBLE,
            gross_margin DOUBLE,
            roe DOUBLE,
            roe_dt DOUBLE,
            debt_to_assets DOUBLE,
            current_ratio DOUBLE,
            quick_ratio DOUBLE,
            total_assets DOUBLE,
            total_liab DOUBLE,
            inventory DOUBLE,
            inventory_yoy DOUBLE,
            accounts_receiv DOUBLE,
            accounts_receiv_yoy DOUBLE,
            single_quarter_revenue DOUBLE,
            single_quarter_revenue_yoy DOUBLE,
            single_quarter_netprofit DOUBLE,
            single_quarter_netprofit_yoy DOUBLE,
            cashflow_quality_score DOUBLE,
            forecast_end_date DATE,
            forecast_ann_date DATE,
            forecast_type TEXT,
            forecast_netprofit_min DOUBLE,
            forecast_netprofit_max DOUBLE,
            forecast_change_min DOUBLE,
            forecast_change_max DOUBLE,
            forecast_unit TEXT,
            express_end_date DATE,
            express_ann_date DATE,
            express_revenue DOUBLE,
            express_netprofit DOUBLE,
            latest_div_proc TEXT,
            latest_cash_div_tax DOUBLE,
            latest_cash_div_tax_after DOUBLE,
            latest_record_date DATE,
            latest_ex_date DATE,
            latest_pay_date DATE,
            dividend_years INTEGER,
            audit_result TEXT,
            audit_agency TEXT,
            audit_fees DOUBLE,
            audit_sign TEXT,
            audit_risk_flag TEXT,
            audit_risk_score DOUBLE,
            next_report_end_date DATE,
            next_report_pre_date DATE,
            next_report_actual_date DATE,
            days_to_disclosure INTEGER,
            disclosure_changed_flag BOOLEAN,
            quality_score DOUBLE,
            growth_score DOUBLE,
            value_score DOUBLE,
            financial_risk_score DOUBLE,
            summary_short TEXT,
            summary_long TEXT,
            tags_json TEXT,
            warning_flags_json TEXT,
            strengths_json TEXT,
            risks_json TEXT,
            watch_points_json TEXT,
            snapshot_version TEXT,
            PRIMARY KEY(symbol, trade_date)
        )
    """,
    'fundamentals_sync_manifest': """
        CREATE TABLE IF NOT EXISTS fundamentals_sync_manifest (
            table_name TEXT,
            symbol TEXT,
            rows INTEGER,
            source_path TEXT,
            synced_at TIMESTAMP,
            PRIMARY KEY(table_name, symbol)
        )
    """,
}


@serialized_repository
class FundamentalsRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))
        self.ensure_schema()

    def ensure_schema(self) -> None:
        for sql in DDL.values():
            self.conn.execute(sql)
        extra_cols = [
            ('inventory_yoy', 'DOUBLE'),
            ('accounts_receiv_yoy', 'DOUBLE'),
            ('single_quarter_revenue', 'DOUBLE'),
            ('single_quarter_revenue_yoy', 'DOUBLE'),
            ('single_quarter_netprofit', 'DOUBLE'),
            ('single_quarter_netprofit_yoy', 'DOUBLE'),
            ('cashflow_quality_score', 'DOUBLE'),
            ('forecast_end_date', 'DATE'),
            ('forecast_ann_date', 'DATE'),
            ('forecast_type', 'TEXT'),
            ('forecast_unit', 'TEXT'),
            ('express_end_date', 'DATE'),
            ('express_ann_date', 'DATE'),
            ('warning_flags_json', 'TEXT'),
            ('strengths_json', 'TEXT'),
            ('risks_json', 'TEXT'),
            ('watch_points_json', 'TEXT'),
            ('latest_div_proc', 'TEXT'),
            ('latest_cash_div_tax', 'DOUBLE'),
            ('latest_cash_div_tax_after', 'DOUBLE'),
            ('latest_record_date', 'DATE'),
            ('latest_ex_date', 'DATE'),
            ('latest_pay_date', 'DATE'),
            ('dividend_years', 'INTEGER'),
            ('audit_result', 'TEXT'),
            ('audit_agency', 'TEXT'),
            ('audit_fees', 'DOUBLE'),
            ('audit_sign', 'TEXT'),
            ('audit_risk_flag', 'TEXT'),
            ('audit_risk_score', 'DOUBLE'),
            ('next_report_end_date', 'DATE'),
            ('next_report_pre_date', 'DATE'),
            ('next_report_actual_date', 'DATE'),
            ('days_to_disclosure', 'INTEGER'),
            ('disclosure_changed_flag', 'BOOLEAN'),
        ]
        for col, typ in extra_cols:
            self.conn.execute(f"ALTER TABLE fundamental_snapshot ADD COLUMN IF NOT EXISTS {col} {typ}")

    def replace_table(self, table_name: str, df: pd.DataFrame) -> None:
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        self.conn.execute(f'DELETE FROM {table_name}')
        if df is None or df.empty:
            return
        self.conn.register('_funda_df', df)
        try:
            cols = [str(c) for c in df.columns]
            col_sql = ', '.join([f'\"{c}\"' for c in cols])
            self.conn.execute(f'INSERT INTO {table_name} ({col_sql}) SELECT {col_sql} FROM _funda_df')
        finally:
            self.conn.unregister('_funda_df')

    def replace_symbols(self, table_name: str, df: pd.DataFrame, symbols: Iterable[str]) -> None:
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        values = [str(s).zfill(6) for s in symbols if str(s).strip()]
        if not values or df is None or df.empty:
            return
        if 'symbol' in df.columns and not set(df['symbol'].astype(str).str.zfill(6)).issubset(values):
            raise ValueError('replacement rows fall outside requested symbols')
        if table_name == 'fundamental_snapshot':
            pairs = {(str(row['symbol']).zfill(6), pd.Timestamp(row['trade_date']).date().isoformat()) for _, row in df.iterrows()}
            for symbol, trade_date in pairs:
                self.conn.execute('DELETE FROM fundamental_snapshot WHERE symbol=? AND trade_date=?', [symbol, trade_date])
        elif values:
            placeholders = ', '.join(['?'] * len(values))
            self.conn.execute(f'DELETE FROM {table_name} WHERE symbol IN ({placeholders})', values)
        if df is None or df.empty:
            return
        self.conn.register('_funda_df', df)
        try:
            cols = [str(c) for c in df.columns]
            col_sql = ', '.join([f'\"{c}\"' for c in cols])
            self.conn.execute(f'INSERT INTO {table_name} ({col_sql}) SELECT {col_sql} FROM _funda_df')
        finally:
            self.conn.unregister('_funda_df')

    def upsert_manifest(self, manifest_df: pd.DataFrame) -> None:
        if manifest_df is None or manifest_df.empty:
            return
        tables = manifest_df['table_name'].astype(str).tolist()
        symbols = manifest_df['symbol'].astype(str).str.zfill(6).tolist()
        if tables and symbols:
            clauses = ' OR '.join(['(table_name = ? AND symbol = ?)'] * len(symbols))
            params = []
            for table_name, symbol in zip(tables, symbols):
                params.extend([table_name, symbol])
            self.conn.execute(f'DELETE FROM fundamentals_sync_manifest WHERE {clauses}', params)
        self.conn.register('_manifest_df', manifest_df)
        try:
            self.conn.execute('INSERT INTO fundamentals_sync_manifest SELECT * FROM _manifest_df')
        finally:
            self.conn.unregister('_manifest_df')

    def query_df(self, sql: str, params: list | tuple | None = None) -> pd.DataFrame:
        return self.conn.execute(sql, params or []).df()

    def catalog(self) -> dict:
        tables = self.query_df("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' ORDER BY table_name")
        out = {'tables': []}
        for table_name in tables['table_name'].tolist():
            cols = self.query_df(
                "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
                [table_name],
            )
            out['tables'].append({'table_name': table_name, 'columns': cols.to_dict(orient='records')})
        return out

    def export_catalog(self, schema_dir: Path) -> None:
        schema_dir.mkdir(parents=True, exist_ok=True)
        catalog = self.catalog()
        (schema_dir / 'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')
        for table in catalog['tables']:
            lines = [f"# {table['table_name']}", '', '| column | type |', '|---|---|']
            for col in table['columns']:
                lines.append(f"| {col['column_name']} | {col['data_type']} |")
            (schema_dir / f"{table['table_name']}.md").write_text('\n'.join(lines), encoding='utf-8')

