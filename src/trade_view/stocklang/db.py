from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

import duckdb
import pandas as pd
from trade_view.common.db import serialized_repository


DDL = {
    "daily_feature_snapshot": """
        CREATE TABLE IF NOT EXISTS daily_feature_snapshot (
            symbol TEXT,
            trade_date DATE,
            name TEXT,
            close DOUBLE,
            ret_1 DOUBLE,
            ret_5 DOUBLE,
            ret_10 DOUBLE,
            ret_20 DOUBLE,
            ret_60 DOUBLE,
            ret_120 DOUBLE,
            ret_250 DOUBLE,
            slope_pct_10 DOUBLE,
            slope_pct_20 DOUBLE,
            slope_pct_60 DOUBLE,
            r2_10 DOUBLE,
            r2_20 DOUBLE,
            r2_60 DOUBLE,
            ma_20 DOUBLE,
            ma_60 DOUBLE,
            ma_120 DOUBLE,
            ma_stack_score DOUBLE,
            volatility_10 DOUBLE,
            volatility_20 DOUBLE,
            volatility_60 DOUBLE,
            atr_pct_14 DOUBLE,
            up_day_ratio_10 DOUBLE,
            up_day_ratio_20 DOUBLE,
            up_day_ratio_60 DOUBLE,
            direction_switch_count_10 DOUBLE,
            direction_switch_count_20 DOUBLE,
            efficiency_ratio_10 DOUBLE,
            efficiency_ratio_20 DOUBLE,
            efficiency_ratio_60 DOUBLE,
            range_pos_20 DOUBLE,
            range_pos_60 DOUBLE,
            range_pos_120 DOUBLE,
            range_pos_250 DOUBLE,
            pct_from_52w_high DOUBLE,
            pct_from_52w_low DOUBLE,
            max_drawdown_10 DOUBLE,
            max_drawdown_20 DOUBLE,
            max_drawdown_60 DOUBLE,
            max_drawdown_120 DOUBLE,
            rebound_from_recent_low_10 DOUBLE,
            rebound_from_recent_low_20 DOUBLE,
            rebound_from_recent_low_60 DOUBLE,
            steady_up_score DOUBLE,
            steady_down_score DOUBLE,
            low_position_score DOUBLE,
            high_position_score DOUBLE,
            bottoming_score DOUBLE,
            breakout_score DOUBLE,
            pullback_score DOUBLE,
            choppy_score DOUBLE,
            trend_quality_score DOUBLE,
            trend_state_short TEXT,
            trend_state_mid TEXT,
            position_state TEXT,
            volatility_state TEXT,
            risk_state TEXT,
            llm_tags_json TEXT,
            llm_summary_short TEXT,
            llm_summary_long TEXT,
            feature_version TEXT,
            PRIMARY KEY(symbol, trade_date)
        )
    """,
    "price_segment": """
        CREATE TABLE IF NOT EXISTS price_segment (
            symbol TEXT,
            segment_id TEXT,
            start_date DATE,
            end_date DATE,
            bars INTEGER,
            start_price DOUBLE,
            end_price DOUBLE,
            high_price DOUBLE,
            low_price DOUBLE,
            pct_change DOUBLE,
            annualized_slope DOUBLE,
            r2 DOUBLE,
            volatility DOUBLE,
            efficiency_ratio DOUBLE,
            max_drawdown DOUBLE,
            segment_type TEXT,
            segment_strength DOUBLE,
            breakout_flag BOOLEAN,
            breakdown_flag BOOLEAN,
            pullback_flag BOOLEAN,
            reversal_flag BOOLEAN,
            base_flag BOOLEAN,
            prev_segment_type TEXT,
            next_segment_type TEXT,
            segment_tags_json TEXT,
            segment_summary TEXT,
            segment_version TEXT,
            PRIMARY KEY(symbol, segment_id)
        )
    """,
    "strategy_signal": """
        CREATE TABLE IF NOT EXISTS strategy_signal (
            symbol TEXT,
            trade_date DATE,
            strategy_name TEXT,
            matched BOOLEAN,
            score DOUBLE,
            satisfied_json TEXT,
            failed_json TEXT,
            key_values_json TEXT,
            explanation TEXT,
            signal_version TEXT,
            PRIMARY KEY(symbol, trade_date, strategy_name)
        )
    """,
    "language_profile_history": """
        CREATE TABLE IF NOT EXISTS language_profile_history (
            symbol TEXT,
            trade_date DATE,
            profile_version TEXT,
            summary_text TEXT,
            summary_short TEXT,
            tags_json TEXT,
            query_facets_json TEXT,
            PRIMARY KEY(symbol, trade_date, profile_version)
        )
    """,
}


