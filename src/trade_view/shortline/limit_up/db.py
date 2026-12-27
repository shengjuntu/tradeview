from __future__ import annotations

from pathlib import Path
import json
import duckdb
import pandas as pd
from trade_view.common.db import serialized_repository

DDL = {
    "fact_limit_event_daily": """
        CREATE TABLE IF NOT EXISTS fact_limit_event_daily (
            trade_date DATE,
            symbol TEXT,
            name TEXT,
            event_type TEXT,
            board_name TEXT,
            limit_pct DOUBLE,
            limit_up_price DOUBLE,
            is_limit_up_close BOOLEAN,
            touched_limit_up BOOLEAN,
            board_count INTEGER,
            status_tag TEXT,
            auto_score DOUBLE,
            volume DOUBLE,
            amount DOUBLE,
            turnover_rate DOUBLE,
            circ_mv DOUBLE,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol)
        )
    """,
    "fact_label_next_day": """
        CREATE TABLE IF NOT EXISTS fact_label_next_day (
            trade_date DATE,
            symbol TEXT,
            next_trade_date DATE,
            next_open DOUBLE,
            next_high DOUBLE,
            next_close DOUBLE,
            next_pct_chg DOUBLE,
            next_is_limit_up_close BOOLEAN,
            next_touched_limit_up BOOLEAN,
            next_intraday_max_ret_pct DOUBLE,
            PRIMARY KEY (trade_date, symbol)
        )
    """,
    "screening_decision": """
        CREATE TABLE IF NOT EXISTS screening_decision (
            trade_date DATE,
            symbol TEXT,
            decision_status TEXT,
            decision_reason TEXT,
            manual_score DOUBLE,
            action_plan TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol)
        )
    """,
    "note_research": """
        CREATE TABLE IF NOT EXISTS note_research (
            trade_date DATE,
            symbol TEXT,
            title TEXT,
            thesis TEXT,
            risk_points TEXT,
            conclusion TEXT,
            rating INTEGER,
            action_plan TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol)
        )
    """,
    "screening_eval_stock": """
        CREATE TABLE IF NOT EXISTS screening_eval_stock (
            trade_date DATE,
            symbol TEXT,
            positive_rule TEXT,
            selected_flag BOOLEAN,
            positive_flag BOOLEAN,
            eval_label TEXT,
            next_open_ret_pct DOUBLE,
            next_close_ret_pct DOUBLE,
            next_high_ret_pct DOUBLE,
            next_is_limit_up_close BOOLEAN,
            next_touched_limit_up BOOLEAN,
            elimination_reason TEXT,
            manual_score DOUBLE,
            PRIMARY KEY (trade_date, symbol, positive_rule)
        )
    """,
    "screening_eval_daily": """
        CREATE TABLE IF NOT EXISTS screening_eval_daily (
            trade_date DATE,
            positive_rule TEXT,
            selected_count INTEGER,
            positive_count INTEGER,
            tp_count INTEGER,
            fp_count INTEGER,
            fn_count INTEGER,
            tn_count INTEGER,
            precision_value DOUBLE,
            recall_value DOUBLE,
            f1_value DOUBLE,
            avg_next_open_ret_selected DOUBLE,
            avg_next_close_ret_selected DOUBLE,
            avg_next_high_ret_selected DOUBLE,
            hit_limit_up_rate DOUBLE,
            touch_limit_up_rate DOUBLE,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, positive_rule)
        )
    """,
    "theme_mapping": """
        CREATE TABLE IF NOT EXISTS theme_mapping (
            trade_date DATE,
            symbol TEXT,
            theme_name TEXT,
            reason_text TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol, theme_name)
        )
    """,
    "daban_limit_list_d": """
        CREATE TABLE IF NOT EXISTS daban_limit_list_d (
            trade_date DATE,
            ts_code TEXT,
            symbol TEXT,
            industry TEXT,
            name TEXT,
            close DOUBLE,
            pct_chg DOUBLE,
            amount DOUBLE,
            limit_amount DOUBLE,
            float_mv DOUBLE,
            total_mv DOUBLE,
            turnover_ratio DOUBLE,
            fd_amount DOUBLE,
            first_time TEXT,
            last_time TEXT,
            open_times INTEGER,
            up_stat TEXT,
            limit_times INTEGER,
            "limit" TEXT,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, ts_code, "limit")
        )
    """,
    "daban_limit_list_ths": """
        CREATE TABLE IF NOT EXISTS daban_limit_list_ths (
            trade_date DATE,
            ts_code TEXT,
            symbol TEXT,
            name TEXT,
            price DOUBLE,
            pct_chg DOUBLE,
            open_num INTEGER,
            lu_desc TEXT,
            limit_type TEXT,
            tag TEXT,
            status TEXT,
            first_lu_time TEXT,
            last_lu_time TEXT,
            first_ld_time TEXT,
            last_ld_time TEXT,
            limit_order DOUBLE,
            limit_amount DOUBLE,
            turnover_rate DOUBLE,
            free_float DOUBLE,
            lu_limit_order DOUBLE,
            limit_up_suc_rate DOUBLE,
            turnover DOUBLE,
            rise_rate DOUBLE,
            sum_float DOUBLE,
            market_type TEXT,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, ts_code, limit_type)
        )
    """,
    "daban_limit_step": """
        CREATE TABLE IF NOT EXISTS daban_limit_step (
            trade_date DATE,
            ts_code TEXT,
            symbol TEXT,
            name TEXT,
            nums INTEGER,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, ts_code, nums)
        )
    """,
    "daban_limit_cpt_list": """
        CREATE TABLE IF NOT EXISTS daban_limit_cpt_list (
            trade_date DATE,
            ts_code TEXT,
            name TEXT,
            days INTEGER,
            up_stat TEXT,
            cons_nums INTEGER,
            up_nums INTEGER,
            pct_chg DOUBLE,
            hot_rank TEXT,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, ts_code)
        )
    """,
    "daban_top_list": """
        CREATE TABLE IF NOT EXISTS daban_top_list (
            trade_date DATE,
            ts_code TEXT,
            symbol TEXT,
            name TEXT,
            close DOUBLE,
            pct_change DOUBLE,
            turnover_rate DOUBLE,
            amount DOUBLE,
            l_sell DOUBLE,
            l_buy DOUBLE,
            l_amount DOUBLE,
            net_amount DOUBLE,
            net_rate DOUBLE,
            amount_rate DOUBLE,
            float_values DOUBLE,
            reason TEXT,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, ts_code, reason)
        )
    """,
    "daban_top_inst": """
        CREATE TABLE IF NOT EXISTS daban_top_inst (
            trade_date DATE,
            ts_code TEXT,
            symbol TEXT,
            exalter TEXT,
            side TEXT,
            buy DOUBLE,
            buy_rate DOUBLE,
            sell DOUBLE,
            sell_rate DOUBLE,
            net_buy DOUBLE,
            reason TEXT,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, ts_code, exalter, side, reason)
        )
    """,
    "fact_limit_stock_day": """
        CREATE TABLE IF NOT EXISTS fact_limit_stock_day (
            trade_date DATE,
            symbol TEXT,
            ts_code TEXT,
            name TEXT,
            is_limit_up BOOLEAN,
            is_limit_down BOOLEAN,
            is_open_board BOOLEAN,
            limit_status TEXT,
            pool_type TEXT,
            board_count INTEGER,
            first_limit_time TEXT,
            last_limit_time TEXT,
            open_times INTEGER,
            seal_amount DOUBLE,
            turnover_rate DOUBLE,
            float_mv DOUBLE,
            amount DOUBLE,
            close DOUBLE,
            pct_chg DOUBLE,
            reason TEXT,
            tags TEXT,
            latest_sector TEXT,
            ths_status TEXT,
            source_flags TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol)
        )
    """,
    "fact_limit_ladder_day": """
        CREATE TABLE IF NOT EXISTS fact_limit_ladder_day (
            trade_date DATE,
            board_count INTEGER,
            symbol TEXT,
            ts_code TEXT,
            name TEXT,
            reason TEXT,
            tags TEXT,
            latest_sector TEXT,
            rank_in_step INTEGER,
            is_highest BOOLEAN,
            source_flags TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, board_count, symbol)
        )
    """,
    "fact_sector_heat_day": """
        CREATE TABLE IF NOT EXISTS fact_sector_heat_day (
            trade_date DATE,
            sector_name TEXT,
            limit_up_count INTEGER,
            stock_count INTEGER,
            leader_symbol TEXT,
            leader_name TEXT,
            hot_score DOUBLE,
            source TEXT,
            raw_rank TEXT,
            pct_chg DOUBLE,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, sector_name)
        )
    """,
    "fact_dragon_tiger_day": """
        CREATE TABLE IF NOT EXISTS fact_dragon_tiger_day (
            trade_date DATE,
            symbol TEXT,
            ts_code TEXT,
            name TEXT,
            reason TEXT,
            close DOUBLE,
            pct_change DOUBLE,
            turnover_rate DOUBLE,
            amount DOUBLE,
            buy_amount DOUBLE,
            sell_amount DOUBLE,
            net_buy DOUBLE,
            amount_rate DOUBLE,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol, reason)
        )
    """,
    "fact_dragon_tiger_seat": """
        CREATE TABLE IF NOT EXISTS fact_dragon_tiger_seat (
            trade_date DATE,
            symbol TEXT,
            ts_code TEXT,
            seat_name TEXT,
            seat_type TEXT,
            side TEXT,
            buy_amount DOUBLE,
            sell_amount DOUBLE,
            net_buy DOUBLE,
            reason TEXT,
            source TEXT,
            updated_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol, seat_name, side, reason)
        )
    """,
    "shortline_research_pool": """
        CREATE TABLE IF NOT EXISTS shortline_research_pool (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            first_limit_date DATE,
            last_limit_date DATE,
            last_seen_date DATE,
            recent_limit_count_5d INTEGER,
            recent_limit_count_10d INTEGER,
            recent_limit_count_20d INTEGER,
            max_board_count_20d INTEGER,
            latest_board_count INTEGER,
            latest_status TEXT,
            latest_reason TEXT,
            latest_tags TEXT,
            latest_sector TEXT,
            limit_count_total INTEGER,
            focus_level TEXT,
            manual_status TEXT,
            manual_tags TEXT,
            manual_note TEXT,
            research_stage TEXT,
            research_status TEXT,
            active_score DOUBLE,
            action_bias TEXT,
            exclude_flag BOOLEAN,
            exclude_reason TEXT,
            exclude_date DATE,
            last_reactivated_at TIMESTAMP,
            promoted_to_observe BOOLEAN,
            observe_item_id TEXT,
            promoted_at TIMESTAMP,
            created_at TIMESTAMP,
            updated_at TIMESTAMP
        )
    """,
    "shortline_research_event": """
        CREATE TABLE IF NOT EXISTS shortline_research_event (
            event_id TEXT PRIMARY KEY,
            symbol TEXT,
            trade_date DATE,
            event_type TEXT,
            event_desc TEXT,
            source TEXT,
            payload_json TEXT,
            created_at TIMESTAMP
        )
    """,
    "shortline_alert": """
        CREATE TABLE IF NOT EXISTS shortline_alert (
            alert_id TEXT PRIMARY KEY,
            symbol TEXT,
            trade_date DATE,
            alert_type TEXT,
            alert_level TEXT,
            message TEXT,
            trigger_condition TEXT,
            is_active BOOLEAN,
            is_triggered BOOLEAN,
            created_at TIMESTAMP,
            triggered_at TIMESTAMP
        )
    """,
    "shortline_stock_state_snapshot": """
        CREATE TABLE IF NOT EXISTS shortline_stock_state_snapshot (
            trade_date DATE,
            symbol TEXT,
            model_name TEXT,
            model_version TEXT,
            state TEXT,
            sub_state TEXT,
            action_bias TEXT,
            trend_score DOUBLE,
            capital_score DOUBLE,
            sector_score DOUBLE,
            catalyst_score DOUBLE,
            risk_score DOUBLE,
            final_score DOUBLE,
            confidence DOUBLE,
            reason TEXT,
            features_json TEXT,
            created_at TIMESTAMP,
            PRIMARY KEY (trade_date, symbol, model_name)
        )
    """,

    "strategy_feature_snapshot": """
        CREATE TABLE IF NOT EXISTS strategy_feature_snapshot (
            strategy_name TEXT,
            trade_date DATE,
            symbol TEXT,
            name TEXT,
            board_count INTEGER,
            reason TEXT,
            tags TEXT,
            latest_sector TEXT,
            trend_score DOUBLE,
            capital_score DOUBLE,
            sector_catalyst_score DOUBLE,
            fundamental_score DOUBLE,
            score_total DOUBLE,
            signal_level TEXT,
            action_bias TEXT,
            feature_json TEXT,
            created_at TIMESTAMP,
            PRIMARY KEY (strategy_name, trade_date, symbol)
        )
    """,
    "strategy_signal": """
        CREATE TABLE IF NOT EXISTS strategy_signal (
            strategy_name TEXT,
            trade_date DATE,
            symbol TEXT,
            name TEXT,
            score_total DOUBLE,
            score_detail_json TEXT,
            signal_level TEXT,
            action_bias TEXT,
            reason TEXT,
            created_at TIMESTAMP,
            PRIMARY KEY (strategy_name, trade_date, symbol)
        )
    """,
    "strategy_label_stock_day": """
        CREATE TABLE IF NOT EXISTS strategy_label_stock_day (
            strategy_name TEXT,
            trade_date DATE,
            symbol TEXT,
            next_trade_date DATE,
            next_open DOUBLE,
            next_high DOUBLE,
            next_low DOUBLE,
            next_close DOUBLE,
            next_pct_chg DOUBLE,
            next_is_limit_up BOOLEAN,
            next_touched_limit_up BOOLEAN,
            next_open_to_close_ret DOUBLE,
            next_open_to_high_ret DOUBLE,
            next_open_to_low_ret DOUBLE,
            created_at TIMESTAMP,
            PRIMARY KEY (strategy_name, trade_date, symbol)
        )
    """,
    "strategy_backtest_run": """
        CREATE TABLE IF NOT EXISTS strategy_backtest_run (
            run_id TEXT PRIMARY KEY,
            strategy_name TEXT,
            start_date DATE,
            end_date DATE,
            min_score DOUBLE,
            entry_mode TEXT,
            exit_mode TEXT,
            total_trades INTEGER,
            win_rate DOUBLE,
            avg_return_pct DOUBLE,
            median_return_pct DOUBLE,
            total_return_pct DOUBLE,
            max_drawdown_pct DOUBLE,
            hit_next_limit_up_rate DOUBLE,
            summary_json TEXT,
            created_at TIMESTAMP
        )
    """,
    "strategy_backtest_trade": """
        CREATE TABLE IF NOT EXISTS strategy_backtest_trade (
            run_id TEXT,
            strategy_name TEXT,
            signal_date DATE,
            entry_date DATE,
            exit_date DATE,
            symbol TEXT,
            name TEXT,
            score_total DOUBLE,
            signal_level TEXT,
            entry_price DOUBLE,
            exit_price DOUBLE,
            return_pct DOUBLE,
            max_drawdown_pct DOUBLE,
            max_profit_pct DOUBLE,
            label_next_limit_up BOOLEAN,
            reason TEXT,
            created_at TIMESTAMP,
            PRIMARY KEY (run_id, signal_date, symbol)
        )
    """,
    "daban_sync_manifest": """
        CREATE TABLE IF NOT EXISTS daban_sync_manifest (
            sync_id TEXT PRIMARY KEY,
            api_name TEXT,
            trade_date DATE,
            rows INTEGER,
            raw_path TEXT,
            params_json TEXT,
            status TEXT,
            message TEXT,
            synced_at TIMESTAMP
        )
    """,
}


@serialized_repository
class LimitUpRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))
        self.ensure_schema()

    def ensure_schema(self) -> None:
        for sql in DDL.values():
            self.conn.execute(sql)
        for alter_sql in [
            "ALTER TABLE screening_decision ADD COLUMN action_plan TEXT",
            "ALTER TABLE note_research ADD COLUMN action_plan TEXT",
            "ALTER TABLE shortline_research_pool ADD COLUMN limit_count_total INTEGER",
            "ALTER TABLE shortline_research_pool ADD COLUMN focus_level TEXT",
            "ALTER TABLE shortline_research_pool ADD COLUMN manual_status TEXT",
            "ALTER TABLE shortline_research_pool ADD COLUMN manual_tags TEXT",
            "ALTER TABLE shortline_research_pool ADD COLUMN manual_note TEXT",
            "ALTER TABLE shortline_research_pool ADD COLUMN last_reactivated_at TIMESTAMP",
        ]:
            try:
                self.conn.execute(alter_sql)
            except Exception:
                pass

    def replace_trade_dates(
        self, table_name: str, df: pd.DataFrame,
        trade_dates: list[str] | None = None, *,
        symbols: list[str] | None = None,
        scope_pairs: list[tuple[str, str]] | None = None,
    ) -> None:
        """Replace only an explicitly observed date/stock scope, atomically.

        An empty scope is always a no-op.  A valid empty result may clear its
        explicit scope, but absence of upstream data must never clear history.
        """
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        incoming = set()
        if df is not None and not df.empty and 'trade_date' in df.columns:
            incoming = {(pd.Timestamp(row['trade_date']).date().isoformat(), str(row['symbol']).zfill(6)) for _, row in df.iterrows()} if 'symbol' in df.columns else set()
        if scope_pairs is not None:
            pairs = sorted({(pd.Timestamp(td).date().isoformat(), str(sym).zfill(6)) for td, sym in scope_pairs})
            if not pairs:
                return
            if incoming - set(pairs):
                raise ValueError('replacement rows fall outside the requested date/stock scope')
            for td, sym in pairs:
                self.conn.execute(f'DELETE FROM {table_name} WHERE trade_date=? AND symbol=?', [td, sym])
        else:
            values = sorted({pd.Timestamp(x).date().isoformat() for x in (trade_dates or []) if str(x)})
            if not values or symbols == []:
                return
            if incoming and any(td not in values or (symbols is not None and sym not in {str(x).zfill(6) for x in symbols}) for td, sym in incoming):
                raise ValueError('replacement rows fall outside the requested date/stock scope')
            placeholders = ', '.join(['?'] * len(values))
            sql = f'DELETE FROM {table_name} WHERE trade_date IN ({placeholders})'
            params = list(values)
            if symbols is not None:
                syms = sorted({str(sym).zfill(6) for sym in symbols})
                sql += ' AND symbol IN (' + ', '.join(['?'] * len(syms)) + ')'
                params.extend(syms)
            self.conn.execute(sql, params)
        if df is not None and not df.empty:
            self.insert_aligned(table_name, df)

    def upsert_decisions(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        pairs = [(str(r['trade_date']), str(r['symbol']).zfill(6)) for _, r in df.iterrows()]
        if pairs:
            clauses = ' OR '.join(['(CAST(trade_date AS VARCHAR)=? AND symbol=?)'] * len(pairs))
            params: list[str] = []
            for td, sym in pairs:
                params.extend([td, sym])
            self.conn.execute(f'DELETE FROM screening_decision WHERE {clauses}', params)
        self.conn.register('_decision_df', df)
        try:
            self.conn.execute('INSERT INTO screening_decision SELECT * FROM _decision_df')
        finally:
            self.conn.unregister('_decision_df')

    def upsert_notes(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        pairs = [(str(r['trade_date']), str(r['symbol']).zfill(6)) for _, r in df.iterrows()]
        if pairs:
            clauses = ' OR '.join(['(CAST(trade_date AS VARCHAR)=? AND symbol=?)'] * len(pairs))
            params: list[str] = []
            for td, sym in pairs:
                params.extend([td, sym])
            self.conn.execute(f'DELETE FROM note_research WHERE {clauses}', params)
        self.conn.register('_note_df', df)
        try:
            self.conn.execute('INSERT INTO note_research SELECT * FROM _note_df')
        finally:
            self.conn.unregister('_note_df')

    def replace_eval_for_trade_date(self, eval_stock_df: pd.DataFrame, eval_daily_df: pd.DataFrame, trade_date: str, positive_rule: str) -> None:
        self.conn.execute('DELETE FROM screening_eval_stock WHERE CAST(trade_date AS VARCHAR)=? AND positive_rule=?', [trade_date, positive_rule])
        self.conn.execute('DELETE FROM screening_eval_daily WHERE CAST(trade_date AS VARCHAR)=? AND positive_rule=?', [trade_date, positive_rule])
        if eval_stock_df is not None and not eval_stock_df.empty:
            self.conn.register('_eval_stock_df', eval_stock_df)
            try:
                self.conn.execute('INSERT INTO screening_eval_stock SELECT * FROM _eval_stock_df')
            finally:
                self.conn.unregister('_eval_stock_df')
        if eval_daily_df is not None and not eval_daily_df.empty:
            self.conn.register('_eval_daily_df', eval_daily_df)
            try:
                self.conn.execute('INSERT INTO screening_eval_daily SELECT * FROM _eval_daily_df')
            finally:
                self.conn.unregister('_eval_daily_df')

    def upsert_theme_mapping(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        keys = [(str(r['trade_date']), str(r['symbol']).zfill(6), str(r['theme_name'])) for _, r in df.iterrows()]
        if keys:
            clauses = ' OR '.join(['(CAST(trade_date AS VARCHAR)=? AND symbol=? AND theme_name=?)'] * len(keys))
            params: list[str] = []
            for td, sym, theme in keys:
                params.extend([td, sym, theme])
            self.conn.execute(f'DELETE FROM theme_mapping WHERE {clauses}', params)
        self.conn.register('_theme_df', df)
        try:
            self.conn.execute('INSERT INTO theme_mapping SELECT * FROM _theme_df')
        finally:
            self.conn.unregister('_theme_df')


    def table_columns(self, table_name: str) -> list[str]:
        df = self.conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
            [table_name],
        ).df()
        return df['column_name'].tolist() if not df.empty else []

    def insert_aligned(self, table_name: str, df: pd.DataFrame) -> None:
        self._insert_aligned_into(table_name, df, table_name)

    def _insert_aligned_into(self, table_name: str, df: pd.DataFrame, destination: str) -> None:
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        if df is None or df.empty:
            return
        cols = self.table_columns(table_name)
        if not cols:
            raise ValueError(f'unknown table: {table_name}')
        usable = [c for c in cols if c in df.columns]
        if not usable:
            return
        aligned = df.copy()
        for c in usable:
            if c.endswith('_date') or c == 'trade_date':
                try:
                    aligned[c] = pd.to_datetime(aligned[c], errors='coerce')
                except Exception:
                    pass
        self.conn.register('_insert_df', aligned[usable])
        try:
            col_sql = ', '.join([f'"{c}"' for c in usable])
            self.conn.execute(f'INSERT INTO {destination} ({col_sql}) SELECT {col_sql} FROM _insert_df')
        finally:
            self.conn.unregister('_insert_df')

    def _replace_daban_rows(self, table: str, df: pd.DataFrame, scope: str, values: list) -> None:
        if df is None or df.empty:
            self.conn.execute(f'DELETE FROM {table} WHERE {scope}', values)
            return
        # The repository decorator already opened one transaction. Stage the
        # actual destination types so equivalent dates and omitted columns have
        # the same representation as a fresh insert.
        incoming = '_daban_replacement_rows'
        self.conn.execute(f'CREATE TEMP TABLE {incoming} AS SELECT * FROM {table} LIMIT 0')
        self._insert_aligned_into(table, df, incoming)
        keys = [row[1] for row in self.conn.execute(f"PRAGMA table_info('{table}')").fetchall() if row[5]]
        if keys:
            columns = ', '.join(f'"{key}"' for key in keys)
            matches = ' AND '.join(f'old."{key}" = fresh."{key}"' for key in keys)
            if self.conn.execute(f'SELECT 1 FROM {incoming} GROUP BY {columns} HAVING count(*) > 1 LIMIT 1').fetchall():
                raise ValueError(f'Duplicate keys in {table} replacement')
            # A narrow projection may share a legacy key with another market.
            # Preserve the existing refusal to overwrite any such record.
            if self.conn.execute(
                f'SELECT 1 FROM {table} old WHERE ({scope}) IS NOT TRUE AND EXISTS '
                f'(SELECT 1 FROM {incoming} fresh WHERE {matches}) LIMIT 1', values,
            ).fetchall():
                raise ValueError(f'{table}: incoming key conflicts with a row outside the replacement scope')
            # DuckDB 1.0 retains deleted keys in its index until commit. Update
            # matching rows in place and delete only keys absent from the batch.
            self.conn.execute(
                f'DELETE FROM {table} AS old WHERE ({scope}) AND NOT EXISTS '
                f'(SELECT 1 FROM {incoming} fresh WHERE {matches})', values,
            )
            self.conn.execute(f'INSERT OR REPLACE INTO {table} SELECT * FROM {incoming}')
        else:
            self.conn.execute(f'DELETE FROM {table} WHERE {scope}', values)
            self.conn.execute(f'INSERT INTO {table} SELECT * FROM {incoming}')
        self.conn.execute(f'DROP TABLE {incoming}')

    def upsert_daban_table(self, table_name: str, df: pd.DataFrame, trade_date: str) -> None:
        if table_name not in DDL:
            raise ValueError(f'unknown table: {table_name}')
        self._replace_daban_rows(table_name, df, 'CAST(trade_date AS VARCHAR)=?',
                                 [pd.Timestamp(trade_date).date().isoformat()])

    def upsert_daban_scope(self, table_name: str, df: pd.DataFrame, trade_date: str,
                           ts_code: str | None = None, limit_type: str | None = None,
                           market: str | None = None) -> None:
        if table_name not in DDL or not table_name.startswith('daban_'):
            raise ValueError('invalid shortline projection table')
        if df is None or df.empty:
            return
        clauses = ['CAST(trade_date AS VARCHAR)=?']
        values = [pd.Timestamp(trade_date).date().isoformat()]
        if ts_code:
            clauses.append('ts_code=?'); values.append(ts_code)
        if limit_type:
            column = 'limit' if table_name == 'daban_limit_list_d' else 'limit_type'
            clauses.append('"' + column + '"=?'); values.append(limit_type)
        if market and table_name == 'daban_limit_list_ths':
            # Old schema calls this market_type. Unknown historical market rows
            # are preserved; only matching keys from new rows are replaced.
            if 'market' in df and 'market_type' not in df:
                df = df.assign(market_type=df['market'])
            codes = sorted(df['ts_code'].astype(str).unique())
            placeholders = ','.join('?' for _ in codes)
            clauses.append(f'(market_type=? OR (market_type IS NULL AND ts_code IN ({placeholders})))')
            values.extend([market, *codes])
        self._replace_daban_rows(table_name, df, ' AND '.join(clauses), values)

    def insert_daban_manifest(self, row: dict) -> None:
        self.insert_aligned('daban_sync_manifest', pd.DataFrame([row]))


    def upsert_research_pool(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        symbols = [str(x).zfill(6) for x in df['symbol'].dropna().astype(str).tolist()]
        if symbols:
            placeholders = ', '.join(['?'] * len(symbols))
            self.conn.execute(f'DELETE FROM shortline_research_pool WHERE symbol IN ({placeholders})', symbols)
        self.insert_aligned('shortline_research_pool', df)

    def append_research_events(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        self.insert_aligned('shortline_research_event', df)

    def upsert_alerts(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        ids = [str(x) for x in df['alert_id'].dropna().astype(str).tolist()]
        if ids:
            placeholders = ', '.join(['?'] * len(ids))
            self.conn.execute(f'DELETE FROM shortline_alert WHERE alert_id IN ({placeholders})', ids)
        self.insert_aligned('shortline_alert', df)

    def upsert_state_snapshots(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        keys = [(str(r['trade_date']), str(r['symbol']).zfill(6), str(r['model_name'])) for _, r in df.iterrows()]
        if keys:
            clauses = ' OR '.join(['(CAST(trade_date AS VARCHAR)=? AND symbol=? AND model_name=?)'] * len(keys))
            params: list[str] = []
            for td, sym, model_name in keys:
                params.extend([td, sym, model_name])
            self.conn.execute(f'DELETE FROM shortline_stock_state_snapshot WHERE {clauses}', params)
        self.insert_aligned('shortline_stock_state_snapshot', df)



    def upsert_strategy_signals(self, strategy_name: str, trade_date: str, feature_df: pd.DataFrame, signal_df: pd.DataFrame) -> None:
        self.conn.execute('DELETE FROM strategy_feature_snapshot WHERE strategy_name=? AND CAST(trade_date AS VARCHAR)=?', [strategy_name, str(trade_date)])
        self.conn.execute('DELETE FROM strategy_signal WHERE strategy_name=? AND CAST(trade_date AS VARCHAR)=?', [strategy_name, str(trade_date)])
        if feature_df is not None and not feature_df.empty:
            self.insert_aligned('strategy_feature_snapshot', feature_df)
        if signal_df is not None and not signal_df.empty:
            self.insert_aligned('strategy_signal', signal_df)

    def upsert_strategy_labels(self, strategy_name: str, label_df: pd.DataFrame) -> None:
        if label_df is None or label_df.empty:
            return
        pairs = [(pd.to_datetime(r['trade_date']).date().isoformat(), str(r['symbol']).zfill(6)) for _, r in label_df.iterrows()]
        if pairs:
            clauses = ' OR '.join(['(strategy_name=? AND CAST(trade_date AS VARCHAR)=? AND symbol=?)'] * len(pairs))
            params: list[str] = []
            for td, sym in pairs:
                params.extend([strategy_name, td, sym])
            self.conn.execute(f'DELETE FROM strategy_label_stock_day WHERE {clauses}', params)
        self.insert_aligned('strategy_label_stock_day', label_df)

    def insert_backtest_run(self, row: dict, trades: pd.DataFrame) -> None:
        self.conn.execute('DELETE FROM strategy_backtest_run WHERE run_id=?', [str(row.get('run_id'))])
        self.conn.execute('DELETE FROM strategy_backtest_trade WHERE run_id=?', [str(row.get('run_id'))])
        self.insert_aligned('strategy_backtest_run', pd.DataFrame([row]))
        if trades is not None and not trades.empty:
            self.insert_aligned('strategy_backtest_trade', trades)

    def mark_research_symbol(
        self,
        symbol: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        reason: str = '',
        action_bias: str | None = None,
        focus_level: str | None = None,
        manual_tags: str | None = None,
        manual_note: str | None = None,
    ) -> dict:
        """Apply a manual mark without deleting the stock from the research universe.

        V4.9.1 rule: manual marks are focus-level decisions. They should not
        prevent a later limit-up from reactivating the stock, except when the
        user explicitly marks it as ``blocked``.
        """
        symbol = str(symbol).zfill(6)
        existing = self.query_df('SELECT * FROM shortline_research_pool WHERE symbol=?', [symbol])
        ts = pd.Timestamp.now().tz_localize(None)

        def _focus_from_status(st: str | None, fallback: str = 'normal') -> str:
            if st in {'priority', 'normal', 'review', 'low', 'excluded', 'blocked'}:
                return st
            if st in {'long_bear'}:
                return 'blocked'
            return fallback

        target_focus = focus_level or _focus_from_status(status, 'normal')
        if existing.empty:
            row = {
                'symbol': symbol,
                'name': symbol,
                'limit_count_total': 0,
                'focus_level': target_focus,
                'manual_status': status or target_focus,
                'manual_tags': manual_tags,
                'manual_note': manual_note or reason,
                'research_stage': stage or 'manual',
                'research_status': status or 'active',
                'action_bias': action_bias or ('abandon' if target_focus in {'excluded', 'blocked'} else 'watch'),
                'exclude_flag': bool(target_focus in {'excluded', 'blocked'}),
                'exclude_reason': reason if target_focus in {'excluded', 'blocked'} else None,
                'exclude_date': ts if target_focus in {'excluded', 'blocked'} else None,
                'promoted_to_observe': False,
                'created_at': ts,
                'updated_at': ts,
            }
            self.upsert_research_pool(pd.DataFrame([row]))
            return row

        row = existing.iloc[0].to_dict()
        row['focus_level'] = target_focus
        row['manual_status'] = status or target_focus
        if manual_tags is not None:
            row['manual_tags'] = manual_tags
        row['manual_note'] = manual_note or reason or row.get('manual_note')
        if status:
            row['research_status'] = status
        if stage:
            row['research_stage'] = stage
        if action_bias:
            row['action_bias'] = action_bias
        elif target_focus in {'excluded', 'blocked'}:
            row['action_bias'] = 'abandon'
        elif target_focus in {'priority', 'review'}:
            row['action_bias'] = 'alert'
        else:
            row['action_bias'] = row.get('action_bias') or 'watch'
        if target_focus in {'excluded', 'blocked'}:
            row['exclude_flag'] = True
            row['exclude_reason'] = reason
            row['exclude_date'] = ts
        else:
            row['exclude_flag'] = False
            row['exclude_reason'] = None
            row['exclude_date'] = None
        row['updated_at'] = ts
        self.upsert_research_pool(pd.DataFrame([row]))
        return row

    def query_df(self, sql: str, params: list | tuple | None = None) -> pd.DataFrame:
        return self.conn.execute(sql, params or []).df()

    def catalog(self) -> dict:
        tables = self.query_df("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' ORDER BY table_name")
        out = {'tables': []}
        for table_name in tables['table_name'].tolist():
            cols = self.query_df("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position", [table_name])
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