@serialized_repository
class DuckDBRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))
        self.ensure_schema()

    def ensure_schema(self) -> None:
        for sql in DDL.values():
            self.conn.execute(sql)

    def replace_table(self, table_name: str, df: pd.DataFrame) -> None:
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        self.ensure_schema()
        self.conn.execute(f"DELETE FROM {table_name}")
        if df is None or df.empty:
            return
        self.conn.register("_df_in", df)
        try:
            self.conn.execute(f"INSERT INTO {table_name} SELECT * FROM _df_in")
        finally:
            self.conn.unregister("_df_in")

    def delete_symbols(self, table_name: str, symbols: Iterable[str]) -> None:
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        self.ensure_schema()
        values = [str(s).zfill(6) for s in symbols if str(s).strip()]
        if not values:
            return
        placeholders = ", ".join(["?"] * len(values))
        self.conn.execute(f"DELETE FROM {table_name} WHERE symbol IN ({placeholders})", values)

    def replace_symbols(self, table_name: str, df: pd.DataFrame, symbols: Iterable[str]) -> None:
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        self.delete_symbols(table_name, symbols)
        if df is None or df.empty:
            return
        self.conn.register("_df_in", df)
        try:
            self.conn.execute(f"INSERT INTO {table_name} SELECT * FROM _df_in")
        finally:
            self.conn.unregister("_df_in")

    def query_df(self, sql: str, params: tuple | list | None = None) -> pd.DataFrame:
        return self.conn.execute(sql, params or []).df()

    def catalog(self) -> dict:
        tables = self.query_df(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' ORDER BY table_name"
        )
        out = {"tables": []}
        for table_name in tables["table_name"].tolist():
            cols = self.query_df(
                "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
                [table_name],
            )
            out["tables"].append(
                {
                    "table_name": table_name,
                    "columns": cols.to_dict(orient="records"),
                }
            )
        return out

    def export_catalog(self, schema_dir: Path) -> None:
        schema_dir.mkdir(parents=True, exist_ok=True)
        catalog = self.catalog()
        (schema_dir / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        for table in catalog["tables"]:
            lines = [f"# {table['table_name']}", "", "| column | type |", "|---|---|"]
            for col in table["columns"]:
                lines.append(f"| {col['column_name']} | {col['data_type']} |")
            (schema_dir / f"{table['table_name']}.md").write_text("\n".join(lines), encoding="utf-8")

    def readonly_sql(self, sql: str) -> pd.DataFrame:
        blocked = [
            "insert ",
            "update ",
            "delete ",
            "alter ",
            "drop ",
            "copy ",
            "create ",
            "attach ",
            "detach ",
            "pragma ",
            "vacuum ",
        ]
        low = sql.lower().strip()
        if any(tok in low for tok in blocked):
            raise ValueError("only readonly SQL is allowed")
        if not (low.startswith("select") or low.startswith("with") or low.startswith("describe") or low.startswith("show")):
            raise ValueError("readonly SQL must start with SELECT/WITH/DESCRIBE/SHOW")
        return self.query_df(sql)
