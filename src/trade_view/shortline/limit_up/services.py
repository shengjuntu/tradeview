from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
import json
import re
import uuid

try:
    import yaml
except Exception:  # pragma: no cover
    yaml = None

import duckdb
import pandas as pd

from trade_view.stocklang.adapters.market_data import LocalParquetBarStore
from .db import LimitUpRepository
from .daban import (
    DABAN_CORE_APIS, DABAN_ALL_APIS, DEFAULT_THS_LIMIT_TYPES,
    DabanRawStore, TushareDabanAdapter, normalize_for_table, manifest_row,
    date_range_yyyymmdd, normalize_trade_date, split_symbols,
)
from .limit_rules import (
    get_limit_rule,
    calc_limit_up_price,
    is_limit_up_close,
    touched_limit_up,
    classify_status_tag,
    compute_auto_score,
)


@dataclass
class LimitUpPaths:
    data_dir: Path

    @property
    def root_dir(self) -> Path:
        return self.data_dir / 'shortline' / 'limit_up'

    @property
    def duckdb_path(self) -> Path:
        return self.root_dir / 'limit_up.duckdb'

    @property
    def schema_dir(self) -> Path:
        return self.root_dir / 'workspace' / 'schema'

    @property
    def raw_dir(self) -> Path:
        return self.root_dir / 'raw'

    def ensure(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.schema_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)


class LimitUpEngine:
    def __init__(self, data_dir: str | Path) -> None:
        self.paths = LimitUpPaths(Path(data_dir))
        self.paths.ensure()
        self.store = LocalParquetBarStore(Path(data_dir) / 'daily')
        self.repo = LimitUpRepository(self.paths.duckdb_path)
        self.daban_raw = DabanRawStore(self.paths.root_dir)
        self._daban_adapter: TushareDabanAdapter | None = None

    def _resolve_symbols(self, symbols: list[str] | None = None) -> list[str]:
        if symbols:
            return [str(s).zfill(6) for s in symbols]
        return self.store.list_symbols()

    @staticmethod
    def _normalize_date(s: str | None) -> pd.Timestamp | None:
        return pd.to_datetime(s).normalize() if s else None

    def build_limit_pool(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None, include_broken: bool = False) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        start = self._normalize_date(start_date)
        end = self._normalize_date(end_date)
        scope_pairs: list[tuple[str, str]] = []
        for symbol in self._resolve_symbols(symbols):
            try:
                bars = self.store.load_bars(symbol)
            except FileNotFoundError:
                continue
            if bars.empty:
                continue
            bars = bars.copy()
            bars['trade_date'] = pd.to_datetime(bars['trade_date']).dt.normalize()
            if start is not None:
                bars = bars[bars['trade_date'] >= start]
            if end is not None:
                bars = bars[bars['trade_date'] <= end]
            if bars.empty:
                continue
            scope_pairs.extend((pd.Timestamp(td).date().isoformat(), symbol) for td in bars['trade_date'])
            full = self.store.load_bars(symbol).copy()
            full['trade_date'] = pd.to_datetime(full['trade_date']).dt.normalize()
            full = full.sort_values('trade_date').reset_index(drop=True)
            streak = 0
            streak_by_date: dict[pd.Timestamp, int] = {}
            for _, r in full.iterrows():
                rule = get_limit_rule(symbol, r['trade_date'], name=r.get('name'), is_st=False)
                lup = calc_limit_up_price(r.get('pre_close'), rule.limit_pct)
                hit = is_limit_up_close(r.get('close'), lup)
                streak = streak + 1 if hit else 0
                streak_by_date[r['trade_date']] = streak
            for _, r in bars.iterrows():
                rule = get_limit_rule(symbol, r['trade_date'], name=r.get('name'), is_st=False)
                lup = calc_limit_up_price(r.get('pre_close'), rule.limit_pct)
                close_hit = is_limit_up_close(r.get('close'), lup)
                touched = touched_limit_up(r.get('high'), lup)
                if not close_hit and not (include_broken and touched):
                    continue
                td = pd.to_datetime(r['trade_date']).date().isoformat()
                rows.append({
                    'trade_date': r['trade_date'],
                    'symbol': symbol,
                    'name': r.get('name', symbol),
                    'event_type': 'limit_up' if close_hit else 'broken_board',
                    'board_name': rule.board_name,
                    'limit_pct': float(rule.limit_pct),
                    'limit_up_price': lup,
                    'is_limit_up_close': bool(close_hit),
                    'touched_limit_up': bool(touched),
                    'board_count': int(streak_by_date.get(r['trade_date'], 0)),
                    'status_tag': classify_status_tag(r.get('open'), r.get('high'), r.get('low'), r.get('close'), lup, close_hit, touched),
                    'auto_score': compute_auto_score(streak_by_date.get(r['trade_date'], 0), r.get('turnover_rate'), r.get('amount'), None),
                    'volume': pd.to_numeric(r.get('volume'), errors='coerce'),
                    'amount': pd.to_numeric(r.get('amount'), errors='coerce'),
                    'turnover_rate': pd.to_numeric(r.get('turnover_rate'), errors='coerce'),
                    'circ_mv': pd.to_numeric(r.get('circ_mv'), errors='coerce'),
                    'source': r.get('source', 'trade_view'),
                    'updated_at': pd.Timestamp.now().tz_localize(None),
                })
        result = pd.DataFrame(rows)
        if not result.empty:
            result = result.sort_values(['trade_date', 'board_count', 'symbol'], ascending=[True, False, True])
        self.repo.replace_trade_dates('fact_limit_event_daily', result, scope_pairs=scope_pairs)
        return result

    def build_next_day_labels(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        events = self.repo.query_df(
            'SELECT trade_date, symbol FROM fact_limit_event_daily WHERE (? IS NULL OR trade_date >= ?) AND (? IS NULL OR trade_date <= ?)',
            [start_date, start_date, end_date, end_date],
        )
        if symbols:
            syms = [str(s).zfill(6) for s in symbols]
            events = events[events['symbol'].astype(str).isin(syms)]
        rows: list[dict[str, Any]] = []
        for _, e in events.iterrows():
            symbol = str(e['symbol']).zfill(6)
            bars = self.store.load_bars(symbol).copy()
            bars['trade_date'] = pd.to_datetime(bars['trade_date']).dt.normalize()
            bars = bars.sort_values('trade_date').reset_index(drop=True)
            td = pd.to_datetime(e['trade_date']).normalize()
            idx = bars.index[bars['trade_date'] == td]
            if len(idx) == 0 or idx[0] + 1 >= len(bars):
                continue
            prev = bars.loc[idx[0]]
            nxt = bars.loc[idx[0] + 1]
            rule = get_limit_rule(symbol, nxt['trade_date'], name=nxt.get('name'), is_st=False)
            lup = calc_limit_up_price(nxt.get('pre_close'), rule.limit_pct)
            rows.append({
                'trade_date': td,
                'symbol': symbol,
                'next_trade_date': nxt['trade_date'],
                'next_open': pd.to_numeric(nxt.get('open'), errors='coerce'),
                'next_high': pd.to_numeric(nxt.get('high'), errors='coerce'),
                'next_close': pd.to_numeric(nxt.get('close'), errors='coerce'),
                'next_pct_chg': pd.to_numeric(nxt.get('pct_chg'), errors='coerce'),
                'next_is_limit_up_close': bool(is_limit_up_close(nxt.get('close'), lup)),
                'next_touched_limit_up': bool(touched_limit_up(nxt.get('high'), lup)),
                'next_intraday_max_ret_pct': (float(nxt['high']) / float(prev['close']) - 1.0) * 100.0 if pd.notna(prev.get('close')) and pd.notna(nxt.get('high')) and float(prev['close']) > 0 else None,
            })
        result = pd.DataFrame(rows)
        pairs = [(pd.Timestamp(row['trade_date']).date().isoformat(), str(row['symbol']).zfill(6)) for _, row in result.iterrows()]
        self.repo.replace_trade_dates('fact_label_next_day', result, scope_pairs=pairs)
        return result

    def import_theme_mapping_csv(self, csv_path: str | Path) -> pd.DataFrame:
        df = pd.read_csv(csv_path)
        if df.empty:
            return df
        df = df.copy()
        df.columns = [str(c).strip() for c in df.columns]
        required = {'trade_date', 'symbol', 'theme_name'}
        missing = required - set(df.columns)
        if missing:
            raise ValueError(f'missing columns: {sorted(missing)}')
        if 'reason_text' not in df.columns:
            df['reason_text'] = ''
        df['trade_date'] = pd.to_datetime(df['trade_date']).dt.normalize()
        df['symbol'] = df['symbol'].astype(str).str.zfill(6)
        df['theme_name'] = df['theme_name'].astype(str).str.strip()
        df['reason_text'] = df['reason_text'].fillna('').astype(str)
        df['updated_at'] = pd.Timestamp.now().tz_localize(None)
        df = df[['trade_date', 'symbol', 'theme_name', 'reason_text', 'updated_at']].drop_duplicates(['trade_date', 'symbol', 'theme_name'])
        self.repo.upsert_theme_mapping(df)
        return df

    def list_theme_mapping(self, trade_date: str | None = None, theme_name: str | None = None, limit: int = 200) -> pd.DataFrame:
        sql = 'SELECT * FROM theme_mapping WHERE (? IS NULL OR CAST(trade_date AS VARCHAR)=?) AND (? IS NULL OR theme_name=?) ORDER BY trade_date DESC, theme_name, symbol LIMIT ?'
        return self.repo.query_df(sql, [trade_date, trade_date, theme_name, theme_name, limit])

    def list_pool(self, trade_date: str, limit: int = 100) -> pd.DataFrame:
        sql = (
            "SELECT e.*, COALESCE(string_agg(DISTINCT t.theme_name, ' / ' ORDER BY t.theme_name), '') AS theme_names "
            "FROM fact_limit_event_daily e "
            "LEFT JOIN theme_mapping t ON e.trade_date=t.trade_date AND e.symbol=t.symbol "
            "WHERE e.trade_date = ? "
            "GROUP BY ALL "
            "ORDER BY e.board_count DESC, e.auto_score DESC, e.symbol LIMIT ?"
        )
        return self.repo.query_df(sql, [trade_date, limit])

    def ladder(self, trade_date: str, group_by: str = 'board') -> str:
        df = self.list_pool(trade_date, limit=5000)
        if df.empty:
            return '(empty)'
        group_by = (group_by or 'board').strip().lower()
        lines: list[str] = [f'涨停梯队图 {trade_date}']
        for board_count in sorted(df['board_count'].dropna().astype(int).unique(), reverse=True):
            sec = df[df['board_count'].astype(int) == board_count]
            lines.append(f'\n{board_count}板:')
            if group_by == 'theme':
                expanded: list[tuple[str, str]] = []
                for row in sec.itertuples(index=False):
                    names = [x.strip() for x in str(getattr(row, 'theme_names', '') or '').split('/') if x.strip()] or ['未分组']
                    for theme in names:
                        expanded.append((theme, f"{getattr(row, 'symbol', '')} {getattr(row, 'name', '')}".strip()))
                if not expanded:
                    continue
                tmp = pd.DataFrame(expanded, columns=['theme_name', 'label'])
                for theme_name, g in tmp.groupby('theme_name', dropna=False):
                    lines.append(f'  [{theme_name}] ' + ' / '.join(g['label'].tolist()))
            else:
                for board_name, g in sec.groupby('board_name', dropna=False):
                    labels = [f"{getattr(row, 'symbol', '')} {getattr(row, 'name', '')}".strip() for row in g.itertuples(index=False)]
                    lines.append(f'  [{board_name}] ' + ' / '.join(labels))
        return '\n'.join(lines)


    def get_day_ladder_detail(self, trade_date: str, include_open_board: bool = True, include_limit_down: bool = False, limit: int = 5000) -> dict[str, Any]:
        """Structured daily limit-up ladder for the GUI.

        This is a pure fact view. It intentionally does not classify lifecycle state;
        it only shows what happened on the selected date, enriched with latest
        research-pool/manual focus and latest model snapshot when available.
        """
        td = self._day_iso(trade_date)
        limit = max(1, int(limit or 5000))
        fact = self.repo.query_df(
            """
            SELECT f.*,
                   p.focus_level,
                   p.manual_status,
                   p.promoted_to_observe,
                   p.limit_count_total,
                   s.state AS model_state,
                   s.action_bias AS model_action_bias,
                   s.final_score AS model_score
            FROM fact_limit_stock_day f
            LEFT JOIN shortline_research_pool p ON f.symbol=p.symbol
            LEFT JOIN shortline_stock_state_snapshot s
              ON f.symbol=s.symbol AND CAST(s.trade_date AS VARCHAR)=? AND s.model_name='trend_lifecycle_v1'
            WHERE CAST(f.trade_date AS VARCHAR)=?
            ORDER BY COALESCE(f.board_count, 0) DESC, COALESCE(f.amount, 0) DESC, f.symbol
            LIMIT ?
            """,
            [td, td, limit],
        )
        if fact.empty:
            return {
                'trade_date': td,
                'summary': {'limit_up_count': 0, 'open_board_count': 0, 'limit_down_count': 0, 'highest_board': 0, 'rows': 0},
                'groups': [],
                'open_board': [],
                'limit_down': [],
                'items': [],
            }
        bool_col = lambda col: fact[col].fillna(False).astype(bool) if col in fact.columns else pd.Series([False] * len(fact))
        limit_up_df = fact[bool_col('is_limit_up')].copy()
        open_df = fact[bool_col('is_open_board') & ~bool_col('is_limit_up')].copy() if include_open_board else pd.DataFrame()
        down_df = fact[bool_col('is_limit_down')].copy() if include_limit_down else pd.DataFrame()
        groups: list[dict[str, Any]] = []
        if not limit_up_df.empty and 'board_count' in limit_up_df.columns:
            tmp = limit_up_df.copy()
            tmp['board_count_num'] = pd.to_numeric(tmp['board_count'], errors='coerce').fillna(1).astype(int)
            for board_count in sorted(tmp['board_count_num'].unique().tolist(), reverse=True):
                g = tmp[tmp['board_count_num'] == board_count].copy()
                label = '首板' if board_count <= 1 else f'{board_count}板'
                records = g.drop(columns=['board_count_num'], errors='ignore').to_dict(orient='records')
                for r in records:
                    r['group_label'] = label
                groups.append({'board_count': int(board_count), 'label': label, 'count': int(len(records)), 'items': records})
        highest = 0
        if not limit_up_df.empty and 'board_count' in limit_up_df.columns:
            highest = int(pd.to_numeric(limit_up_df['board_count'], errors='coerce').fillna(0).max())
        return {
            'trade_date': td,
            'summary': {
                'limit_up_count': int(len(limit_up_df)),
                'open_board_count': int(len(open_df)) if not open_df.empty else 0,
                'limit_down_count': int(len(down_df)) if not down_df.empty else 0,
                'highest_board': highest,
                'rows': int(len(fact)),
            },
            'groups': groups,
            'open_board': open_df.to_dict(orient='records') if not open_df.empty else [],
            'limit_down': down_df.to_dict(orient='records') if not down_df.empty else [],
            'items': fact.to_dict(orient='records'),
        }

    def query_limit_history_samples(
        self,
        end_date: str,
        lookback: int = 120,
        min_limit_count: int = 1,
        min_board_count: int = 1,
        keyword: str | None = None,
        sector: str | None = None,
        reason_keyword: str | None = None,
        focus_level: str | None = None,
        limit: int = 1000,
    ) -> dict[str, Any]:
        """Query all stocks that had limit-up events in the lookback window.

        This is also a fact/sample view: it aggregates historical limit-up facts
        and only attaches current research-pool/manual/model state for reference.
        """
        end_iso = self._day_iso(end_date)
        lookback = max(1, int(lookback or 120))
        limit = max(1, int(limit or 1000))
        dates_df = self.repo.query_df(
            """
            SELECT DISTINCT CAST(trade_date AS VARCHAR) AS trade_date
            FROM fact_limit_stock_day
            WHERE CAST(trade_date AS VARCHAR)<=?
            ORDER BY trade_date DESC
            LIMIT ?
            """,
            [end_iso, lookback],
        )
        if dates_df.empty:
            return {'end_date': end_iso, 'lookback': lookback, 'start_date': None, 'items': [], 'summary': {'stocks': 0, 'facts': 0}}
        start_iso = str(dates_df['trade_date'].min())
        fact = self.repo.query_df(
            """
            SELECT * FROM fact_limit_stock_day
            WHERE CAST(trade_date AS VARCHAR)>=? AND CAST(trade_date AS VARCHAR)<=? AND COALESCE(is_limit_up, FALSE)=TRUE
            """,
            [start_iso, end_iso],
        )
        if fact.empty:
            return {'end_date': end_iso, 'lookback': lookback, 'start_date': start_iso, 'items': [], 'summary': {'stocks': 0, 'facts': 0}}
        df = fact.copy()
        df['symbol'] = df['symbol'].astype(str).str.zfill(6)
        df['trade_date_str'] = df['trade_date'].astype(str)
        if keyword:
            kw = str(keyword).strip().lower()
            if kw:
                mask = (
                    df['symbol'].astype(str).str.lower().str.contains(kw, na=False)
                    | df.get('name', pd.Series('', index=df.index)).astype(str).str.lower().str.contains(kw, na=False)
                    | df.get('tags', pd.Series('', index=df.index)).astype(str).str.lower().str.contains(kw, na=False)
                    | df.get('reason', pd.Series('', index=df.index)).astype(str).str.lower().str.contains(kw, na=False)
                    | df.get('latest_sector', pd.Series('', index=df.index)).astype(str).str.lower().str.contains(kw, na=False)
                )
                df = df[mask]
        if sector:
            sec = str(sector).strip().lower()
            if sec:
                df = df[df.get('latest_sector', pd.Series('', index=df.index)).astype(str).str.lower().str.contains(sec, na=False)]
        if reason_keyword:
            rk = str(reason_keyword).strip().lower()
            if rk:
                df = df[df.get('reason', pd.Series('', index=df.index)).astype(str).str.lower().str.contains(rk, na=False)]
        if df.empty:
            return {'end_date': end_iso, 'lookback': lookback, 'start_date': start_iso, 'items': [], 'summary': {'stocks': 0, 'facts': 0}}
        df['board_count_num'] = pd.to_numeric(df.get('board_count', 1), errors='coerce').fillna(1).astype(int)
        rows: list[dict[str, Any]] = []
        pool = self.repo.query_df(
            """
            SELECT p.symbol, p.focus_level, p.manual_status, p.promoted_to_observe, p.limit_count_total,
                   s.state AS model_state, s.action_bias AS model_action_bias, s.final_score AS model_score
            FROM shortline_research_pool p
            LEFT JOIN shortline_stock_state_snapshot s
              ON p.symbol=s.symbol AND CAST(s.trade_date AS VARCHAR)<=? AND s.model_name='trend_lifecycle_v1'
            QUALIFY row_number() OVER (PARTITION BY p.symbol ORDER BY s.trade_date DESC NULLS LAST, s.created_at DESC NULLS LAST)=1
            """,
            [end_iso],
        )
        pool_by_symbol = {str(r.get('symbol')).zfill(6): r for r in pool.to_dict(orient='records')} if not pool.empty else {}
        for sym, g in df.sort_values('trade_date_str').groupby('symbol', dropna=False):
            latest = g.sort_values('trade_date_str').iloc[-1].to_dict()
            rec = {
                'symbol': sym,
                'name': latest.get('name'),
                'first_limit_date': str(g['trade_date_str'].min()),
                'last_limit_date': str(g['trade_date_str'].max()),
                'limit_count': int(len(g)),
                'max_board_count': int(g['board_count_num'].max()),
                'latest_board_count': self._safe_int(latest.get('board_count'), 0),
                'latest_sector': latest.get('latest_sector'),
                'latest_reason': latest.get('reason') or latest.get('tags'),
                'latest_first_limit_time': latest.get('first_limit_time'),
                'latest_open_times': latest.get('open_times'),
                'latest_turnover_rate': latest.get('turnover_rate'),
                'latest_amount': latest.get('amount'),
                'latest_pct_chg': latest.get('pct_chg'),
            }
            rec.update(pool_by_symbol.get(sym, {}))
            rows.append(rec)
        min_limit_count = max(1, int(min_limit_count or 1))
        min_board_count = max(1, int(min_board_count or 1))
        rows = [r for r in rows if int(r.get('limit_count') or 0) >= min_limit_count and int(r.get('max_board_count') or 0) >= min_board_count]
        if focus_level:
            rows = [r for r in rows if str(r.get('focus_level') or '') == str(focus_level)]
        rows.sort(key=lambda r: (int(r.get('limit_count') or 0), int(r.get('max_board_count') or 0), str(r.get('last_limit_date') or '')), reverse=True)
        rows = rows[:limit]
        return {
            'end_date': end_iso,
            'lookback': lookback,
            'start_date': start_iso,
            'summary': {'stocks': int(len(rows)), 'facts': int(len(df)), 'raw_stocks': int(df['symbol'].nunique())},
            'items': rows,
        }

    def decide(self, trade_date: str, symbol: str, decision_status: str, decision_reason: str = '', manual_score: float | None = None, action_plan: str = '') -> dict[str, Any]:
        row = {
            'trade_date': pd.to_datetime(trade_date).date().isoformat(),
            'symbol': str(symbol).zfill(6),
            'decision_status': decision_status,
            'decision_reason': decision_reason,
            'manual_score': float(manual_score) if manual_score is not None else None,
            'action_plan': action_plan,
            'updated_at': pd.Timestamp.now().tz_localize(None),
        }
        self.repo.upsert_decisions(pd.DataFrame([row]))
        return row

    def note(self, trade_date: str, symbol: str, title: str = '', thesis: str = '', risk_points: str = '', conclusion: str = '', rating: int | None = None, action_plan: str = '') -> dict[str, Any]:
        row = {
            'trade_date': pd.to_datetime(trade_date).date().isoformat(),
            'symbol': str(symbol).zfill(6),
            'title': title,
            'thesis': thesis,
            'risk_points': risk_points,
            'conclusion': conclusion,
            'rating': int(rating) if rating is not None else None,
            'action_plan': action_plan,
            'updated_at': pd.Timestamp.now().tz_localize(None),
        }
        self.repo.upsert_notes(pd.DataFrame([row]))
        return row

    @staticmethod
    def _positive_flag(labels: pd.Series, positive_rule: str) -> bool:
        rule = (positive_rule or 'high_7').strip().lower()
        if rule == 'limit_up_close':
            return bool(labels.get('next_is_limit_up_close'))
        if rule == 'touch_limit_up':
            return bool(labels.get('next_touched_limit_up'))
        if rule.startswith('high_'):
            try:
                th = float(rule.split('_', 1)[1])
            except Exception:
                th = 7.0
            val = pd.to_numeric(labels.get('next_intraday_max_ret_pct'), errors='coerce')
            return bool(pd.notna(val) and float(val) >= th)
        if rule.startswith('close_'):
            try:
                th = float(rule.split('_', 1)[1])
            except Exception:
                th = 3.0
            val = pd.to_numeric(labels.get('next_pct_chg'), errors='coerce')
            return bool(pd.notna(val) and float(val) >= th)
        return bool(labels.get('next_touched_limit_up'))

    def evaluate_day(self, trade_date: str, positive_rule: str = 'high_7') -> dict[str, Any]:
        td = pd.to_datetime(trade_date).date().isoformat()
        pool = self.repo.query_df(
            'SELECT e.trade_date, e.symbol, e.name, d.decision_status, d.decision_reason, d.manual_score '
            'FROM fact_limit_event_daily e '
            'LEFT JOIN screening_decision d ON e.trade_date = d.trade_date AND e.symbol = d.symbol '
            'WHERE CAST(e.trade_date AS VARCHAR) = ? ORDER BY e.board_count DESC, e.auto_score DESC, e.symbol',
            [td],
        )
        labels = self.repo.query_df('SELECT * FROM fact_label_next_day WHERE CAST(trade_date AS VARCHAR) = ?', [td])
        merged = pool.merge(labels, on=['trade_date', 'symbol'], how='left') if not pool.empty else pool
        rows: list[dict[str, Any]] = []
        for _, r in merged.iterrows():
            selected_flag = str(r.get('decision_status') or 'pending') in {'watchlist', 'candidate', 'focus', 'selected'}
            positive_flag = self._positive_flag(r, positive_rule)
            eval_label = 'tp' if selected_flag and positive_flag else 'fp' if selected_flag and not positive_flag else 'fn' if (not selected_flag) and positive_flag else 'tn'
            rows.append({
                'trade_date': td,
                'symbol': str(r['symbol']).zfill(6),
                'positive_rule': positive_rule,
                'selected_flag': bool(selected_flag),
                'positive_flag': bool(positive_flag),
                'eval_label': eval_label,
                'next_open_ret_pct': None,
                'next_close_ret_pct': pd.to_numeric(r.get('next_pct_chg'), errors='coerce'),
                'next_high_ret_pct': pd.to_numeric(r.get('next_intraday_max_ret_pct'), errors='coerce'),
                'next_is_limit_up_close': bool(r.get('next_is_limit_up_close')),
                'next_touched_limit_up': bool(r.get('next_touched_limit_up')),
                'elimination_reason': None if selected_flag else (r.get('decision_reason') or ''),
                'manual_score': pd.to_numeric(r.get('manual_score'), errors='coerce'),
            })
        eval_stock_df = pd.DataFrame(rows)
        if eval_stock_df.empty:
            eval_daily_df = pd.DataFrame(columns=['trade_date','positive_rule','selected_count','positive_count','tp_count','fp_count','fn_count','tn_count','precision_value','recall_value','f1_value','avg_next_open_ret_selected','avg_next_close_ret_selected','avg_next_high_ret_selected','hit_limit_up_rate','touch_limit_up_rate','updated_at'])
        else:
            selected = eval_stock_df[eval_stock_df['selected_flag'] == True]
            tp = int((eval_stock_df['eval_label'] == 'tp').sum())
            fp = int((eval_stock_df['eval_label'] == 'fp').sum())
            fn = int((eval_stock_df['eval_label'] == 'fn').sum())
            tn = int((eval_stock_df['eval_label'] == 'tn').sum())
            precision = tp / (tp + fp) if (tp + fp) else None
            recall = tp / (tp + fn) if (tp + fn) else None
            f1 = (2 * precision * recall / (precision + recall)) if (precision is not None and recall is not None and (precision + recall) > 0) else None
            eval_daily_df = pd.DataFrame([{
                'trade_date': td,
                'positive_rule': positive_rule,
                'selected_count': int(eval_stock_df['selected_flag'].sum()),
                'positive_count': int(eval_stock_df['positive_flag'].sum()),
                'tp_count': tp,
                'fp_count': fp,
                'fn_count': fn,
                'tn_count': tn,
                'precision_value': precision,
                'recall_value': recall,
                'f1_value': f1,
                'avg_next_open_ret_selected': None,
                'avg_next_close_ret_selected': float(pd.to_numeric(selected['next_close_ret_pct'], errors='coerce').mean()) if not selected.empty else None,
                'avg_next_high_ret_selected': float(pd.to_numeric(selected['next_high_ret_pct'], errors='coerce').mean()) if not selected.empty else None,
                'hit_limit_up_rate': float(selected['next_is_limit_up_close'].mean()) if not selected.empty else None,
                'touch_limit_up_rate': float(selected['next_touched_limit_up'].mean()) if not selected.empty else None,
                'updated_at': pd.Timestamp.now().tz_localize(None),
            }])
        self.repo.replace_eval_for_trade_date(eval_stock_df, eval_daily_df, td, positive_rule)
        return {'trade_date': td, 'positive_rule': positive_rule, 'rows': int(len(eval_stock_df)), 'summary': eval_daily_df.to_dict(orient='records')[0] if not eval_daily_df.empty else {}}

    def get_eval_summary(self, trade_date: str, positive_rule: str = 'high_7') -> dict[str, Any]:
        td = pd.to_datetime(trade_date).date().isoformat()
        df = self.repo.query_df('SELECT * FROM screening_eval_daily WHERE CAST(trade_date AS VARCHAR)=? AND positive_rule=?', [td, positive_rule])
        return df.to_dict(orient='records')[0] if not df.empty else {}

    def list_missed(self, trade_date: str, positive_rule: str = 'high_7') -> pd.DataFrame:
        td = pd.to_datetime(trade_date).date().isoformat()
        return self.repo.query_df(
            'SELECT s.*, e.name FROM screening_eval_stock s LEFT JOIN fact_limit_event_daily e ON s.trade_date=e.trade_date AND s.symbol=e.symbol '
            'WHERE CAST(s.trade_date AS VARCHAR)=? AND s.positive_rule=? AND s.selected_flag=FALSE AND s.positive_flag=TRUE '
            'ORDER BY s.next_high_ret_pct DESC, s.symbol',
            [td, positive_rule],
        )

    def daily_run(self, trade_date: str, symbols: list[str] | None = None, rebuild_window_days: int = 7, include_broken: bool = False) -> dict[str, Any]:
        end = pd.to_datetime(trade_date).normalize()
        start = end - pd.Timedelta(days=max(0, int(rebuild_window_days) - 1))
        pool = self.build_limit_pool(symbols=symbols, start_date=start.date().isoformat(), end_date=end.date().isoformat(), include_broken=include_broken)
        labels = self.build_next_day_labels(symbols=symbols, start_date=start.date().isoformat(), end_date=end.date().isoformat())
        return {
            'trade_date': end.date().isoformat(),
            'window_start': start.date().isoformat(),
            'window_end': end.date().isoformat(),
            'pool_rows': int(len(pool)),
            'label_rows': int(len(labels)),
        }


    @property
    def daban_adapter(self) -> TushareDabanAdapter:
        if self._daban_adapter is None:
            self._daban_adapter = TushareDabanAdapter()
        return self._daban_adapter

    @staticmethod
    def _normalize_daban_apis(apis: list[str] | str | None = None) -> list[str]:
        if apis is None or apis == '' or apis == 'core':
            return list(DABAN_CORE_APIS)
        if apis == 'all':
            return list(DABAN_ALL_APIS)
        if isinstance(apis, str):
            items = [x.strip() for x in apis.replace('，', ',').split(',') if x.strip()]
        else:
            items = [str(x).strip() for x in apis if str(x).strip()]
        valid = set(DABAN_ALL_APIS)
        bad = [x for x in items if x not in valid]
        if bad:
            raise ValueError(f'unsupported daban apis: {bad}; valid={sorted(valid)}')
        return items

    @staticmethod
    def _table_for_api(api_name: str) -> str:
        return {
            'limit_list_d': 'daban_limit_list_d',
            'limit_list_ths': 'daban_limit_list_ths',
            'limit_step': 'daban_limit_step',
            'limit_cpt_list': 'daban_limit_cpt_list',
            'top_list': 'daban_top_list',
            'top_inst': 'daban_top_inst',
        }[api_name]

    def _fetch_daban_api(self, api_name: str, trade_date: str, *, ths_limit_types: list[str] | None = None) -> pd.DataFrame:
        adapter = self.daban_adapter
        if api_name == 'limit_list_d':
            return adapter.limit_list_d(trade_date=trade_date)
        if api_name == 'limit_list_ths':
            frames: list[pd.DataFrame] = []
            for lt in ths_limit_types or DEFAULT_THS_LIMIT_TYPES:
                df = adapter.limit_list_ths(trade_date=trade_date, limit_type=lt)
                if df is not None and not df.empty:
                    if 'limit_type' not in df.columns:
                        df = df.copy()
                        df['limit_type'] = lt
                    frames.append(df)
            return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        if api_name == 'limit_step':
            return adapter.limit_step(trade_date=trade_date)
        if api_name == 'limit_cpt_list':
            return adapter.limit_cpt_list(trade_date=trade_date)
        if api_name == 'top_list':
            return adapter.top_list(trade_date=trade_date)
        if api_name == 'top_inst':
            return adapter.top_inst(trade_date=trade_date)
        raise ValueError(f'unsupported daban api: {api_name}')

    def sync_daban_day(
        self,
        trade_date: str,
        apis: list[str] | str | None = None,
        ths_limit_types: list[str] | None = None,
        continue_on_error: bool = True,
        progress_callback: Callable[[str], None] | None = None,
        sleep_sec: float = 0.0,
    ) -> dict[str, Any]:
        td = normalize_trade_date(trade_date)
        api_list = self._normalize_daban_apis(apis)
        result: dict[str, Any] = {
            'trade_date': td,
            'apis': api_list,
            'status': 'success',
            'tables': {},
            'rows_total': 0,
            'failed': 0,
            'failed_items': [],
        }
        for i, api_name in enumerate(api_list, start=1):
            if progress_callback:
                progress_callback(f'daban {td} {api_name} ({i}/{len(api_list)})')
            params = {'trade_date': td}
            if api_name == 'limit_list_ths':
                params['limit_types'] = ths_limit_types or DEFAULT_THS_LIMIT_TYPES
            try:
                raw = self._fetch_daban_api(api_name, td, ths_limit_types=ths_limit_types)
                raw_path = self.daban_raw.save(api_name, td, raw)
                norm = normalize_for_table(api_name, raw)
                table = self._table_for_api(api_name)
                self.repo.upsert_daban_table(table, norm, td)
                rows = int(len(norm))
                self.repo.insert_daban_manifest(manifest_row(api_name, td, rows, str(raw_path), 'success', '', params))
                result['tables'][api_name] = {'rows': rows, 'raw_path': str(raw_path), 'table': table}
                result['rows_total'] += rows
            except Exception as exc:
                item = {'api_name': api_name, 'error': str(exc), 'error_type': type(exc).__name__}
                result['failed_items'].append(item)
                result['failed'] += 1
                result['status'] = 'partial_failed' if continue_on_error else 'failed'
                try:
                    self.repo.insert_daban_manifest(manifest_row(api_name, td, 0, None, 'failed', str(exc), params))
                except Exception:
                    pass
                if not continue_on_error:
                    raise
            if sleep_sec and sleep_sec > 0:
                import time
                time.sleep(float(sleep_sec))
        return result

    def sync_daban_range(
        self,
        start_date: str,
        end_date: str,
        apis: list[str] | str | None = None,
        ths_limit_types: list[str] | None = None,
        continue_on_error: bool = True,
        progress_callback: Callable[[str], None] | None = None,
        sleep_sec: float = 0.0,
    ) -> dict[str, Any]:
        dates = date_range_yyyymmdd(start_date, end_date)
        out = {
            'start_date': normalize_trade_date(start_date),
            'end_date': normalize_trade_date(end_date),
            'days': len(dates),
            'status': 'success',
            'rows_total': 0,
            'failed': 0,
            'failed_items': [],
            'daily': [],
        }
        for idx, td in enumerate(dates, start=1):
            if progress_callback:
                progress_callback(f'daban range {td} ({idx}/{len(dates)})')
            res = self.sync_daban_day(td, apis=apis, ths_limit_types=ths_limit_types, continue_on_error=continue_on_error, sleep_sec=sleep_sec)
            out['daily'].append(res)
            out['rows_total'] += int(res.get('rows_total', 0))
            if res.get('failed'):
                out['failed'] += int(res.get('failed', 0))
                out['failed_items'].extend(res.get('failed_items') or [])
                out['status'] = 'partial_failed'
        return out

    def get_daban_day(self, trade_date: str, limit: int = 500) -> dict[str, Any]:
        td = pd.to_datetime(trade_date).date().isoformat()
        tables = {
            'limit_list_d': 'daban_limit_list_d',
            'limit_list_ths': 'daban_limit_list_ths',
            'limit_step': 'daban_limit_step',
            'limit_cpt_list': 'daban_limit_cpt_list',
            'top_list': 'daban_top_list',
            'top_inst': 'daban_top_inst',
        }
        out: dict[str, Any] = {'trade_date': td}
        for key, table in tables.items():
            df = self.repo.query_df(f'SELECT * FROM {table} WHERE CAST(trade_date AS VARCHAR)=? LIMIT ?', [td, int(limit)])
            out[key] = df.to_dict(orient='records')
        # Useful compact summaries for CLI/GUI.
        step = pd.DataFrame(out.get('limit_step') or [])
        if not step.empty and 'nums' in step.columns:
            try:
                step['nums'] = pd.to_numeric(step['nums'], errors='coerce')
                out['highest_step'] = int(step['nums'].max()) if pd.notna(step['nums'].max()) else None
            except Exception:
                out['highest_step'] = None
        cpt = pd.DataFrame(out.get('limit_cpt_list') or [])
        out['top_concepts'] = cpt.head(20).to_dict(orient='records') if not cpt.empty else []
        return out


    @staticmethod
    def _day_iso(value: str) -> str:
        return pd.to_datetime(value).date().isoformat()

    @staticmethod
    def _safe_int(value: Any, default: int = 0) -> int:
        try:
            if value is None or pd.isna(value):
                return default
            return int(float(value))
        except Exception:
            return default

    @staticmethod
    def _safe_float(value: Any) -> float | None:
        try:
            if value is None or pd.isna(value):
                return None
            return float(value)
        except Exception:
            return None

    @staticmethod
    def _first_non_empty(*values: Any) -> str | None:
        for v in values:
            if v is None or (isinstance(v, float) and pd.isna(v)):
                continue
            s = str(v).strip()
            if s and s.lower() not in {'nan', 'none', 'null'}:
                return s
        return None

    @staticmethod
    def _extract_board_count(*texts: Any) -> int:
        joined = ' '.join([str(x) for x in texts if x is not None and not pd.isna(x)])
        if not joined:
            return 1
        m = re.search(r'(\d+)\s*天\s*(\d+)\s*板', joined)
        if m:
            return int(m.group(2))
        m = re.search(r'(\d+)\s*板', joined)
        if m:
            return int(m.group(1))
        return 1

    @staticmethod
    def _split_tags(text: Any) -> list[str]:
        if text is None or (isinstance(text, float) and pd.isna(text)):
            return []
        raw = str(text)
        for sep in ['+', '/', '|', '，', ',', ';', '；', '、', ' ']:
            raw = raw.replace(sep, ',')
        return [x.strip() for x in raw.split(',') if x.strip()]

    def _query_trade_date(self, table_name: str, trade_date: str) -> pd.DataFrame:
        td = self._day_iso(trade_date)
        return self.repo.query_df(
            f"SELECT * FROM {table_name} WHERE CAST(trade_date AS VARCHAR)=?",
            [td],
        )

    def build_canonical_day(self, trade_date: str) -> dict[str, Any]:
        """Build canonical shortline fact tables from raw daban tables for one trade date."""
        td = self._day_iso(trade_date)
        now = pd.Timestamp.now().tz_localize(None)
        ths = self._query_trade_date('daban_limit_list_ths', td)
        d = self._query_trade_date('daban_limit_list_d', td)
        step = self._query_trade_date('daban_limit_step', td)
        cpt = self._query_trade_date('daban_limit_cpt_list', td)
        top = self._query_trade_date('daban_top_list', td)
        inst = self._query_trade_date('daban_top_inst', td)

        step_count: dict[str, int] = {}
        if not step.empty:
            for _, r in step.iterrows():
                sym = str(r.get('symbol') or '').zfill(6)
                if sym and sym != '000nan':
                    step_count[sym] = max(step_count.get(sym, 0), self._safe_int(r.get('nums'), 0))

        d_by_symbol: dict[str, dict] = {}
        if not d.empty:
            for _, r in d.iterrows():
                sym = str(r.get('symbol') or '').zfill(6)
                if sym and sym != '000nan':
                    d_by_symbol[sym] = r.to_dict()

        rows_by_symbol: dict[str, dict[str, Any]] = {}
        if not ths.empty:
            priority = {'连板池': 1, '涨停池': 2, '炸板池': 3, '跌停池': 4}
            ths = ths.copy()
            ths['_p'] = ths.get('limit_type', '').map(lambda x: priority.get(str(x), 9)) if 'limit_type' in ths.columns else 9
            ths = ths.sort_values(['symbol', '_p'])
            for _, r in ths.iterrows():
                sym = str(r.get('symbol') or '').zfill(6)
                if not sym or sym == '000nan' or sym in rows_by_symbol:
                    continue
                lt = str(r.get('limit_type') or '')
                st = str(r.get('status') or '')
                text = ' '.join([lt, st, str(r.get('tag') or ''), str(r.get('lu_desc') or '')])
                is_down = ('跌停' in text) or ('跌' in lt)
                is_open = ('炸' in text) or ('开板' in text)
                is_up = (not is_down) and (('涨停' in text) or ('连板' in text) or ('涨' in lt) or ('连板' in lt))
                board_count = step_count.get(sym) or self._extract_board_count(st, r.get('tag'), r.get('lu_desc'), lt)
                tags = self._first_non_empty(r.get('tag'))
                sectors = self._split_tags(tags)
                latest_sector = sectors[0] if sectors else None
                dr = d_by_symbol.get(sym, {})
                rows_by_symbol[sym] = {
                    'trade_date': td,
                    'symbol': sym,
                    'ts_code': r.get('ts_code') or dr.get('ts_code'),
                    'name': self._first_non_empty(r.get('name'), dr.get('name'), sym),
                    'is_limit_up': bool(is_up),
                    'is_limit_down': bool(is_down),
                    'is_open_board': bool(is_open),
                    'limit_status': self._first_non_empty(st, lt),
                    'pool_type': lt,
                    'board_count': int(board_count or 1),
                    'first_limit_time': self._first_non_empty(r.get('first_lu_time'), dr.get('first_time')),
                    'last_limit_time': self._first_non_empty(r.get('last_lu_time'), dr.get('last_time')),
                    'open_times': self._safe_int(r.get('open_num'), self._safe_int(dr.get('open_times'), 0)),
                    'seal_amount': self._safe_float(r.get('limit_order')) or self._safe_float(r.get('limit_amount')) or self._safe_float(dr.get('fd_amount')) or self._safe_float(dr.get('limit_amount')),
                    'turnover_rate': self._safe_float(r.get('turnover_rate')) or self._safe_float(dr.get('turnover_ratio')),
                    'float_mv': self._safe_float(r.get('free_float')) or self._safe_float(dr.get('float_mv')),
                    'amount': self._safe_float(r.get('turnover')) or self._safe_float(dr.get('amount')),
                    'close': self._safe_float(r.get('price')) or self._safe_float(dr.get('close')),
                    'pct_chg': self._safe_float(r.get('pct_chg')) or self._safe_float(dr.get('pct_chg')),
                    'reason': self._first_non_empty(r.get('lu_desc')),
                    'tags': tags,
                    'latest_sector': latest_sector,
                    'ths_status': st,
                    'source_flags': 'limit_list_ths' + ('+limit_list_d' if dr else '') + ('+limit_step' if sym in step_count else ''),
                    'updated_at': now,
                }

        # Include limit_list_d rows not covered by THS.
        for sym, dr in d_by_symbol.items():
            if sym in rows_by_symbol:
                continue
            text = ' '.join([str(dr.get('limit') or ''), str(dr.get('up_stat') or '')])
            is_down = 'D' in text or '跌' in text
            is_open = '炸' in text or '开板' in text
            is_up = not is_down
            board_count = step_count.get(sym) or self._extract_board_count(dr.get('up_stat'), dr.get('limit'))
            rows_by_symbol[sym] = {
                'trade_date': td,
                'symbol': sym,
                'ts_code': dr.get('ts_code'),
                'name': self._first_non_empty(dr.get('name'), sym),
                'is_limit_up': bool(is_up),
                'is_limit_down': bool(is_down),
                'is_open_board': bool(is_open),
                'limit_status': self._first_non_empty(dr.get('up_stat'), dr.get('limit')),
                'pool_type': self._first_non_empty(dr.get('limit')),
                'board_count': int(board_count or 1),
                'first_limit_time': self._first_non_empty(dr.get('first_time')),
                'last_limit_time': self._first_non_empty(dr.get('last_time')),
                'open_times': self._safe_int(dr.get('open_times'), 0),
                'seal_amount': self._safe_float(dr.get('fd_amount')) or self._safe_float(dr.get('limit_amount')),
                'turnover_rate': self._safe_float(dr.get('turnover_ratio')),
                'float_mv': self._safe_float(dr.get('float_mv')),
                'amount': self._safe_float(dr.get('amount')),
                'close': self._safe_float(dr.get('close')),
                'pct_chg': self._safe_float(dr.get('pct_chg')),
                'reason': None,
                'tags': None,
                'latest_sector': self._first_non_empty(dr.get('industry')),
                'ths_status': None,
                'source_flags': 'limit_list_d' + ('+limit_step' if sym in step_count else ''),
                'updated_at': now,
            }

        stock_df = pd.DataFrame(list(rows_by_symbol.values()))
        if not stock_df.empty:
            stock_df = stock_df.sort_values(['board_count', 'symbol'], ascending=[False, True])
        self.repo.replace_trade_dates('fact_limit_stock_day', stock_df, [td])

        ladder_rows = []
        if not stock_df.empty:
            max_board = int(pd.to_numeric(stock_df['board_count'], errors='coerce').max() or 0)
            for bc, g in stock_df[stock_df['is_limit_up'].fillna(False)].groupby('board_count', dropna=False):
                g = g.sort_values(['latest_sector', 'symbol'], na_position='last')
                for idx, (_, r) in enumerate(g.iterrows(), start=1):
                    ladder_rows.append({
                        'trade_date': td,
                        'board_count': int(bc or 1),
                        'symbol': r.get('symbol'),
                        'ts_code': r.get('ts_code'),
                        'name': r.get('name'),
                        'reason': r.get('reason'),
                        'tags': r.get('tags'),
                        'latest_sector': r.get('latest_sector'),
                        'rank_in_step': idx,
                        'is_highest': int(bc or 1) == max_board,
                        'source_flags': r.get('source_flags'),
                        'updated_at': now,
                    })
        ladder_df = pd.DataFrame(ladder_rows)
        self.repo.replace_trade_dates('fact_limit_ladder_day', ladder_df, [td])

        sector_rows = []
        if not cpt.empty:
            for _, r in cpt.iterrows():
                sector = self._first_non_empty(r.get('name'), r.get('ts_code'))
                if not sector:
                    continue
                count = self._safe_int(r.get('up_nums'), self._safe_int(r.get('cons_nums'), self._safe_int(r.get('days'), 0)))
                pct = self._safe_float(r.get('pct_chg')) or 0.0
                sector_rows.append({
                    'trade_date': td,
                    'sector_name': sector,
                    'limit_up_count': count,
                    'stock_count': count,
                    'leader_symbol': None,
                    'leader_name': None,
                    'hot_score': float(count) * 10.0 + float(pct),
                    'source': 'limit_cpt_list',
                    'raw_rank': self._first_non_empty(r.get('hot_rank')),
                    'pct_chg': pct,
                    'updated_at': now,
                })
        elif not stock_df.empty and 'tags' in stock_df.columns:
            counter: dict[str, int] = {}
            for _, r in stock_df.iterrows():
                if not bool(r.get('is_limit_up')):
                    continue
                for tag in self._split_tags(r.get('tags')):
                    counter[tag] = counter.get(tag, 0) + 1
            for sector, count in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
                sector_rows.append({
                    'trade_date': td,
                    'sector_name': sector,
                    'limit_up_count': int(count),
                    'stock_count': int(count),
                    'hot_score': float(count) * 10.0,
                    'source': 'limit_list_ths_tag',
                    'updated_at': now,
                })
        sector_df = pd.DataFrame(sector_rows)
        self.repo.replace_trade_dates('fact_sector_heat_day', sector_df, [td])

        top_rows = []
        if not top.empty:
            for _, r in top.iterrows():
                top_rows.append({
                    'trade_date': td,
                    'symbol': str(r.get('symbol') or '').zfill(6),
                    'ts_code': r.get('ts_code'),
                    'name': r.get('name'),
                    'reason': r.get('reason'),
                    'close': self._safe_float(r.get('close')),
                    'pct_change': self._safe_float(r.get('pct_change')),
                    'turnover_rate': self._safe_float(r.get('turnover_rate')),
                    'amount': self._safe_float(r.get('amount')),
                    'buy_amount': self._safe_float(r.get('l_buy')),
                    'sell_amount': self._safe_float(r.get('l_sell')),
                    'net_buy': self._safe_float(r.get('net_amount')),
                    'amount_rate': self._safe_float(r.get('amount_rate')),
                    'source': 'top_list',
                    'updated_at': now,
                })
        top_df = pd.DataFrame(top_rows)
        self.repo.replace_trade_dates('fact_dragon_tiger_day', top_df, [td])

        seat_rows = []
        if not inst.empty:
            for _, r in inst.iterrows():
                seat_rows.append({
                    'trade_date': td,
                    'symbol': str(r.get('symbol') or '').zfill(6),
                    'ts_code': r.get('ts_code'),
                    'seat_name': r.get('exalter'),
                    'seat_type': 'institution' if '机构' in str(r.get('exalter') or '') else 'seat',
                    'side': r.get('side'),
                    'buy_amount': self._safe_float(r.get('buy')),
                    'sell_amount': self._safe_float(r.get('sell')),
                    'net_buy': self._safe_float(r.get('net_buy')),
                    'reason': r.get('reason'),
                    'source': 'top_inst',
                    'updated_at': now,
                })
        seat_df = pd.DataFrame(seat_rows)
        self.repo.replace_trade_dates('fact_dragon_tiger_seat', seat_df, [td])

        return {
            'status': 'success',
            'trade_date': td,
            'fact_limit_stock_day_rows': int(len(stock_df)),
            'fact_limit_ladder_day_rows': int(len(ladder_df)),
            'fact_sector_heat_day_rows': int(len(sector_df)),
            'fact_dragon_tiger_day_rows': int(len(top_df)),
            'fact_dragon_tiger_seat_rows': int(len(seat_df)),
        }

    def build_canonical_range(self, start_date: str, end_date: str, progress_callback: Callable[[str], None] | None = None) -> dict[str, Any]:
        dates = date_range_yyyymmdd(start_date, end_date)
        total = {
            'status': 'success',
            'start_date': normalize_trade_date(start_date),
            'end_date': normalize_trade_date(end_date),
            'days': len(dates),
            'rows': 0,
            'daily': [],
        }
        for i, td in enumerate(dates, start=1):
            if progress_callback:
                progress_callback(f'build canonical {td} ({i}/{len(dates)})')
            res = self.build_canonical_day(td)
            total['daily'].append(res)
            total['rows'] += int(res.get('fact_limit_stock_day_rows', 0))
        return total

    def _research_counts(self, trade_date: str) -> pd.DataFrame:
        td = pd.to_datetime(trade_date).normalize()
        start = (td - pd.Timedelta(days=30)).date().isoformat()
        end = td.date().isoformat()
        facts = self.repo.query_df(
            "SELECT trade_date, symbol, is_limit_up, board_count FROM fact_limit_stock_day WHERE trade_date>=? AND trade_date<=?",
            [start, end],
        )
        if facts.empty:
            return pd.DataFrame(columns=['symbol', 'recent_limit_count_5d', 'recent_limit_count_10d', 'recent_limit_count_20d', 'max_board_count_20d'])
        facts['trade_date'] = pd.to_datetime(facts['trade_date'])
        facts['is_limit_up'] = facts['is_limit_up'].fillna(False).astype(bool)
        out = []
        for sym, g in facts.groupby('symbol'):
            def cnt(days):
                start_dt = td - pd.Timedelta(days=days-1)
                return int(g[(g['trade_date'] >= start_dt) & (g['trade_date'] <= td) & (g['is_limit_up'])].shape[0])
            g20 = g[(g['trade_date'] >= td - pd.Timedelta(days=19)) & (g['trade_date'] <= td)]
            out.append({
                'symbol': str(sym).zfill(6),
                'recent_limit_count_5d': cnt(5),
                'recent_limit_count_10d': cnt(10),
                'recent_limit_count_20d': cnt(20),
                'max_board_count_20d': int(pd.to_numeric(g20['board_count'], errors='coerce').max() or 0) if not g20.empty else 0,
            })
        return pd.DataFrame(out)

    def _classify_stage(self, row: dict, existing: dict | None = None) -> tuple[str, str]:
        bc = self._safe_int(row.get('board_count'), 1)
        is_up = bool(row.get('is_limit_up'))
        is_open = bool(row.get('is_open_board'))
        is_down = bool(row.get('is_limit_down'))
        if is_down:
            return 'cooldown', 'abandon'
        if is_open and not is_up:
            return 'broken_board', 'alert'
        if bc >= 4 and is_up:
            return 'high_board', 'buy_candidate'
        if bc >= 2 and is_up:
            return 'advance_watch', 'buy_candidate'
        if is_up:
            if not existing or not existing.get('first_limit_date'):
                return 'new_limit_up', 'watch'
            return 'first_board_watch', 'watch'
        return 'cooldown', 'abandon'

    def update_research_pool_day(self, trade_date: str, build_canonical_if_missing: bool = True) -> dict[str, Any]:
        """Register limit-up stocks into the research universe.

        V4.9.1 design boundary:
        - Research pool answers: which stocks have shown strength by hitting limit-up?
        - This method only updates membership and factual limit-up statistics.
        - It does NOT judge lifecycle states such as cooldown / second-wave / buy-candidate.
          Those are produced by ``evaluate_research_pool_day`` into
          ``shortline_stock_state_snapshot``.
        - A manually excluded stock can be reactivated by a new limit-up. Only
          ``focus_level='blocked'`` is treated as a hard block.
        """
        td = self._day_iso(trade_date)
        facts = self._query_trade_date('fact_limit_stock_day', td)
        if facts.empty and build_canonical_if_missing:
            self.build_canonical_day(td)
            facts = self._query_trade_date('fact_limit_stock_day', td)
        if facts.empty:
            return {'status': 'success', 'trade_date': td, 'updated': 0, 'added': 0, 'reactivated': 0, 'events': 0, 'alerts': 0, 'message': 'no canonical facts'}

        # Only limit-up is a research-pool entry/update trigger. Broken boards,
        # limit-down and other facts remain in canonical facts, not in the pool.
        facts = facts.copy()
        if 'is_limit_up' in facts.columns:
            facts = facts[facts['is_limit_up'].fillna(False).astype(bool)]
        if facts.empty:
            return {'status': 'success', 'trade_date': td, 'updated': 0, 'added': 0, 'reactivated': 0, 'events': 0, 'alerts': 0, 'message': 'no limit-up facts'}

        existing_df = self.repo.query_df('SELECT * FROM shortline_research_pool')
        existing_map = {str(r['symbol']).zfill(6): r.to_dict() for _, r in existing_df.iterrows()} if not existing_df.empty else {}
        counts = self._research_counts(td)
        count_map = {str(r['symbol']).zfill(6): r.to_dict() for _, r in counts.iterrows()} if not counts.empty else {}
        totals = self.repo.query_df('SELECT symbol, count(*) AS limit_count_total FROM fact_limit_stock_day WHERE COALESCE(is_limit_up, false)=true GROUP BY symbol')
        total_map = {str(r['symbol']).zfill(6): self._safe_int(r.get('limit_count_total'), 0) for _, r in totals.iterrows()} if not totals.empty else {}
        now = pd.Timestamp.now().tz_localize(None)
        pool_rows: list[dict[str, Any]] = []
        event_rows: list[dict[str, Any]] = []
        alert_rows: list[dict[str, Any]] = []
        added = 0
        reactivated = 0

        def _old_focus(old: dict | None) -> str | None:
            if not old:
                return None
            focus = old.get('focus_level')
            if focus:
                return str(focus)
            status = str(old.get('research_status') or '')
            if bool(old.get('exclude_flag')) or status in {'excluded', 'long_bear'}:
                return 'excluded' if status != 'long_bear' else 'blocked'
            return 'normal'

        for _, r in facts.iterrows():
            row = r.to_dict()
            sym = str(row.get('symbol') or '').zfill(6)
            if not sym or sym == '000nan':
                continue
            old = existing_map.get(sym)
            old_focus = _old_focus(old)
            is_new = old is None
            blocked = old_focus == 'blocked'
            was_excluded_or_low = old_focus in {'excluded', 'low'} or bool(old.get('exclude_flag')) if old else False
            focus_level = old_focus or 'normal'
            manual_status = old.get('manual_status') if old else None
            manual_tags = old.get('manual_tags') if old else None
            manual_note = old.get('manual_note') if old else None
            last_reactivated_at = old.get('last_reactivated_at') if old else None
            if is_new:
                added += 1
                focus_level = 'normal'
            elif was_excluded_or_low and not blocked:
                # Market strength overrides a previous soft exclusion.
                focus_level = 'review'
                manual_status = 'reactivated_by_limit_up'
                last_reactivated_at = now
                reactivated += 1
            elif blocked:
                # Keep hard block, but still update factual history.
                focus_level = 'blocked'

            cnt = count_map.get(sym, {})
            board_count = self._safe_int(row.get('board_count'), 1)
            recent20 = self._safe_int(cnt.get('recent_limit_count_20d'), 0)
            active_score = float(board_count * 20 + recent20 * 5)
            first_limit = old.get('first_limit_date') if old else None
            if not first_limit:
                first_limit = td
            last_limit = td
            exclude_flag = focus_level == 'blocked'
            if focus_level in {'excluded'}:
                exclude_flag = True
            pool_rows.append({
                'symbol': sym,
                'name': row.get('name') or (old.get('name') if old else sym),
                'first_limit_date': first_limit,
                'last_limit_date': last_limit,
                'last_seen_date': td,
                'recent_limit_count_5d': self._safe_int(cnt.get('recent_limit_count_5d'), 0),
                'recent_limit_count_10d': self._safe_int(cnt.get('recent_limit_count_10d'), 0),
                'recent_limit_count_20d': recent20,
                'max_board_count_20d': self._safe_int(cnt.get('max_board_count_20d'), board_count),
                'latest_board_count': board_count,
                'latest_status': row.get('limit_status') or row.get('pool_type'),
                'latest_reason': row.get('reason'),
                'latest_tags': row.get('tags'),
                'latest_sector': row.get('latest_sector'),
                'limit_count_total': total_map.get(sym, recent20),
                'focus_level': focus_level,
                'manual_status': manual_status,
                'manual_tags': manual_tags,
                'manual_note': manual_note,
                # Backward-compatible display fields only. Do not treat them as
                # lifecycle model output after V4.9.1.
                'research_stage': 'limit_sample',
                'research_status': 'active' if focus_level not in {'excluded', 'blocked'} else focus_level,
                'active_score': active_score,
                'action_bias': 'alert' if focus_level in {'priority', 'review'} else ('abandon' if focus_level in {'excluded', 'blocked'} else 'watch'),
                'exclude_flag': bool(exclude_flag),
                'exclude_reason': old.get('exclude_reason') if old and focus_level == 'blocked' else None,
                'exclude_date': old.get('exclude_date') if old and focus_level == 'blocked' else None,
                'last_reactivated_at': last_reactivated_at,
                'promoted_to_observe': bool(old.get('promoted_to_observe')) if old else False,
                'observe_item_id': old.get('observe_item_id') if old else None,
                'promoted_at': old.get('promoted_at') if old else None,
                'created_at': old.get('created_at') if old and old.get('created_at') else now,
                'updated_at': now,
            })
            event_rows.append({
                'event_id': f"sl_evt_{uuid.uuid4().hex[:16]}",
                'symbol': sym,
                'trade_date': td,
                'event_type': 'limit_up_registered' if not is_new else 'limit_up_enter_pool',
                'event_desc': f"{row.get('name') or sym} 涨停入池/更新，关注级别={focus_level}".strip(),
                'source': 'canonical',
                'payload_json': json.dumps({'pool_update_only': True, 'focus_level': focus_level, 'board_count': board_count, 'reason': row.get('reason'), 'tags': row.get('tags')}, ensure_ascii=False, default=str),
                'created_at': now,
            })
            if was_excluded_or_low and not blocked:
                event_rows.append({
                    'event_id': f"sl_evt_{uuid.uuid4().hex[:16]}",
                    'symbol': sym,
                    'trade_date': td,
                    'event_type': 'reactivated_by_limit_up',
                    'event_desc': f"{row.get('name') or sym} 曾低关注/排除，今日再次涨停，转入复查".strip(),
                    'source': 'research_pool',
                    'payload_json': json.dumps({'old_focus_level': old_focus, 'new_focus_level': focus_level, 'reason': row.get('reason')}, ensure_ascii=False, default=str),
                    'created_at': now,
                })
                alert_rows.append({
                    'alert_id': f"sl_alert_{td}_{sym}_reactivated_by_limit_up",
                    'symbol': sym,
                    'trade_date': td,
                    'alert_type': 'reactivated_by_limit_up',
                    'alert_level': 'high',
                    'message': f"{sym} {row.get('name') or ''}：被排除/低关注后再次涨停，建议复查。{row.get('reason') or row.get('tags') or ''}".strip(),
                    'trigger_condition': 'focus_level in excluded/low and is_limit_up=true',
                    'is_active': True,
                    'is_triggered': False,
                    'created_at': now,
                    'triggered_at': None,
                })
        pool_df = pd.DataFrame(pool_rows)
        self.repo.upsert_research_pool(pool_df)
        event_df = pd.DataFrame(event_rows)
        self.repo.append_research_events(event_df)
        alert_df = pd.DataFrame(alert_rows)
        self.repo.upsert_alerts(alert_df)
        return {
            'status': 'success',
            'trade_date': td,
            'updated': int(len(pool_df)),
            'added': int(added),
            'reactivated': int(reactivated),
            'events': int(len(event_df)),
            'alerts': int(len(alert_df)),
            'message': 'research pool membership/facts updated; lifecycle state is produced by evaluate_research_pool_day',
        }

    def _load_bars_until(self, symbol: str, trade_date: str, lookback: int = 160) -> pd.DataFrame:
        try:
            bars = self.store.load_bars(symbol).copy()
        except Exception:
            return pd.DataFrame()
        if bars.empty or 'trade_date' not in bars.columns:
            return pd.DataFrame()
        bars['trade_date'] = pd.to_datetime(bars['trade_date']).dt.normalize()
        td = pd.to_datetime(trade_date).normalize()
        bars = bars[bars['trade_date'] <= td].sort_values('trade_date').tail(int(max(lookback, 80))).reset_index(drop=True)
        for col in ['open', 'high', 'low', 'close', 'volume', 'amount', 'pct_chg']:
            if col in bars.columns:
                bars[col] = pd.to_numeric(bars[col], errors='coerce')
        return bars

    def _research_pool_as_of(self, trade_date: str) -> pd.DataFrame:
        """Reconstruct historical membership/statistics from canonical facts.

        Current manual fields are used only when their last update is no later
        than cutoff. Earlier manual decisions cannot be reconstructed reliably
        from an overwritten row and are deliberately reported as unavailable.
        """
        td = self._day_iso(trade_date)
        facts = self.repo.query_df(
            'SELECT * FROM fact_limit_stock_day WHERE trade_date<=? AND is_limit_up=true ORDER BY trade_date, symbol',
            [td],
        )
        if facts.empty:
            return pd.DataFrame()
        facts['trade_date'] = pd.to_datetime(facts['trade_date'])
        current = self.repo.query_df('SELECT * FROM shortline_research_pool')
        current_map = {str(row['symbol']).zfill(6): row.to_dict() for _, row in current.iterrows()}
        counts = self._research_counts(td)
        count_map = {str(row['symbol']).zfill(6): row.to_dict() for _, row in counts.iterrows()}
        rows = []
        cutoff = pd.Timestamp(td) + pd.Timedelta(days=1)
        for symbol, group in facts.groupby('symbol'):
            sym = str(symbol).zfill(6)
            last = group.iloc[-1]
            old = current_map.get(sym, {})
            updated = pd.to_datetime(old.get('updated_at'), errors='coerce')
            manual_available = pd.notna(updated) and updated < cutoff
            row = dict(old) if manual_available else {}
            row.update({
                'symbol': sym, 'name': last.get('name') or sym,
                'first_limit_date': group.iloc[0]['trade_date'],
                'last_limit_date': last['trade_date'],
                'latest_board_count': self._safe_int(last.get('board_count'), 0),
                'latest_reason': last.get('reason') or last.get('tags'),
                'limit_count_total': int(len(group)),
                'focus_level': old.get('focus_level') or 'normal' if manual_available else 'normal',
                'research_stage': old.get('research_stage') or 'limit_sample' if manual_available else 'limit_sample',
                'research_status': old.get('research_status') or 'active' if manual_available else 'active',
                'manual_history_available': bool(manual_available),
                'active_score': 0.0,
                'recent_limit_count_5d': 0, 'recent_limit_count_10d': 0,
                'recent_limit_count_20d': 0, 'max_board_count_20d': 0,
            })
            row.update({k: v for k, v in count_map.get(sym, {}).items() if k != 'symbol'})
            rows.append(row)
        return pd.DataFrame(rows)

    def _evaluate_one_research_stock(self, pool_row: dict[str, Any], trade_date: str, model_name: str, model_version: str) -> dict[str, Any]:
        td = self._day_iso(trade_date)
        sym = str(pool_row.get('symbol') or '').zfill(6)
        name = pool_row.get('name') or sym
        bars = self._load_bars_until(sym, td, lookback=180)
        latest_fact = self.repo.query_df('SELECT * FROM fact_limit_stock_day WHERE symbol=? AND CAST(trade_date AS VARCHAR)=? LIMIT 1', [sym, td])
        facts = self.repo.query_df('SELECT trade_date, board_count, is_limit_up, is_open_board, latest_sector, reason, tags FROM fact_limit_stock_day WHERE symbol=? AND CAST(trade_date AS VARCHAR)<=? ORDER BY trade_date DESC LIMIT 120', [sym, td])
        now = pd.Timestamp.now().tz_localize(None)
        focus_level = str(pool_row.get('focus_level') or 'normal')
        if focus_level == 'blocked':
            return {
                'trade_date': td, 'symbol': sym, 'model_name': model_name, 'model_version': model_version,
                'state': 'blocked', 'sub_state': 'manual_blocked', 'action_bias': 'abandon',
                'trend_score': 0.0, 'capital_score': 0.0, 'sector_score': 0.0, 'catalyst_score': 0.0, 'risk_score': 100.0,
                'final_score': 0.0, 'confidence': 1.0, 'reason': '人工永久屏蔽/黑名单，模型不做交易性判断',
                'features_json': json.dumps({'focus_level': focus_level}, ensure_ascii=False, default=str), 'created_at': now,
            }
        today_up = False
        board_count = self._safe_int(pool_row.get('latest_board_count'), 0)
        today_reason = pool_row.get('latest_reason')
        if not latest_fact.empty:
            f0 = latest_fact.iloc[0].to_dict()
            today_up = bool(f0.get('is_limit_up'))
            board_count = self._safe_int(f0.get('board_count'), board_count)
            today_reason = f0.get('reason') or today_reason
        last_limit_date = pool_row.get('last_limit_date')
        days_since_limit = None
        try:
            if last_limit_date:
                days_since_limit = int((pd.to_datetime(td) - pd.to_datetime(last_limit_date)).days)
        except Exception:
            days_since_limit = None
        recent5 = self._safe_int(pool_row.get('recent_limit_count_5d'), 0)
        recent20 = self._safe_int(pool_row.get('recent_limit_count_20d'), 0)
        max_board20 = self._safe_int(pool_row.get('max_board_count_20d'), 0)
        close = ma5 = ma10 = ma20 = ma60 = None
        above_ma20 = False
        ma20_up = False
        pct20 = None
        pullback_pct = None
        vol_shrink = False
        trend_score = 30.0
        if not bars.empty and 'close' in bars.columns:
            b = bars.copy()
            b['ma5'] = b['close'].rolling(5).mean()
            b['ma10'] = b['close'].rolling(10).mean()
            b['ma20'] = b['close'].rolling(20).mean()
            b['ma60'] = b['close'].rolling(60).mean()
            last = b.iloc[-1]
            close = self._safe_float(last.get('close'))
            ma5 = self._safe_float(last.get('ma5'))
            ma10 = self._safe_float(last.get('ma10'))
            ma20 = self._safe_float(last.get('ma20'))
            ma60 = self._safe_float(last.get('ma60'))
            if close is not None and ma20 is not None:
                above_ma20 = close >= ma20
            if len(b) >= 25:
                old_ma20 = self._safe_float(b.iloc[-6].get('ma20'))
                ma20_up = bool(ma20 is not None and old_ma20 is not None and ma20 > old_ma20)
            if len(b) >= 21:
                prev20 = self._safe_float(b.iloc[-21].get('close'))
                if close is not None and prev20 and prev20 > 0:
                    pct20 = (close / prev20 - 1.0) * 100.0
            if len(b) >= 20 and close is not None:
                high20 = pd.to_numeric(b.tail(20)['high'], errors='coerce').max() if 'high' in b.columns else None
                if high20 and pd.notna(high20) and high20 > 0:
                    pullback_pct = (float(high20) / close - 1.0) * 100.0
            if len(b) >= 8 and 'volume' in b.columns:
                v5 = pd.to_numeric(b.tail(5)['volume'], errors='coerce').mean()
                v20 = pd.to_numeric(b.tail(20)['volume'], errors='coerce').mean()
                vol_shrink = bool(pd.notna(v5) and pd.notna(v20) and v20 > 0 and v5 < v20 * 0.85)
            trend_score = 45.0
            if above_ma20: trend_score += 15
            if ma20_up: trend_score += 15
            if pct20 is not None and pct20 > 0: trend_score += min(15.0, pct20 / 2.0)
            if pullback_pct is not None and 3 <= pullback_pct <= 18 and above_ma20: trend_score += 10
            if not above_ma20: trend_score -= 15
            trend_score = max(0.0, min(100.0, trend_score))
        capital_score = min(100.0, board_count * 18 + recent5 * 10 + max_board20 * 4)
        sector_score = 45.0 + min(25.0, recent20 * 5)
        catalyst_score = 55.0 if today_reason else 40.0
        risk_score = 15.0
        if not above_ma20 and not today_up:
            risk_score += 25
        if focus_level in {'low', 'excluded'}:
            risk_score += 15
        if today_up:
            if board_count >= 4:
                state, sub_state, action = 'strong_continuation', 'high_board', 'buy_candidate'
                reason = f'今日涨停且{board_count}板，高辨识度强势延续'
            elif board_count >= 2:
                state, sub_state, action = 'strong_continuation', 'advance_watch', 'buy_candidate'
                reason = f'今日涨停且{board_count}板，晋级观察'
            else:
                state, sub_state, action = 'first_board_watch', 'limit_up_today', 'watch'
                reason = '今日首板/单板涨停，进入一般观察'
        elif days_since_limit is not None and days_since_limit <= 25 and pullback_pct is not None and 3 <= pullback_pct <= 18 and above_ma20 and ma20_up:
            state, sub_state, action = 'pullback_watch', 'limit_up_after_pullback_channel', 'alert'
            reason = f'距最近涨停{days_since_limit}天，缩量/回踩区间约{pullback_pct:.1f}%，仍在MA20上方且MA20上行'
        elif days_since_limit is not None and days_since_limit <= 35 and above_ma20 and ma20_up and pct20 is not None and pct20 > 8:
            state, sub_state, action = 'second_wave_watch', 'trend_repair_after_limit_up', 'alert'
            reason = f'距最近涨停{days_since_limit}天，趋势修复并保持上行，二波观察'
        elif not above_ma20 and days_since_limit is not None and days_since_limit > 5:
            state, sub_state, action = 'trend_breakdown', 'below_ma20_after_limit_up', 'abandon' if focus_level != 'priority' else 'watch'
            reason = f'距最近涨停{days_since_limit}天，当前跌破MA20，趋势转弱'
        else:
            state, sub_state, action = 'cooldown_watch', 'no_clear_continuation', 'watch'
            reason = '近期未出现明确延续/二波结构，暂归冷却观察'
        final_score = max(0.0, min(100.0, trend_score * 0.38 + capital_score * 0.25 + sector_score * 0.20 + catalyst_score * 0.12 - risk_score * 0.15))
        if focus_level == 'review' and action == 'watch':
            action = 'alert'
            reason += '；此前低关注/排除后重新涨停，建议复查'
        features = {
            'score_kind': 'rule_score', 'confidence_kind': 'data_coverage',
            'window_unit': 'calendar_days',
            'name': name,
            'focus_level': focus_level,
            'today_up': today_up,
            'board_count': board_count,
            'days_since_limit': days_since_limit,
            'recent_limit_count_5d': recent5,
            'recent_limit_count_20d': recent20,
            'max_board_count_20d': max_board20,
            'close': close, 'ma5': ma5, 'ma10': ma10, 'ma20': ma20, 'ma60': ma60,
            'above_ma20': above_ma20, 'ma20_up': ma20_up, 'pct20': pct20,
            'pullback_pct': pullback_pct, 'vol_shrink': vol_shrink,
        }
        confidence = 0.65 + (0.15 if not bars.empty else 0.0) + (0.10 if not facts.empty else 0.0)
        return {
            'trade_date': td,
            'symbol': sym,
            'model_name': model_name,
            'model_version': model_version,
            'state': state,
            'sub_state': sub_state,
            'action_bias': action,
            'trend_score': float(trend_score),
            'capital_score': float(capital_score),
            'sector_score': float(sector_score),
            'catalyst_score': float(catalyst_score),
            'risk_score': float(risk_score),
            'final_score': float(final_score),
            'confidence': float(min(0.95, confidence)),
            'reason': reason,
            'features_json': json.dumps(features, ensure_ascii=False, default=str),
            'created_at': now,
        }

    def evaluate_research_pool_day(self, trade_date: str, lookback: int = 120, model_name: str = 'trend_lifecycle_v1', model_version: str = 'v4.9.1') -> dict[str, Any]:
        td = self._day_iso(trade_date)
        cutoff = (pd.to_datetime(td) - pd.Timedelta(days=int(lookback))).date().isoformat()
        pool = self._research_pool_as_of(td)
        if not pool.empty:
            pool = pool[pd.to_datetime(pool['last_limit_date']) >= pd.Timestamp(cutoff)]
        if pool.empty:
            return {'status': 'success', 'trade_date': td, 'model_name': model_name, 'evaluated': 0, 'alerts': 0, 'message': 'research pool empty'}
        rows: list[dict[str, Any]] = []
        alerts: list[dict[str, Any]] = []
        now = pd.Timestamp.now().tz_localize(None)
        for _, r in pool.iterrows():
            snap = self._evaluate_one_research_stock(r.to_dict(), td, model_name, model_version)
            rows.append(snap)
            if snap.get('action_bias') in {'buy_candidate', 'alert'}:
                alerts.append({
                    'alert_id': f"sl_alert_{td}_{snap['symbol']}_{model_name}_{snap['state']}",
                    'symbol': snap['symbol'],
                    'trade_date': td,
                    'alert_type': snap['state'],
                    'alert_level': 'high' if snap.get('action_bias') == 'buy_candidate' else 'normal',
                    'message': f"{snap['symbol']}：{snap['state']}，{snap.get('reason') or ''}".strip(),
                    'trigger_condition': f"model={model_name}; state={snap['state']}; action={snap.get('action_bias')}",
                    'is_active': True,
                    'is_triggered': False,
                    'created_at': now,
                    'triggered_at': None,
                })
        df = pd.DataFrame(rows)
        self.repo.upsert_state_snapshots(df)
        alert_df = pd.DataFrame(alerts)
        self.repo.upsert_alerts(alert_df)
        return {
            'status': 'success',
            'trade_date': td,
            'lookback': int(lookback),
            'model_name': model_name,
            'model_version': model_version,
            'evaluated': int(len(df)),
            'alerts': int(len(alert_df)),
            'state_counts': df['state'].value_counts().to_dict() if not df.empty and 'state' in df.columns else {},
        }

    def update_research_pool_range(self, start_date: str, end_date: str, progress_callback: Callable[[str], None] | None = None) -> dict[str, Any]:
        dates = date_range_yyyymmdd(start_date, end_date)
        out = {'status': 'success', 'start_date': normalize_trade_date(start_date), 'end_date': normalize_trade_date(end_date), 'days': len(dates), 'updated': 0, 'events': 0, 'alerts': 0, 'daily': []}
        for i, td in enumerate(dates, start=1):
            if progress_callback:
                progress_callback(f'update research pool {td} ({i}/{len(dates)})')
            res = self.update_research_pool_day(td)
            out['daily'].append(res)
            out['updated'] += int(res.get('updated', 0))
            out['events'] += int(res.get('events', 0))
            out['alerts'] += int(res.get('alerts', 0))
        return out

    def list_research_pool(
        self,
        stage: str | None = None,
        status: str | None = None,
        action_bias: str | None = None,
        active_only: bool = False,
        limit: int = 200,
        focus_level: str | None = None,
        trade_date: str | None = None,
        model_name: str = 'trend_lifecycle_v1',
    ) -> pd.DataFrame:
        # Keep old filters for compatibility, but expose V4.9.1 fields as well.
        td = self._day_iso(trade_date) if trade_date else None
        if td:
            pool = self._research_pool_as_of(td)
            if pool.empty:
                return pool
            states = self.repo.query_df(
                'SELECT * FROM shortline_stock_state_snapshot WHERE trade_date<=? AND model_name=? ORDER BY trade_date DESC, created_at DESC',
                [td, model_name],
            )
            if not states.empty:
                states = states.drop_duplicates('symbol', keep='first').rename(columns={
                    'trade_date': 'model_trade_date', 'state': 'model_state',
                    'sub_state': 'model_sub_state', 'action_bias': 'model_action_bias',
                    'final_score': 'model_score', 'confidence': 'model_confidence', 'reason': 'model_reason',
                })
                model_columns = ['symbol'] + [c for c in states.columns if c.startswith('model_')]
                pool = pool.merge(states[model_columns], on='symbol', how='left')
            for column, value in [('research_stage', stage), ('research_status', status), ('focus_level', focus_level)]:
                if value:
                    pool = pool[pool[column] == value]
            if action_bias:
                values = pool.get('model_action_bias', pd.Series(None, index=pool.index)).fillna(pool.get('action_bias', pd.Series(None, index=pool.index)))
                pool = pool[values == action_bias]
            if active_only:
                pool = pool[~pool['focus_level'].isin(['excluded', 'blocked'])]
            sort = 'model_score' if 'model_score' in pool.columns else 'last_limit_date'
            return pool.sort_values(sort, ascending=False, na_position='last').head(int(limit))
        latest_snapshot_cte = """
            SELECT s.* FROM shortline_stock_state_snapshot s
            JOIN (
                SELECT symbol, max(trade_date) AS max_trade_date
                FROM shortline_stock_state_snapshot
                WHERE (? IS NULL OR CAST(trade_date AS VARCHAR)<=?) AND model_name=?
                GROUP BY symbol
            ) m ON s.symbol=m.symbol AND s.trade_date=m.max_trade_date
            WHERE s.model_name=?
        """
        sql = f"""
            WITH latest_state AS ({latest_snapshot_cte})
            SELECT p.*,
                   ls.trade_date AS model_trade_date,
                   ls.state AS model_state,
                   ls.sub_state AS model_sub_state,
                   ls.action_bias AS model_action_bias,
                   ls.final_score AS model_score,
                   ls.confidence AS model_confidence,
                   ls.reason AS model_reason
            FROM shortline_research_pool p
            LEFT JOIN latest_state ls ON p.symbol=ls.symbol
            WHERE (? IS NULL OR p.research_stage=?)
              AND (? IS NULL OR p.research_status=?)
              AND (? IS NULL OR COALESCE(ls.action_bias, p.action_bias)=?)
              AND (? IS NULL OR p.focus_level=?)
        """
        params: list[Any] = [td, td, model_name, model_name, stage, stage, status, status, action_bias, action_bias, focus_level, focus_level]
        if active_only:
            sql += " AND COALESCE(p.focus_level, 'normal') NOT IN ('excluded','blocked') AND COALESCE(p.exclude_flag, false)=false"
        sql += " ORDER BY COALESCE(ls.final_score, p.active_score) DESC NULLS LAST, p.last_limit_date DESC NULLS LAST, p.symbol LIMIT ?"
        params.append(int(limit))
        return self.repo.query_df(sql, params)

    def get_research_stock(self, symbol: str, event_limit: int = 100, as_of_date: str | None = None) -> dict[str, Any]:
        sym = str(symbol).zfill(6)
        td = self._day_iso(as_of_date) if as_of_date else None
        pool = self._research_pool_as_of(td) if td else self.repo.query_df('SELECT * FROM shortline_research_pool WHERE symbol=?', [sym])
        if not pool.empty:
            pool = pool[pool['symbol'] == sym]
        def records(table, order):
            condition = ' AND trade_date<=?' if td else ''
            params = [sym, td, int(event_limit)] if td else [sym, int(event_limit)]
            return self.repo.query_df(f'SELECT * FROM {table} WHERE symbol=?{condition} ORDER BY {order} LIMIT ?', params)
        states = records('shortline_stock_state_snapshot', 'trade_date DESC, created_at DESC')
        events = records('shortline_research_event', 'trade_date DESC, created_at DESC')
        alerts = records('shortline_alert', 'trade_date DESC, created_at DESC')
        facts = records('fact_limit_stock_day', 'trade_date DESC')
        return {
            'symbol': sym, 'as_of_date': td,
            'pool': pool.iloc[0].to_dict() if not pool.empty else None,
            'states': states.to_dict(orient='records'),
            'latest_state': states.iloc[0].to_dict() if not states.empty else None,
            'events': events.to_dict(orient='records'), 'alerts': alerts.to_dict(orient='records'),
            'facts': facts.to_dict(orient='records'),
            'warnings': ['Historical manual marks are available only when their saved update precedes the cutoff.'] if td else [],
        }

    def mark_research(
        self,
        symbol: str,
        status: str | None = None,
        stage: str | None = None,
        reason: str = '',
        action_bias: str | None = None,
        focus_level: str | None = None,
        manual_tags: str | None = None,
        manual_note: str | None = None,
    ) -> dict[str, Any]:
        row = self.repo.mark_research_symbol(
            symbol,
            status=status,
            stage=stage,
            reason=reason,
            action_bias=action_bias,
            focus_level=focus_level,
            manual_tags=manual_tags,
            manual_note=manual_note,
        )
        now = pd.Timestamp.now().tz_localize(None)
        self.repo.append_research_events(pd.DataFrame([{
            'event_id': f"sl_evt_{uuid.uuid4().hex[:16]}",
            'symbol': str(symbol).zfill(6),
            'trade_date': now.date().isoformat(),
            'event_type': f"manual_focus_{row.get('focus_level') or status or stage or 'research'}",
            'event_desc': reason or f"manual mark: focus={row.get('focus_level')}, status={status}, stage={stage}, action={action_bias}",
            'source': 'manual',
            'payload_json': json.dumps({'focus_level': row.get('focus_level'), 'status': status, 'stage': stage, 'reason': reason, 'action_bias': action_bias, 'manual_tags': manual_tags}, ensure_ascii=False, default=str),
            'created_at': now,
        }]))
        return row

    def mark_promoted_to_observe(self, symbol: str, observe_item_id: str | None = None, reason: str = '') -> dict[str, Any]:
        sym = str(symbol).zfill(6)
        row = self.repo.mark_research_symbol(sym, status='promoted', stage='promoted', reason=reason, action_bias='hold')
        row['promoted_to_observe'] = True
        row['observe_item_id'] = observe_item_id
        row['promoted_at'] = pd.Timestamp.now().tz_localize(None)
        row['updated_at'] = row['promoted_at']
        self.repo.upsert_research_pool(pd.DataFrame([row]))
        self.repo.append_research_events(pd.DataFrame([{
            'event_id': f"sl_evt_{uuid.uuid4().hex[:16]}",
            'symbol': sym,
            'trade_date': pd.Timestamp.now().date().isoformat(),
            'event_type': 'promoted_to_observe',
            'event_desc': reason or 'promoted to observe',
            'source': 'manual',
            'payload_json': json.dumps({'observe_item_id': observe_item_id, 'reason': reason}, ensure_ascii=False),
            'created_at': pd.Timestamp.now().tz_localize(None),
        }]))
        return row



    # ------------------------------------------------------------------
    # V4.7 capital / dragon-tiger detail helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _compact_money(value: Any) -> str:
        num = LimitUpEngine._safe_float(value)
        if num is None:
            return ''
        try:
            if abs(num) >= 100000000:
                return f"{num / 100000000:.2f}亿"
            if abs(num) >= 10000:
                return f"{num / 10000:.2f}万"
            return f"{num:.0f}"
        except Exception:
            return str(value)

    @staticmethod
    def _parse_limit_time_to_hhmm(value: Any) -> int | None:
        if value is None or pd.isna(value):
            return None
        digits = ''.join(ch for ch in str(value).strip() if ch.isdigit())
        if len(digits) >= 4:
            try:
                return int(digits[:4])
            except Exception:
                return None
        return None

    @staticmethod
    def _quality_level(score: float | None) -> str:
        if score is None:
            return '缺失'
        if score >= 80:
            return '强'
        if score >= 65:
            return '较强'
        if score >= 50:
            return '中性'
        return '弱'

    def get_stock_capital_detail(self, symbol: str, end_date: str | None = None, lookback: int = 60, seat_limit: int = 80) -> dict[str, Any]:
        """Return a compact capital/dragon-tiger summary for one stock.

        This is intentionally a read-only API-oriented method.  It aggregates
        the canonical limit-up facts, dragon-tiger daily rows and seat rows into
        a structure suitable for the desktop GUI.
        """
        sym = str(symbol).zfill(6)
        as_of = self._day_iso(end_date) if end_date else None
        date_filter = "(? IS NULL OR CAST(trade_date AS VARCHAR) <= ?)"
        params: list[Any] = [sym, as_of, as_of]
        facts = self.repo.query_df(
            f"""
            SELECT * FROM fact_limit_stock_day
            WHERE symbol=? AND {date_filter}
            ORDER BY trade_date DESC
            LIMIT ?
            """,
            params + [int(lookback)],
        )
        dragon = self.repo.query_df(
            f"""
            SELECT * FROM fact_dragon_tiger_day
            WHERE symbol=? AND {date_filter}
            ORDER BY trade_date DESC
            LIMIT ?
            """,
            params + [int(lookback)],
        )
        seats = self.repo.query_df(
            f"""
            SELECT * FROM fact_dragon_tiger_seat
            WHERE symbol=? AND {date_filter}
            ORDER BY trade_date DESC, ABS(COALESCE(net_buy,0)) DESC
            LIMIT ?
            """,
            params + [int(seat_limit)],
        )
        pool = self.repo.query_df('SELECT * FROM shortline_research_pool WHERE symbol=?', [sym])
        pool_row = pool.iloc[0].to_dict() if not pool.empty else {}
        name = pool_row.get('name') or (facts.iloc[0].get('name') if not facts.empty else None) or (dragon.iloc[0].get('name') if not dragon.empty else None) or sym
        latest_fact = facts.iloc[0].to_dict() if not facts.empty else {}

        # Board quality score focuses on the most recent limit-up fact.
        board_score: float | None = None
        board_bullets: list[str] = []
        if latest_fact:
            try:
                cap = self._calc_strategy_capital_features(latest_fact)
                board_score = float(cap.get('capital_score') or 0.0)
            except Exception:
                board_score = 50.0
            open_times = self._safe_int(latest_fact.get('open_times'), 0)
            first_hhmm = self._parse_limit_time_to_hhmm(latest_fact.get('first_limit_time'))
            seal = self._safe_float(latest_fact.get('seal_amount'))
            amount = self._safe_float(latest_fact.get('amount'))
            seal_ratio = seal / amount if seal is not None and amount not in {None, 0} else None
            turnover = self._safe_float(latest_fact.get('turnover_rate'))
            board_bullets.append(
                f"最近涨停：{latest_fact.get('trade_date')}，{latest_fact.get('board_count') or ''}板，"
                f"首封={latest_fact.get('first_limit_time') or ''}，末封={latest_fact.get('last_limit_time') or ''}，炸板={latest_fact.get('open_times') or 0}"
            )
            if first_hhmm is not None:
                board_bullets.append('首封时间偏早，封板主动性较强' if first_hhmm <= 1000 else '首封时间偏晚，需观察跟风/补涨属性')
            if open_times <= 1:
                board_bullets.append('炸板次数少，封板稳定性较好')
            elif open_times <= 3:
                board_bullets.append('有炸板但仍能回封，需结合换手和板块强度判断')
            else:
                board_bullets.append('炸板次数偏多，资金分歧较大')
            if seal_ratio is not None:
                board_bullets.append(f"封单/成交额={seal_ratio:.2%}，封单={self._compact_money(seal)}，成交额={self._compact_money(amount)}")
            if turnover is not None:
                if 3 <= turnover <= 25:
                    board_bullets.append(f"换手率={turnover:.2f}%，处于较健康换手区间")
                elif turnover > 45:
                    board_bullets.append(f"换手率={turnover:.2f}%，偏高，需防高位分歧")
                else:
                    board_bullets.append(f"换手率={turnover:.2f}%，偏低或信息不足，注意一字/流动性因素")
        else:
            board_bullets.append('未找到最近涨停事实，请先构建 canonical facts。')

        # Dragon-tiger summary.
        for col in ['buy_amount', 'sell_amount', 'net_buy', 'amount', 'amount_rate']:
            if col in dragon.columns:
                dragon[col] = pd.to_numeric(dragon[col], errors='coerce')
        dragon_buy = float(dragon['buy_amount'].sum()) if 'buy_amount' in dragon.columns and not dragon.empty else 0.0
        dragon_sell = float(dragon['sell_amount'].sum()) if 'sell_amount' in dragon.columns and not dragon.empty else 0.0
        dragon_net = float(dragon['net_buy'].sum()) if 'net_buy' in dragon.columns and not dragon.empty else 0.0
        dragon_latest_date = str(dragon.iloc[0].get('trade_date')) if not dragon.empty else None
        dragon_reasons = []
        if not dragon.empty and 'reason' in dragon.columns:
            for val in dragon['reason'].dropna().astype(str).tolist():
                if val and val not in dragon_reasons:
                    dragon_reasons.append(val)
                if len(dragon_reasons) >= 5:
                    break
        dragon_bullets: list[str] = []
        if dragon.empty:
            dragon_bullets.append('未找到龙虎榜日汇总记录；可能当天未上榜或接口未同步。')
        else:
            dragon_bullets.append(
                f"近{lookback}条龙虎榜：记录={len(dragon)}，净买={self._compact_money(dragon_net)}，"
                f"买入={self._compact_money(dragon_buy)}，卖出={self._compact_money(dragon_sell)}，最近={dragon_latest_date}"
            )
            if dragon_net > 0:
                dragon_bullets.append('龙虎榜合计净买入为正，资金面加分')
            elif dragon_net < 0:
                dragon_bullets.append('龙虎榜合计净卖出，资金面需谨慎')
            if dragon_reasons:
                dragon_bullets.append('上榜原因：' + ' / '.join(dragon_reasons[:5]))

        # Seat summary and rankings.
        seat_summary: dict[str, Any] = {'records': int(len(seats)), 'institution_net_buy': 0.0, 'top_net_buy_seats': [], 'top_net_sell_seats': [], 'seat_type_stats': []}
        seat_bullets: list[str] = []
        if seats.empty:
            seat_bullets.append('未找到龙虎榜席位明细；如需要请同步 top_inst。')
        else:
            for col in ['buy_amount', 'sell_amount', 'net_buy']:
                if col in seats.columns:
                    seats[col] = pd.to_numeric(seats[col], errors='coerce')
            if 'seat_name' in seats.columns:
                seats['seat_name'] = seats['seat_name'].fillna('').astype(str)
            else:
                seats['seat_name'] = ''
            if 'seat_type' in seats.columns:
                seats['seat_type'] = seats['seat_type'].fillna('seat').astype(str)
            else:
                seats['seat_type'] = 'seat'
            # Prefer explicit net_buy; fallback to buy-sell if net is missing.
            if 'net_buy' not in seats.columns:
                seats['net_buy'] = 0.0
            if 'buy_amount' in seats.columns and 'sell_amount' in seats.columns:
                missing_net = seats['net_buy'].isna()
                seats.loc[missing_net, 'net_buy'] = seats.loc[missing_net, 'buy_amount'].fillna(0) - seats.loc[missing_net, 'sell_amount'].fillna(0)
            agg = seats.groupby(['seat_name', 'seat_type'], dropna=False).agg(
                buy_amount=('buy_amount', 'sum') if 'buy_amount' in seats.columns else ('net_buy', 'sum'),
                sell_amount=('sell_amount', 'sum') if 'sell_amount' in seats.columns else ('net_buy', 'sum'),
                net_buy=('net_buy', 'sum'),
                records=('seat_name', 'size'),
            ).reset_index()
            top_buy = agg.sort_values('net_buy', ascending=False).head(10)
            top_sell = agg.sort_values('net_buy', ascending=True).head(10)
            seat_summary['top_net_buy_seats'] = top_buy.to_dict(orient='records')
            seat_summary['top_net_sell_seats'] = top_sell.to_dict(orient='records')
            type_stats = agg.groupby('seat_type', dropna=False).agg(net_buy=('net_buy', 'sum'), buy_amount=('buy_amount', 'sum'), sell_amount=('sell_amount', 'sum'), records=('records', 'sum')).reset_index().sort_values('net_buy', ascending=False)
            seat_summary['seat_type_stats'] = type_stats.to_dict(orient='records')
            inst_mask = seats['seat_type'].str.contains('institution', case=False, na=False) | seats['seat_name'].str.contains('机构', na=False)
            inst_net = float(seats.loc[inst_mask, 'net_buy'].sum()) if inst_mask.any() else 0.0
            seat_summary['institution_net_buy'] = inst_net
            seat_bullets.append(f"席位记录={len(seats)}，机构净买={self._compact_money(inst_net)}")
            if not top_buy.empty:
                first = top_buy.iloc[0]
                seat_bullets.append(f"最强净买席位：{first.get('seat_name')}，净买={self._compact_money(first.get('net_buy'))}")
            if not top_sell.empty:
                first = top_sell.iloc[0]
                seat_bullets.append(f"最大净卖席位：{first.get('seat_name')}，净买={self._compact_money(first.get('net_buy'))}")

        # Overall score combines board quality and dragon/seat confirmation.
        score = board_score if board_score is not None else 45.0
        if dragon_net > 0:
            score += min(15.0, dragon_net / 100000000 * 5.0)
        elif dragon_net < 0:
            score -= min(20.0, abs(dragon_net) / 100000000 * 5.0)
        inst_net = float(seat_summary.get('institution_net_buy') or 0.0)
        if inst_net > 0:
            score += min(8.0, inst_net / 100000000 * 4.0)
        elif inst_net < 0:
            score -= min(10.0, abs(inst_net) / 100000000 * 4.0)
        score = round(max(0.0, min(100.0, score)), 2)
        level = self._quality_level(score)
        status = '通过' if score >= 65 else ('观察' if score >= 50 else '警惕')
        checklist = [
            {'name': '封板质量', 'status': self._quality_level(board_score), 'score': board_score, 'evidence': board_bullets[:3]},
            {'name': '龙虎榜确认', 'status': '通过' if dragon_net > 0 else ('观察' if not dragon.empty else '缺失'), 'score': None, 'evidence': dragon_bullets[:3]},
            {'name': '席位结构', 'status': '通过' if inst_net > 0 else ('观察' if not seats.empty else '缺失'), 'score': None, 'evidence': seat_bullets[:3]},
        ]
        timeline: list[dict[str, Any]] = []
        for _, r in facts.head(20).iterrows():
            timeline.append({'trade_date': r.get('trade_date'), 'type': 'limit_fact', 'title': f"{r.get('board_count') or ''}板 {r.get('limit_status') or r.get('pool_type') or ''}".strip(), 'detail': r.get('reason') or r.get('tags'), 'amount': r.get('amount'), 'net_buy': None})
        for _, r in dragon.head(20).iterrows():
            timeline.append({'trade_date': r.get('trade_date'), 'type': 'dragon_tiger', 'title': '龙虎榜', 'detail': r.get('reason'), 'amount': r.get('amount'), 'net_buy': r.get('net_buy')})
        timeline = sorted(timeline, key=lambda x: str(x.get('trade_date') or ''), reverse=True)[:30]
        return {
            'symbol': sym,
            'name': name,
            'as_of_date': as_of or (str(facts.iloc[0].get('trade_date')) if not facts.empty else None),
            'lookback': int(lookback),
            'status': status,
            'capital_score': score,
            'quality_level': level,
            'summary': {
                'latest_fact': latest_fact,
                'board_quality_score': board_score,
                'board_quality_level': self._quality_level(board_score),
                'dragon_record_count': int(len(dragon)),
                'dragon_latest_date': dragon_latest_date,
                'dragon_buy_amount_sum': dragon_buy,
                'dragon_sell_amount_sum': dragon_sell,
                'dragon_net_buy_sum': dragon_net,
                'seat_record_count': int(len(seats)),
                'institution_net_buy': inst_net,
            },
            'board_quality': {'score': board_score, 'level': self._quality_level(board_score), 'bullets': board_bullets},
            'dragon_tiger_summary': {'bullets': dragon_bullets, 'reasons': dragon_reasons},
            'seat_summary': {**seat_summary, 'bullets': seat_bullets},
            'checklist': checklist,
            'timeline': timeline,
            'facts': facts.to_dict(orient='records'),
            'dragon_tiger': dragon.to_dict(orient='records'),
            'seats': seats.to_dict(orient='records'),
        }

    # ------------------------------------------------------------------
    # V4.0 strategy lab: 1->2 signal and first backtest engine
    # ------------------------------------------------------------------
    def _load_symbol_bars_for_strategy(self, symbol: str) -> pd.DataFrame:
        sym = str(symbol).zfill(6)
        try:
            bars = self.store.load_bars(sym).copy()
        except Exception:
            return pd.DataFrame()
        if bars is None or bars.empty or 'trade_date' not in bars.columns:
            return pd.DataFrame()
        bars['trade_date'] = pd.to_datetime(bars['trade_date'], errors='coerce').dt.normalize()
        bars = bars.dropna(subset=['trade_date']).sort_values('trade_date').reset_index(drop=True)
        for col in ['open', 'high', 'low', 'close', 'pre_close', 'volume', 'amount', 'pct_chg', 'turnover_rate', 'circ_mv']:
            if col in bars.columns:
                bars[col] = pd.to_numeric(bars[col], errors='coerce')
        return bars

    def _bar_row_at_or_before(self, bars: pd.DataFrame, trade_date: str) -> tuple[pd.Series | None, int | None]:
        if bars is None or bars.empty:
            return None, None
        td = pd.to_datetime(trade_date).normalize()
        idxs = bars.index[bars['trade_date'] <= td]
        if len(idxs) == 0:
            return None, None
        idx = int(idxs[-1])
        return bars.loc[idx], idx

    def _calc_strategy_trend_features(self, symbol: str, trade_date: str) -> dict[str, Any]:
        bars = self._load_symbol_bars_for_strategy(symbol)
        row, idx = self._bar_row_at_or_before(bars, trade_date)
        if row is None or idx is None:
            return {'trend_score': 50.0, 'long_bear_flag': False, 'feature_status': 'missing_bars'}
        hist = bars.iloc[:idx + 1].copy()
        close = float(row['close']) if pd.notna(row.get('close')) else None
        amount = float(row['amount']) if 'amount' in row and pd.notna(row.get('amount')) else None
        scores: list[float] = []
        out: dict[str, Any] = {'feature_status': 'ok'}
        if close is not None and len(hist) >= 20:
            ma5 = hist['close'].tail(5).mean()
            ma10 = hist['close'].tail(10).mean()
            ma20 = hist['close'].tail(20).mean()
            high20_prev = hist['high'].iloc[:-1].tail(20).max() if len(hist) > 20 and 'high' in hist.columns else None
            pct20 = (close / float(hist['close'].iloc[-20]) - 1.0) * 100.0 if pd.notna(hist['close'].iloc[-20]) and float(hist['close'].iloc[-20]) > 0 else None
            pct60 = (close / float(hist['close'].iloc[-60]) - 1.0) * 100.0 if len(hist) >= 60 and pd.notna(hist['close'].iloc[-60]) and float(hist['close'].iloc[-60]) > 0 else None
            out.update({'close': close, 'ma5': float(ma5), 'ma10': float(ma10), 'ma20': float(ma20), 'pct20': pct20, 'pct60': pct60})
            above_ma20 = close >= float(ma20) if pd.notna(ma20) else False
            ma_bull = bool(pd.notna(ma5) and pd.notna(ma10) and pd.notna(ma20) and ma5 >= ma10 >= ma20)
            new_high20 = bool(high20_prev is not None and pd.notna(high20_prev) and close >= float(high20_prev) * 0.995)
            long_bear = bool(close < float(ma20) * 0.98 and (pct60 is not None and pct60 < -25))
            out.update({'above_ma20': above_ma20, 'ma_bull': ma_bull, 'new_high20': new_high20, 'long_bear_flag': long_bear})
            score = 45.0
            if above_ma20:
                score += 15
            if ma_bull:
                score += 20
            if new_high20:
                score += 15
            if pct20 is not None:
                if 0 <= pct20 <= 45:
                    score += 10
                elif pct20 > 80:
                    score -= 15
            if long_bear:
                score -= 30
            scores.append(score)
        else:
            out['long_bear_flag'] = False
            scores.append(50.0)
        if amount is not None and len(hist) >= 10 and 'amount' in hist.columns:
            amt_ma5 = hist['amount'].iloc[:-1].tail(5).mean() if len(hist) > 5 else None
            volume_ratio = amount / float(amt_ma5) if amt_ma5 and pd.notna(amt_ma5) and float(amt_ma5) > 0 else None
            out['amount_ratio_5d'] = volume_ratio
            if volume_ratio is not None:
                if 1.0 <= volume_ratio <= 5.0:
                    scores.append(75.0)
                elif volume_ratio > 8.0:
                    scores.append(50.0)
                else:
                    scores.append(58.0)
        trend_score = max(0.0, min(100.0, sum(scores) / len(scores))) if scores else 50.0
        out['trend_score'] = round(trend_score, 2)
        return out

    def _calc_strategy_capital_features(self, row: dict[str, Any]) -> dict[str, Any]:
        def _time_score(text: Any) -> float:
            if text is None or pd.isna(text):
                return 55.0
            s = str(text).strip().replace(':', '')
            digits = ''.join(ch for ch in s if ch.isdigit())
            if len(digits) >= 4:
                hhmm = int(digits[:4])
                if hhmm <= 935:
                    return 95.0
                if hhmm <= 1000:
                    return 85.0
                if hhmm <= 1100:
                    return 72.0
                if hhmm <= 1330:
                    return 60.0
                return 45.0
            return 55.0
        open_times = self._safe_int(row.get('open_times'), 0)
        seal_amount = pd.to_numeric(row.get('seal_amount'), errors='coerce')
        amount = pd.to_numeric(row.get('amount'), errors='coerce')
        turnover = pd.to_numeric(row.get('turnover_rate'), errors='coerce')
        first_time = row.get('first_limit_time') or row.get('first_time')
        score = _time_score(first_time)
        if open_times == 0:
            score += 10
        elif open_times <= 2:
            score += 3
        else:
            score -= min(25, open_times * 4)
        if pd.notna(seal_amount) and pd.notna(amount) and float(amount) > 0:
            ratio = float(seal_amount) / float(amount)
            if ratio > 0.15:
                score += 12
            elif ratio > 0.05:
                score += 6
            elif ratio < 0.01:
                score -= 8
        if pd.notna(turnover):
            t = float(turnover)
            if 3 <= t <= 25:
                score += 8
            elif t > 45:
                score -= 10
        score = max(0.0, min(100.0, score))
        return {'capital_score': round(score, 2), 'open_times': open_times, 'first_limit_time': first_time, 'seal_amount': float(seal_amount) if pd.notna(seal_amount) else None, 'turnover_rate': float(turnover) if pd.notna(turnover) else None}

    def _calc_strategy_sector_features(self, row: dict[str, Any], sector_heat: pd.DataFrame) -> dict[str, Any]:
        tags = self._split_tags(row.get('tags'))
        reason = str(row.get('reason') or '')
        sector = str(row.get('latest_sector') or '').strip()
        score = 45.0
        matched_sector = None
        hot_score = None
        sector_limit_count = None
        if sector and sector_heat is not None and not sector_heat.empty:
            names = sector_heat['sector_name'].astype(str).tolist() if 'sector_name' in sector_heat.columns else []
            for name in names:
                if name and (name in sector or sector in name or name in reason):
                    matched_sector = name
                    g = sector_heat[sector_heat['sector_name'].astype(str) == name].head(1)
                    if not g.empty:
                        hot_score = pd.to_numeric(g.iloc[0].get('hot_score'), errors='coerce')
                        lup = pd.to_numeric(g.iloc[0].get('limit_up_count'), errors='coerce')
                        if pd.notna(hot_score):
                            score += min(35.0, float(hot_score) * 0.35)
                        if pd.notna(lup):
                            sector_limit_count = float(lup)
                        if pd.notna(lup) and float(lup) >= 5:
                            score += 10
                    break
        if tags:
            score += min(15, len(tags) * 3)
        if reason and reason.lower() not in {'nan', 'none'}:
            score += 10
        if any(x in reason for x in ['利空', '风险', '减持', '问询']):
            score -= 20
        return {
            'sector_catalyst_score': round(max(0.0, min(100.0, score)), 2),
            'matched_sector': matched_sector,
            'sector_hot_score': float(hot_score) if hot_score is not None and pd.notna(hot_score) else None,
            'sector_limit_up_count': sector_limit_count,
        }

    def _calc_strategy_fundamental_features(self, symbol: str, trade_date: str) -> dict[str, Any]:
        out = {'fundamental_score': 75.0, 'fundamental_status': 'not_available'}
        db_path = self.paths.data_dir / 'fundamentals' / 'fundamentals.duckdb'
        if not db_path.exists():
            return out
        try:
            conn = duckdb.connect(str(db_path), read_only=True)
            try:
                df = conn.execute(
                    """
                    SELECT symbol, trade_date, quality_score, growth_score, financial_risk_score, cashflow_quality_score,
                           audit_risk_flag, audit_result, debt_to_assets
                    FROM fundamental_snapshot
                    WHERE symbol=? AND trade_date<=?
                    ORDER BY trade_date DESC
                    LIMIT 1
                    """,
                    [str(symbol).zfill(6), self._day_iso(trade_date)],
                ).df()
            finally:
                conn.close()
        except Exception as e:
            out['fundamental_status'] = f'error:{type(e).__name__}'
            return out
        if df.empty:
            return out
        r = df.iloc[0]
        quality = pd.to_numeric(r.get('quality_score'), errors='coerce')
        risk = pd.to_numeric(r.get('financial_risk_score'), errors='coerce')
        cashq = pd.to_numeric(r.get('cashflow_quality_score'), errors='coerce')
        audit_risk = bool(r.get('audit_risk_flag')) if pd.notna(r.get('audit_risk_flag')) else False
        score = 70.0
        if pd.notna(quality):
            score += (float(quality) - 0.5) * 25
        if pd.notna(cashq):
            score += (float(cashq) - 0.5) * 20
        if pd.notna(risk):
            score -= float(risk) * 25
        if audit_risk:
            score -= 35
        out.update({
            'fundamental_score': round(max(0.0, min(100.0, score)), 2),
            'fundamental_status': 'ok',
            'quality_score': float(quality) if pd.notna(quality) else None,
            'financial_risk_score': float(risk) if pd.notna(risk) else None,
            'cashflow_quality_score': float(cashq) if pd.notna(cashq) else None,
            'audit_risk_flag': audit_risk,
            'audit_result': r.get('audit_result'),
        })
        return out


    # ------------------------------------------------------------------
    # V4.1 strategy parameterization utilities
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_strategy_value(value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            low = text.lower()
            if low in {'true', 'yes', 'y', '1'}:
                return True
            if low in {'false', 'no', 'n', '0'}:
                return False
            if low in {'none', 'null', ''}:
                return None
            try:
                if re.fullmatch(r'[-+]?\d+', text):
                    return int(text)
                if re.fullmatch(r'[-+]?(\d+\.\d*|\d*\.\d+)([eE][-+]?\d+)?', text) or re.fullmatch(r'[-+]?\d+[eE][-+]?\d+', text):
                    return float(text)
            except Exception:
                return text
            return text
        return value

    @staticmethod
    def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
        out = dict(base)
        if not override:
            return out
        for k, v in override.items():
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = LimitUpEngine._deep_merge_dict(out[k], v)
            else:
                out[k] = v
        return out

    @staticmethod
    def _set_nested_param(target: dict[str, Any], dotted_key: str, value: Any) -> None:
        cur = target
        parts = str(dotted_key).split('.')
        for p in parts[:-1]:
            if p not in cur or not isinstance(cur[p], dict):
                cur[p] = {}
            cur = cur[p]
        cur[parts[-1]] = LimitUpEngine._parse_strategy_value(value)

    def default_strategy_1to2_config(self) -> dict[str, Any]:
        return {
            'name': '1to2_v1',
            'description': '首板晋级二板候选策略：四维闭环规则评分版',
            'filters': {
                'exclude_long_bear': True,
                'exclude_audit_risk': False,
                'min_fundamental_score': None,
                'min_float_mv': None,
                'max_float_mv': None,
                'max_open_times': None,
                'min_seal_amount': None,
                'min_turnover_rate': None,
                'max_turnover_rate': None,
                'min_sector_limit_count': None,
            },
            'score_weights': {
                'trend': 0.25,
                'capital': 0.30,
                'sector': 0.30,
                'fundamental': 0.15,
            },
            'thresholds': {
                'candidate': 65.0,
                'strong': 80.0,
                'weak': 50.0,
            },
            'execution': {
                'entry_mode': 'next_open',
                'exit_mode': 'next_close',
                'fee_rate': 0.0,
                'slippage_rate': 0.0,
            },
            'optimization': {
                'sort_by': 'total_return_pct',
                'top_n': 20,
                'grid': {
                    'thresholds.candidate': [55, 60, 65, 70, 75, 80],
                    'filters.max_open_times': [1, 2, 3, None],
                },
            },
        }

    def _load_strategy_config_file(self, config_path: str | None) -> dict[str, Any]:
        if not config_path:
            return {}
        path = Path(config_path)
        if not path.is_absolute():
            candidates = [Path.cwd() / path, self.paths.data_dir.parent / path, self.paths.data_dir / path]
            path = next((c for c in candidates if c.exists()), candidates[0])
        if not path.exists():
            raise FileNotFoundError(f'strategy config not found: {path}')
        text = path.read_text(encoding='utf-8')
        if path.suffix.lower() == '.json':
            data = json.loads(text)
        else:
            if yaml is None:
                raise RuntimeError('PyYAML is required to read YAML strategy configs')
            data = yaml.safe_load(text) or {}
        if not isinstance(data, dict):
            raise ValueError(f'strategy config must be a mapping: {path}')
        return data

    def _normalize_strategy_params(self, params: dict[str, Any] | str | None) -> dict[str, Any]:
        if params is None:
            return {}
        if isinstance(params, str):
            if not params.strip():
                return {}
            params = json.loads(params)
        if not isinstance(params, dict):
            raise ValueError('strategy params must be a dict or JSON object string')
        out: dict[str, Any] = {}
        for k, v in params.items():
            if '.' in str(k):
                self._set_nested_param(out, str(k), v)
            elif isinstance(v, dict):
                out[k] = self._normalize_strategy_params(v)
            else:
                out[k] = self._parse_strategy_value(v)
        return out

    def resolve_strategy_1to2_config(self, config_path: str | None = None, params: dict[str, Any] | str | None = None) -> dict[str, Any]:
        cfg = self.default_strategy_1to2_config()
        cfg = self._deep_merge_dict(cfg, self._load_strategy_config_file(config_path))
        cfg = self._deep_merge_dict(cfg, self._normalize_strategy_params(params))
        weights = cfg.get('score_weights') or {}
        total_w = sum(float(weights.get(k, 0.0) or 0.0) for k in ['trend', 'capital', 'sector', 'fundamental'])
        if total_w <= 0:
            raise ValueError('score_weights sum must be > 0')
        cfg['_weight_sum'] = total_w
        return cfg

    def _strategy_filter_reasons(self, row: dict[str, Any], trend: dict[str, Any], capital: dict[str, Any], sector: dict[str, Any], fundamental: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
        f = cfg.get('filters') or {}
        reasons: list[str] = []
        if f.get('exclude_long_bear') and trend.get('long_bear_flag'):
            reasons.append('长期弱势过滤')
        if f.get('exclude_audit_risk') and fundamental.get('audit_risk_flag'):
            reasons.append('审计风险过滤')
        min_fund = f.get('min_fundamental_score')
        if min_fund is not None and float(fundamental.get('fundamental_score') or 0.0) < float(min_fund):
            reasons.append(f'基本面分低于{min_fund}')
        max_open = f.get('max_open_times')
        if max_open is not None and int(capital.get('open_times') or 0) > int(max_open):
            reasons.append(f'炸板次数>{max_open}')
        seal = capital.get('seal_amount')
        min_seal = f.get('min_seal_amount')
        if min_seal is not None and (seal is None or float(seal) < float(min_seal)):
            reasons.append(f'封单金额低于{min_seal}')
        turnover = capital.get('turnover_rate')
        min_to = f.get('min_turnover_rate')
        max_to = f.get('max_turnover_rate')
        if min_to is not None and turnover is not None and float(turnover) < float(min_to):
            reasons.append(f'换手率低于{min_to}')
        if max_to is not None and turnover is not None and float(turnover) > float(max_to):
            reasons.append(f'换手率高于{max_to}')
        sector_lu = sector.get('sector_limit_up_count')
        min_sector = f.get('min_sector_limit_count')
        if min_sector is not None and (sector_lu is None or float(sector_lu) < float(min_sector)):
            reasons.append(f'板块涨停数低于{min_sector}')
        min_mv = f.get('min_float_mv')
        max_mv = f.get('max_float_mv')
        mv = row.get('float_mv') or row.get('circ_mv') or row.get('free_float_mv')
        mv_num = pd.to_numeric(mv, errors='coerce')
        if min_mv is not None and pd.notna(mv_num) and float(mv_num) < float(min_mv):
            reasons.append(f'流通市值低于{min_mv}')
        if max_mv is not None and pd.notna(mv_num) and float(mv_num) > float(max_mv):
            reasons.append(f'流通市值高于{max_mv}')
        return reasons

    def build_strategy_signal_1to2(self, trade_date: str, min_score: float | None = None, build_canonical_if_missing: bool = True, config_path: str | None = None, params: dict[str, Any] | str | None = None, strategy_name: str = '1to2_v1') -> dict[str, Any]:
        cfg = self.resolve_strategy_1to2_config(config_path=config_path, params=params)
        strategy_name = strategy_name or str(cfg.get('name') or '1to2_v1')
        thresholds = cfg.get('thresholds') or {}
        if min_score is None:
            min_score = float(thresholds.get('candidate', 65.0) or 65.0)
        td = self._day_iso(trade_date)
        facts = self._query_trade_date('fact_limit_stock_day', td)
        if facts.empty and build_canonical_if_missing:
            self.build_canonical_day(td)
            facts = self._query_trade_date('fact_limit_stock_day', td)
        if facts.empty:
            self.repo.upsert_strategy_signals(strategy_name, td, pd.DataFrame(), pd.DataFrame())
            return {'status': 'success', 'strategy_name': strategy_name, 'trade_date': td, 'rows': 0, 'signals': 0, 'message': 'no canonical facts'}
        # First-board candidates: today limit up, board_count <= 1.
        cand = facts[(facts.get('is_limit_up') == True) & (pd.to_numeric(facts.get('board_count'), errors='coerce').fillna(1) <= 1)].copy()
        if cand.empty:
            self.repo.upsert_strategy_signals(strategy_name, td, pd.DataFrame(), pd.DataFrame())
            return {'status': 'success', 'strategy_name': strategy_name, 'trade_date': td, 'rows': 0, 'signals': 0, 'message': 'no first-board candidates'}
        sector_heat = self._query_trade_date('fact_sector_heat_day', td)
        feature_rows: list[dict[str, Any]] = []
        signal_rows: list[dict[str, Any]] = []
        now = pd.Timestamp.now().tz_localize(None)
        for _, rr in cand.iterrows():
            row = rr.to_dict()
            sym = str(row.get('symbol') or '').zfill(6)
            if not sym or sym == '000000':
                continue
            trend = self._calc_strategy_trend_features(sym, td)
            capital = self._calc_strategy_capital_features(row)
            sector = self._calc_strategy_sector_features(row, sector_heat)
            fundamental = self._calc_strategy_fundamental_features(sym, td)
            filter_reasons = self._strategy_filter_reasons(row, trend, capital, sector, fundamental, cfg)
            if trend.get('long_bear_flag'):
                fundamental['fundamental_score'] = min(float(fundamental.get('fundamental_score') or 0), 45.0)
            weights = cfg.get('score_weights') or {}
            wsum = float(cfg.get('_weight_sum') or 1.0)
            total = (
                float(weights.get('trend', 0.0) or 0.0) * float(trend.get('trend_score') or 0) +
                float(weights.get('capital', 0.0) or 0.0) * float(capital.get('capital_score') or 0) +
                float(weights.get('sector', 0.0) or 0.0) * float(sector.get('sector_catalyst_score') or 0) +
                float(weights.get('fundamental', 0.0) or 0.0) * float(fundamental.get('fundamental_score') or 0)
            ) / wsum
            total = round(max(0.0, min(100.0, total)), 2)
            strong_th = float(thresholds.get('strong', 80.0) or 80.0)
            cand_th = float(thresholds.get('candidate', 65.0) or 65.0)
            weak_th = float(thresholds.get('weak', 50.0) or 50.0)
            hard_filtered = bool(filter_reasons)
            if hard_filtered:
                level = 'filtered'
                action = 'abandon'
            elif total >= strong_th:
                level = 'strong'
                action = 'buy_candidate'
            elif total >= cand_th:
                level = 'watch'
                action = 'watch'
            elif total >= weak_th:
                level = 'weak'
                action = 'alert'
            else:
                level = 'abandon'
                action = 'abandon'
            detail = {'config': cfg, 'filter_reasons': filter_reasons, 'trend': trend, 'capital': capital, 'sector': sector, 'fundamental': fundamental}
            reason_parts = []
            if trend.get('new_high20'):
                reason_parts.append('20日新高/突破')
            if capital.get('open_times') == 0:
                reason_parts.append('封板较稳')
            if sector.get('matched_sector'):
                reason_parts.append(f"强题材:{sector.get('matched_sector')}")
            if fundamental.get('audit_risk_flag'):
                reason_parts.append('审计风险')
            if trend.get('long_bear_flag'):
                reason_parts.append('长期弱势过滤')
            reason_parts.extend(filter_reasons)
            reason = '；'.join(dict.fromkeys([p for p in reason_parts if p])) or str(row.get('reason') or row.get('tags') or '首板候选')
            common = {
                'strategy_name': strategy_name,
                'trade_date': td,
                'symbol': sym,
                'name': row.get('name') or sym,
                'board_count': self._safe_int(row.get('board_count'), 1),
                'reason': row.get('reason'),
                'tags': row.get('tags'),
                'latest_sector': row.get('latest_sector'),
                'trend_score': float(trend.get('trend_score') or 0),
                'capital_score': float(capital.get('capital_score') or 0),
                'sector_catalyst_score': float(sector.get('sector_catalyst_score') or 0),
                'fundamental_score': float(fundamental.get('fundamental_score') or 0),
                'score_total': total,
                'signal_level': level,
                'action_bias': action,
                'feature_json': json.dumps(detail, ensure_ascii=False, default=str),
                'created_at': now,
            }
            feature_rows.append(common)
            if (not hard_filtered) and total >= float(min_score or 0.0):
                signal_rows.append({
                    'strategy_name': strategy_name,
                    'trade_date': td,
                    'symbol': sym,
                    'name': row.get('name') or sym,
                    'score_total': total,
                    'score_detail_json': json.dumps(detail, ensure_ascii=False, default=str),
                    'signal_level': level,
                    'action_bias': action,
                    'reason': reason,
                    'created_at': now,
                })
        feature_df = pd.DataFrame(feature_rows)
        signal_df = pd.DataFrame(signal_rows)
        self.repo.upsert_strategy_signals(strategy_name, td, feature_df, signal_df)
        return {
            'status': 'success',
            'strategy_name': strategy_name,
            'trade_date': td,
            'rows': int(len(feature_df)),
            'signals': int(len(signal_df)),
            'level_counts': signal_df['signal_level'].value_counts().to_dict() if not signal_df.empty else {},
            'top': signal_df.sort_values('score_total', ascending=False).head(20).to_dict(orient='records') if not signal_df.empty else [],
        }

    def list_strategy_signals(self, strategy_name: str = '1to2_v1', trade_date: str | None = None, min_score: float | None = None, signal_level: str | None = None, limit: int = 200) -> pd.DataFrame:
        sql = 'SELECT * FROM strategy_signal WHERE strategy_name=?'
        params: list[Any] = [strategy_name]
        if trade_date:
            sql += ' AND CAST(trade_date AS VARCHAR)=?'
            params.append(self._day_iso(trade_date))
        if min_score is not None:
            sql += ' AND score_total>=?'
            params.append(float(min_score))
        if signal_level:
            sql += ' AND signal_level=?'
            params.append(signal_level)
        sql += ' ORDER BY trade_date DESC, score_total DESC NULLS LAST, symbol LIMIT ?'
        params.append(int(limit))
        return self.repo.query_df(sql, params)

    def _make_strategy_label_for_signal(self, strategy_name: str, signal_date: str, symbol: str) -> dict[str, Any] | None:
        sym = str(symbol).zfill(6)
        bars = self._load_symbol_bars_for_strategy(sym)
        if bars.empty:
            return None
        td = pd.to_datetime(signal_date).normalize()
        idxs = bars.index[bars['trade_date'] == td]
        if len(idxs) == 0 or int(idxs[0]) + 1 >= len(bars):
            return None
        idx = int(idxs[0])
        cur = bars.loc[idx]
        nxt = bars.loc[idx + 1]
        rule = get_limit_rule(sym, nxt['trade_date'], name=nxt.get('name'), is_st=False)
        lup = calc_limit_up_price(nxt.get('pre_close'), rule.limit_pct)
        next_open = pd.to_numeric(nxt.get('open'), errors='coerce')
        next_high = pd.to_numeric(nxt.get('high'), errors='coerce')
        next_low = pd.to_numeric(nxt.get('low'), errors='coerce')
        next_close = pd.to_numeric(nxt.get('close'), errors='coerce')
        ret_close = (float(next_close) / float(next_open) - 1.0) * 100.0 if pd.notna(next_open) and pd.notna(next_close) and float(next_open) > 0 else None
        ret_high = (float(next_high) / float(next_open) - 1.0) * 100.0 if pd.notna(next_open) and pd.notna(next_high) and float(next_open) > 0 else None
        ret_low = (float(next_low) / float(next_open) - 1.0) * 100.0 if pd.notna(next_open) and pd.notna(next_low) and float(next_open) > 0 else None
        return {
            'strategy_name': strategy_name,
            'trade_date': td,
            'symbol': sym,
            'next_trade_date': nxt['trade_date'],
            'next_open': float(next_open) if pd.notna(next_open) else None,
            'next_high': float(next_high) if pd.notna(next_high) else None,
            'next_low': float(next_low) if pd.notna(next_low) else None,
            'next_close': float(next_close) if pd.notna(next_close) else None,
            'next_pct_chg': float(pd.to_numeric(nxt.get('pct_chg'), errors='coerce')) if pd.notna(pd.to_numeric(nxt.get('pct_chg'), errors='coerce')) else None,
            'next_is_limit_up': bool(is_limit_up_close(nxt.get('close'), lup)),
            'next_touched_limit_up': bool(touched_limit_up(nxt.get('high'), lup)),
            'next_open_to_close_ret': ret_close,
            'next_open_to_high_ret': ret_high,
            'next_open_to_low_ret': ret_low,
            'created_at': pd.Timestamp.now().tz_localize(None),
        }

    def backtest_strategy_1to2(self, start_date: str, end_date: str, min_score: float | None = None, rebuild_signals: bool = True, progress_callback: Callable[[str], None] | None = None, config_path: str | None = None, params: dict[str, Any] | str | None = None, strategy_name: str = '1to2_v1') -> dict[str, Any]:
        cfg = self.resolve_strategy_1to2_config(config_path=config_path, params=params)
        strategy_name = strategy_name or str(cfg.get('name') or '1to2_v1')
        thresholds = cfg.get('thresholds') or {}
        if min_score is None:
            min_score = float(thresholds.get('candidate', 65.0) or 65.0)
        exec_cfg = cfg.get('execution') or {}
        dates = date_range_yyyymmdd(start_date, end_date)
        all_signal_rows: list[dict[str, Any]] = []
        label_rows: list[dict[str, Any]] = []
        for i, td in enumerate(dates, start=1):
            if progress_callback:
                progress_callback(f'backtest {strategy_name} build signal {td} ({i}/{len(dates)})')
            if rebuild_signals:
                self.build_strategy_signal_1to2(td, min_score=0.0, build_canonical_if_missing=True, config_path=config_path, params=params, strategy_name=strategy_name)
            sig = self.list_strategy_signals(strategy_name=strategy_name, trade_date=td, min_score=min_score, limit=5000)
            if sig.empty:
                continue
            for _, srow in sig.iterrows():
                all_signal_rows.append(srow.to_dict())
                lab = self._make_strategy_label_for_signal(strategy_name, td, srow['symbol'])
                if lab:
                    label_rows.append(lab)
        labels = pd.DataFrame(label_rows)
        if not labels.empty:
            self.repo.upsert_strategy_labels(strategy_name, labels)
        signals = pd.DataFrame(all_signal_rows)
        trades: list[dict[str, Any]] = []
        now = pd.Timestamp.now().tz_localize(None)
        run_id = f"bt_{strategy_name}_{normalize_trade_date(start_date)}_{normalize_trade_date(end_date)}_{uuid.uuid4().hex[:8]}"
        if not signals.empty and not labels.empty:
            merged = signals.merge(labels, on=['strategy_name', 'trade_date', 'symbol'], how='inner')
            for _, r in merged.iterrows():
                entry = pd.to_numeric(r.get('next_open'), errors='coerce')
                exitp = pd.to_numeric(r.get('next_close'), errors='coerce')
                high = pd.to_numeric(r.get('next_high'), errors='coerce')
                low = pd.to_numeric(r.get('next_low'), errors='coerce')
                if pd.isna(entry) or pd.isna(exitp) or float(entry) <= 0:
                    continue
                fee_rate = float(exec_cfg.get('fee_rate', 0.0) or 0.0)
                slippage_rate = float(exec_cfg.get('slippage_rate', 0.0) or 0.0)
                ret = (float(exitp) / float(entry) - 1.0 - 2 * fee_rate - 2 * slippage_rate) * 100.0
                maxp = (float(high) / float(entry) - 1.0) * 100.0 if pd.notna(high) else ret
                dd = (float(low) / float(entry) - 1.0) * 100.0 if pd.notna(low) else min(0.0, ret)
                trades.append({
                    'run_id': run_id,
                    'strategy_name': strategy_name,
                    'signal_date': r.get('trade_date'),
                    'entry_date': r.get('next_trade_date'),
                    'exit_date': r.get('next_trade_date'),
                    'symbol': str(r.get('symbol')).zfill(6),
                    'name': r.get('name'),
                    'score_total': float(r.get('score_total')) if pd.notna(r.get('score_total')) else None,
                    'signal_level': r.get('signal_level'),
                    'entry_price': float(entry),
                    'exit_price': float(exitp),
                    'return_pct': round(ret, 4),
                    'max_drawdown_pct': round(dd, 4),
                    'max_profit_pct': round(maxp, 4),
                    'label_next_limit_up': bool(r.get('next_is_limit_up')),
                    'reason': r.get('reason'),
                    'created_at': now,
                })
        trade_df = pd.DataFrame(trades)
        if trade_df.empty:
            summary = {'total_trades': 0, 'win_rate': 0.0, 'avg_return_pct': None, 'max_drawdown_pct': None, 'hit_next_limit_up_rate': None}
        else:
            returns = pd.to_numeric(trade_df['return_pct'], errors='coerce').fillna(0.0)
            summary = {
                'total_trades': int(len(trade_df)),
                'win_rate': round(float((returns > 0).mean()), 4),
                'avg_return_pct': round(float(returns.mean()), 4),
                'median_return_pct': round(float(returns.median()), 4),
                'total_return_pct': None,
                'max_drawdown_pct': None,
                'hit_next_limit_up_rate': round(float(trade_df['label_next_limit_up'].astype(bool).mean()), 4) if 'label_next_limit_up' in trade_df.columns else None,
            }
        summary.update({'metrics_kind': 'sample_statistics', 'total_return_pct': None, 'max_drawdown_pct': None, 'warnings': ['Portfolio return and drawdown require position/cash simulation and are not calculated.']})
        run_row = {
            'run_id': run_id,
            'strategy_name': strategy_name,
            'start_date': self._day_iso(start_date),
            'end_date': self._day_iso(end_date),
            'min_score': float(min_score),
            'entry_mode': str(exec_cfg.get('entry_mode', 'next_open')),
            'exit_mode': str(exec_cfg.get('exit_mode', 'next_close')),
            'total_trades': int(summary.get('total_trades') or 0),
            'win_rate': summary.get('win_rate'),
            'avg_return_pct': summary.get('avg_return_pct'),
            'median_return_pct': summary.get('median_return_pct'),
            'total_return_pct': summary.get('total_return_pct'),
            'max_drawdown_pct': summary.get('max_drawdown_pct'),
            'hit_next_limit_up_rate': summary.get('hit_next_limit_up_rate'),
            'summary_json': json.dumps({**summary, 'config': cfg}, ensure_ascii=False, default=str),
            'created_at': now,
        }
        self.repo.insert_backtest_run(run_row, trade_df)
        return {'status': 'success', 'run_id': run_id, 'strategy_name': strategy_name, **summary, 'top_trades': trade_df.sort_values('return_pct', ascending=False).head(20).to_dict(orient='records') if not trade_df.empty else []}


    def optimize_strategy_1to2(self, start_date: str, end_date: str, config_path: str | None = None, param_grid: dict[str, Any] | str | None = None, base_params: dict[str, Any] | str | None = None, rebuild_signals: bool = True, top_n: int | None = None, sort_by: str | None = None, progress_callback: Callable[[str], None] | None = None, strategy_name: str = '1to2_v1') -> dict[str, Any]:
        import itertools
        base_cfg = self.resolve_strategy_1to2_config(config_path=config_path, params=base_params)
        opt_cfg = base_cfg.get('optimization') or {}
        if param_grid is None:
            param_grid = opt_cfg.get('grid') or {'thresholds.candidate': [55, 60, 65, 70, 75, 80]}
        if isinstance(param_grid, str):
            param_grid = json.loads(param_grid)
        if not isinstance(param_grid, dict) or not param_grid:
            raise ValueError('param_grid must be a non-empty dict')
        keys = list(param_grid.keys())
        values: list[list[Any]] = []
        for k in keys:
            v = param_grid[k]
            if not isinstance(v, list):
                v = [v]
            values.append(v)
        combos = list(itertools.product(*values))
        results: list[dict[str, Any]] = []
        for i, combo in enumerate(combos, start=1):
            combo_params: dict[str, Any] = {}
            for k, v in zip(keys, combo):
                self._set_nested_param(combo_params, k, v)
            merged_params = self._deep_merge_dict(self._normalize_strategy_params(base_params), combo_params)
            cfg = self.resolve_strategy_1to2_config(config_path=config_path, params=merged_params)
            min_score = float((cfg.get('thresholds') or {}).get('candidate', 65.0) or 65.0)
            if progress_callback:
                progress_callback(f'optimize {strategy_name} combo {i}/{len(combos)} params={combo_params}')
            bt = self.backtest_strategy_1to2(
                start_date,
                end_date,
                min_score=min_score,
                rebuild_signals=rebuild_signals,
                progress_callback=progress_callback,
                config_path=config_path,
                params=merged_params,
                strategy_name=strategy_name,
            )
            row = {k: v for k, v in bt.items() if k != 'top_trades'}
            row['params'] = combo_params
            row['params_json'] = json.dumps(combo_params, ensure_ascii=False, default=str)
            results.append(row)
        sort_key = sort_by or str(opt_cfg.get('sort_by') or 'avg_return_pct')
        if sort_key in {'total_return_pct', 'max_drawdown_pct'}:
            sort_key = 'avg_return_pct'
        def _sort_val(r: dict[str, Any]) -> float:
            val = r.get(sort_key)
            try:
                return float(val) if val is not None else float('-inf')
            except Exception:
                return float('-inf')
        results = sorted(results, key=_sort_val, reverse=True)
        n = int(top_n or opt_cfg.get('top_n') or 20)
        return {
            'status': 'success',
            'strategy_name': strategy_name,
            'start_date': self._day_iso(start_date),
            'end_date': self._day_iso(end_date),
            'total_combos': len(combos),
            'sort_by': sort_key,
            'top_n': n,
            'results': results[:n],
        }


    # ------------------------------------------------------------------
    # V4.2 strategy: 首板后回踩上升通道 pullback_channel_v1
    # ------------------------------------------------------------------
    def default_strategy_pullback_channel_config(self) -> dict[str, Any]:
        return {
            'name': 'pullback_channel_v1',
            'description': '首板后回踩、缩量企稳、重新走上升通道的二次机会策略',
            'universe': {'lookback_days': 30, 'min_days_after_limit': 2, 'max_days_after_limit': 20, 'max_recent_board_count': 1, 'exclude_today_limit_up': True},
            'filters': {'exclude_long_bear': True, 'exclude_audit_risk': False, 'min_fundamental_score': None, 'min_pullback_pct': 3.0, 'max_pullback_pct': 18.0, 'max_volume_ratio_to_limit_day': 0.75, 'require_close_above_ma20': True, 'require_ma20_slope_up': True, 'min_sector_limit_count': None},
            'score_weights': {'pullback': 0.25, 'channel': 0.30, 'strength': 0.20, 'sector': 0.15, 'fundamental': 0.10},
            'thresholds': {'candidate': 65.0, 'strong': 80.0, 'weak': 50.0},
            'execution': {'entry_mode': 'next_open', 'exit_mode': 'hold_days_close', 'hold_days': 5, 'fee_rate': 0.0, 'slippage_rate': 0.0},
            'optimization': {'sort_by': 'total_return_pct', 'top_n': 20, 'grid': {'thresholds.candidate': [55, 60, 65, 70, 75], 'filters.max_pullback_pct': [12, 15, 18, 22], 'execution.hold_days': [3, 5, 7, 10]}},
        }

    def resolve_strategy_pullback_channel_config(self, config_path: str | None = None, params: dict[str, Any] | str | None = None) -> dict[str, Any]:
        cfg = self.default_strategy_pullback_channel_config()
        cfg = self._deep_merge_dict(cfg, self._load_strategy_config_file(config_path))
        cfg = self._deep_merge_dict(cfg, self._normalize_strategy_params(params))
        weights = cfg.get('score_weights') or {}
        total_w = sum(float(weights.get(k, 0.0) or 0.0) for k in ['pullback', 'channel', 'strength', 'sector', 'fundamental'])
        if total_w <= 0:
            raise ValueError('score_weights sum must be > 0')
        cfg['_weight_sum'] = total_w
        return cfg

    def _recent_limit_facts_for_pullback(self, trade_date: str, lookback_days: int = 30) -> pd.DataFrame:
        td = pd.to_datetime(trade_date).normalize()
        start = (td - pd.Timedelta(days=int(lookback_days) * 2)).date().isoformat()
        end = td.date().isoformat()
        try:
            return self.repo.query_df("""
                SELECT * FROM fact_limit_stock_day
                WHERE CAST(trade_date AS VARCHAR) BETWEEN ? AND ? AND is_limit_up = TRUE
                ORDER BY symbol, trade_date DESC
            """, [start, end])
        except Exception:
            return pd.DataFrame()

    def _calc_pullback_channel_features(self, symbol: str, trade_date: str, limit_row: dict[str, Any]) -> dict[str, Any]:
        sym = str(symbol).zfill(6)
        bars = self._load_symbol_bars_for_strategy(sym)
        if bars.empty:
            return {'feature_status': 'missing_bars', 'eligible': False, 'filter_reasons': ['缺少K线数据']}
        td = pd.to_datetime(trade_date).normalize()
        ltd = pd.to_datetime(limit_row.get('trade_date')).normalize()
        idxs = bars.index[bars['trade_date'] == td]
        lidxs = bars.index[bars['trade_date'] == ltd]
        if len(idxs) == 0 or len(lidxs) == 0:
            return {'feature_status': 'missing_trade_date', 'eligible': False, 'filter_reasons': ['缺少交易日K线']}
        idx, lidx = int(idxs[0]), int(lidxs[0])
        if idx <= lidx:
            return {'feature_status': 'not_after_limit', 'eligible': False, 'filter_reasons': ['尚未进入首板后回踩阶段']}
        row, lim = bars.loc[idx], bars.loc[lidx]
        hist = bars.iloc[:idx + 1].copy()
        post = bars.iloc[lidx:idx + 1].copy()
        close = pd.to_numeric(row.get('close'), errors='coerce')
        low = pd.to_numeric(row.get('low'), errors='coerce')
        amount = pd.to_numeric(row.get('amount'), errors='coerce')
        lclose = pd.to_numeric(lim.get('close'), errors='coerce')
        lamount = pd.to_numeric(lim.get('amount'), errors='coerce')
        phigh = pd.to_numeric(post.get('high'), errors='coerce').max() if 'high' in post.columns else None
        if pd.isna(close) or pd.isna(lclose) or float(close) <= 0 or float(lclose) <= 0:
            return {'feature_status': 'bad_price', 'eligible': False, 'filter_reasons': ['价格字段异常']}
        days = int(idx - lidx)
        pb = (float(phigh) / float(close) - 1.0) * 100.0 if phigh is not None and pd.notna(phigh) and float(phigh) > 0 else None
        gain = (float(close) / float(lclose) - 1.0) * 100.0
        vr = float(amount) / float(lamount) if pd.notna(amount) and pd.notna(lamount) and float(lamount) > 0 else None
        ma5 = hist['close'].tail(5).mean() if len(hist) >= 5 else None
        ma10 = hist['close'].tail(10).mean() if len(hist) >= 10 else None
        ma20 = hist['close'].tail(20).mean() if len(hist) >= 20 else None
        ma20_prev = hist['close'].iloc[:-5].tail(20).mean() if len(hist) >= 25 else None
        slope = (float(ma20) / float(ma20_prev) - 1.0) * 100.0 if ma20 is not None and ma20_prev is not None and pd.notna(ma20) and pd.notna(ma20_prev) and float(ma20_prev) > 0 else None
        above5 = bool(ma5 is not None and pd.notna(ma5) and float(close) >= float(ma5))
        above10 = bool(ma10 is not None and pd.notna(ma10) and float(close) >= float(ma10))
        above20 = bool(ma20 is not None and pd.notna(ma20) and float(close) >= float(ma20))
        ma_bull = bool(ma5 is not None and ma10 is not None and ma20 is not None and pd.notna(ma5) and pd.notna(ma10) and pd.notna(ma20) and float(ma5) >= float(ma10) >= float(ma20))
        slope_up = bool(slope is not None and slope >= 0)
        higher_low = False
        if len(post) >= 4 and 'low' in post.columns and pd.notna(low):
            early_low = pd.to_numeric(post['low'].iloc[:max(2, len(post)//2)], errors='coerce').min()
            higher_low = bool(pd.notna(early_low) and float(low) >= float(early_low) * 0.995)
        pbn = float(pb) if pb is not None else 0.0
        if 5 <= pbn <= 14: pullback_score = 90.0
        elif 3 <= pbn < 5 or 14 < pbn <= 18: pullback_score = 75.0
        elif 0 < pbn < 3: pullback_score = 55.0
        elif 18 < pbn <= 25: pullback_score = 45.0
        else: pullback_score = 30.0
        if vr is not None:
            if 0.15 <= vr <= 0.65: pullback_score += 10
            elif vr > 1.0: pullback_score -= 15
        if gain < -10: pullback_score -= 15
        channel_score = 45.0 + (15 if above20 else 0) + (10 if above10 else 0) + (20 if ma_bull else 0) + (10 if slope_up else 0) + (8 if higher_low else 0) + (7 if gain >= -5 else 0)
        strength_score = 45.0 + (25 if 3 <= days <= 12 else (15 if 2 <= days <= 20 else 0)) + (10 if self._safe_int(limit_row.get('board_count'), 1) >= 2 else 0) + (10 if str(limit_row.get('reason') or '').strip() else 0) + (8 if str(limit_row.get('tags') or '').strip() else 0)
        long_bear = bool((ma20 is not None and pd.notna(ma20) and float(close) < float(ma20) * 0.96) or (slope is not None and slope < -4.0 and gain < -8.0))
        return {'feature_status': 'ok', 'eligible': True, 'limit_date': ltd.date().isoformat(), 'days_since_limit': days, 'close': float(close), 'limit_close': float(lclose), 'post_high': float(phigh) if phigh is not None and pd.notna(phigh) else None, 'pullback_pct': round(pbn, 4) if pb is not None else None, 'gain_from_limit_close_pct': round(gain, 4), 'volume_ratio_to_limit_day': round(vr, 4) if vr is not None else None, 'ma5': float(ma5) if ma5 is not None and pd.notna(ma5) else None, 'ma10': float(ma10) if ma10 is not None and pd.notna(ma10) else None, 'ma20': float(ma20) if ma20 is not None and pd.notna(ma20) else None, 'ma20_slope_pct': round(slope, 4) if slope is not None else None, 'close_above_ma5': above5, 'close_above_ma10': above10, 'close_above_ma20': above20, 'ma_bullish': ma_bull, 'ma20_slope_up': slope_up, 'higher_low': higher_low, 'long_bear_flag': long_bear, 'pullback_score': round(max(0, min(100, pullback_score)), 2), 'channel_score': round(max(0, min(100, channel_score)), 2), 'strength_score': round(max(0, min(100, strength_score)), 2)}

    def _pullback_filter_reasons(self, pb: dict[str, Any], sector: dict[str, Any], fundamental: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
        f, u = cfg.get('filters') or {}, cfg.get('universe') or {}
        reasons: list[str] = []
        if not pb.get('eligible'):
            return list(pb.get('filter_reasons') or ['不满足回踩候选'])
        days = int(pb.get('days_since_limit') or 0)
        if days < int(u.get('min_days_after_limit', 2) or 2): reasons.append('首板后时间过短')
        if days > int(u.get('max_days_after_limit', 20) or 20): reasons.append('首板后时间过长')
        p = pb.get('pullback_pct')
        if p is not None and float(p) < float(f.get('min_pullback_pct', 3.0) or 3.0): reasons.append('回踩幅度不足')
        if p is not None and float(p) > float(f.get('max_pullback_pct', 18.0) or 18.0): reasons.append('回踩过深')
        if f.get('require_close_above_ma20') and not pb.get('close_above_ma20'): reasons.append('未站上MA20')
        if f.get('require_ma20_slope_up') and not pb.get('ma20_slope_up'): reasons.append('MA20未上行')
        vr, max_vr = pb.get('volume_ratio_to_limit_day'), f.get('max_volume_ratio_to_limit_day')
        if max_vr is not None and vr is not None and float(vr) > float(max_vr): reasons.append(f'回踩量能未明显收缩>{max_vr}')
        if f.get('exclude_long_bear') and pb.get('long_bear_flag'): reasons.append('长期弱势过滤')
        if f.get('exclude_audit_risk') and fundamental.get('audit_risk_flag'): reasons.append('审计风险过滤')
        mf = f.get('min_fundamental_score')
        if mf is not None and float(fundamental.get('fundamental_score') or 0.0) < float(mf): reasons.append(f'基本面分低于{mf}')
        ms = f.get('min_sector_limit_count'); slu = sector.get('sector_limit_up_count')
        if ms is not None and (slu is None or float(slu) < float(ms)): reasons.append(f'板块涨停数低于{ms}')
        return reasons

    def build_strategy_signal_pullback_channel(self, trade_date: str, min_score: float | None = None, build_canonical_if_missing: bool = True, config_path: str | None = None, params: dict[str, Any] | str | None = None, strategy_name: str = 'pullback_channel_v1') -> dict[str, Any]:
        cfg = self.resolve_strategy_pullback_channel_config(config_path=config_path, params=params)
        strategy_name = strategy_name or str(cfg.get('name') or 'pullback_channel_v1')
        td = self._day_iso(trade_date)
        th = cfg.get('thresholds') or {}
        if min_score is None: min_score = float(th.get('candidate', 65.0) or 65.0)
        facts_today = self._query_trade_date('fact_limit_stock_day', td)
        if facts_today.empty and build_canonical_if_missing:
            try: self.build_canonical_day(td)
            except Exception: pass
            facts_today = self._query_trade_date('fact_limit_stock_day', td)
        u = cfg.get('universe') or {}
        recent = self._recent_limit_facts_for_pullback(td, int(u.get('lookback_days', 30) or 30))
        if recent.empty:
            self.repo.upsert_strategy_signals(strategy_name, td, pd.DataFrame(), pd.DataFrame())
            return {'status': 'success', 'strategy_name': strategy_name, 'trade_date': td, 'rows': 0, 'signals': 0, 'message': 'no recent limit-up facts'}
        mbc = u.get('max_recent_board_count')
        if mbc is not None and 'board_count' in recent.columns:
            recent = recent[pd.to_numeric(recent['board_count'], errors='coerce').fillna(1) <= int(mbc)]
        recent = recent.sort_values(['symbol', 'trade_date']).drop_duplicates('symbol', keep='last')
        if u.get('exclude_today_limit_up') and not facts_today.empty and 'is_limit_up' in facts_today.columns:
            today_lu = set(facts_today[facts_today['is_limit_up'] == True]['symbol'].astype(str).str.zfill(6).tolist())
            recent = recent[~recent['symbol'].astype(str).str.zfill(6).isin(today_lu)]
        sector_heat = self._query_trade_date('fact_sector_heat_day', td)
        feats, sigs = [], []
        now = pd.Timestamp.now().tz_localize(None)
        weights, wsum = cfg.get('score_weights') or {}, float(cfg.get('_weight_sum') or 1.0)
        for _, rr in recent.iterrows():
            row = rr.to_dict(); sym = str(row.get('symbol') or '').zfill(6)
            if not sym or sym == '000000': continue
            pb = self._calc_pullback_channel_features(sym, td, row)
            sector = self._calc_strategy_sector_features(row, sector_heat)
            fundamental = self._calc_strategy_fundamental_features(sym, td)
            filters = self._pullback_filter_reasons(pb, sector, fundamental, cfg)
            total = (float(weights.get('pullback', 0) or 0)*float(pb.get('pullback_score') or 0)+float(weights.get('channel', 0) or 0)*float(pb.get('channel_score') or 0)+float(weights.get('strength', 0) or 0)*float(pb.get('strength_score') or 0)+float(weights.get('sector', 0) or 0)*float(sector.get('sector_catalyst_score') or 0)+float(weights.get('fundamental', 0) or 0)*float(fundamental.get('fundamental_score') or 0))/wsum
            total = round(max(0.0, min(100.0, total)), 2)
            if filters: level, action = 'filtered', 'abandon'
            elif total >= float(th.get('strong', 80.0) or 80.0): level, action = 'strong', 'buy_candidate'
            elif total >= float(th.get('candidate', 65.0) or 65.0): level, action = 'watch', 'alert'
            elif total >= float(th.get('weak', 50.0) or 50.0): level, action = 'weak', 'watch'
            else: level, action = 'abandon', 'abandon'
            detail = {'config': cfg, 'filter_reasons': filters, 'pullback': pb, 'sector': sector, 'fundamental': fundamental, 'limit_fact': row}
            parts = []
            if pb.get('limit_date'): parts.append(f"首板日:{pb.get('limit_date')}")
            if pb.get('pullback_pct') is not None: parts.append(f"回踩{pb.get('pullback_pct')}%")
            if pb.get('ma_bullish'): parts.append('均线多头')
            elif pb.get('ma20_slope_up'): parts.append('MA20上行')
            if pb.get('volume_ratio_to_limit_day') is not None: parts.append(f"量比首板{pb.get('volume_ratio_to_limit_day')}")
            if sector.get('matched_sector'): parts.append(f"题材:{sector.get('matched_sector')}")
            parts.extend(filters)
            reason = '；'.join(dict.fromkeys([str(x) for x in parts if x])) or '首板后回踩上升通道候选'
            common = {'strategy_name': strategy_name, 'trade_date': td, 'symbol': sym, 'name': row.get('name') or sym, 'board_count': self._safe_int(row.get('board_count'), 1), 'reason': row.get('reason'), 'tags': row.get('tags'), 'latest_sector': row.get('latest_sector'), 'trend_score': float(pb.get('channel_score') or 0), 'capital_score': float(pb.get('strength_score') or 0), 'sector_catalyst_score': float(sector.get('sector_catalyst_score') or 0), 'fundamental_score': float(fundamental.get('fundamental_score') or 0), 'score_total': total, 'signal_level': level, 'action_bias': action, 'feature_json': json.dumps(detail, ensure_ascii=False, default=str), 'created_at': now}
            feats.append(common)
            if (not filters) and total >= float(min_score or 0):
                sigs.append({'strategy_name': strategy_name, 'trade_date': td, 'symbol': sym, 'name': row.get('name') or sym, 'score_total': total, 'score_detail_json': json.dumps(detail, ensure_ascii=False, default=str), 'signal_level': level, 'action_bias': action, 'reason': reason, 'created_at': now})
        fdf, sdf = pd.DataFrame(feats), pd.DataFrame(sigs)
        self.repo.upsert_strategy_signals(strategy_name, td, fdf, sdf)
        return {'status': 'success', 'strategy_name': strategy_name, 'trade_date': td, 'rows': int(len(fdf)), 'signals': int(len(sdf)), 'level_counts': sdf['signal_level'].value_counts().to_dict() if not sdf.empty else {}, 'top': sdf.sort_values('score_total', ascending=False).head(20).to_dict(orient='records') if not sdf.empty else []}

    def _make_strategy_label_with_horizon(self, strategy_name: str, signal_date: str, symbol: str, hold_days: int = 1) -> dict[str, Any] | None:
        sym = str(symbol).zfill(6); bars = self._load_symbol_bars_for_strategy(sym)
        if bars.empty: return None
        td = pd.to_datetime(signal_date).normalize(); idxs = bars.index[bars['trade_date'] == td]
        if len(idxs) == 0 or int(idxs[0]) + 1 >= len(bars): return None
        idx = int(idxs[0]); entry_idx = idx + 1; exit_idx = idx + max(1, int(hold_days))
        if exit_idx >= len(bars):
            return None
        nxt = bars.loc[entry_idx]; horizon = bars.iloc[entry_idx:exit_idx + 1]; exit_row = bars.loc[exit_idx]
        rule = get_limit_rule(sym, nxt['trade_date'], name=nxt.get('name'), is_st=False); lup = calc_limit_up_price(nxt.get('pre_close'), rule.limit_pct)
        entry = pd.to_numeric(nxt.get('open'), errors='coerce'); hhigh = pd.to_numeric(horizon.get('high'), errors='coerce').max() if 'high' in horizon.columns else pd.NA; hlow = pd.to_numeric(horizon.get('low'), errors='coerce').min() if 'low' in horizon.columns else pd.NA; exitc = pd.to_numeric(exit_row.get('close'), errors='coerce')
        return {'strategy_name': strategy_name, 'trade_date': td, 'symbol': sym, 'next_trade_date': nxt['trade_date'], 'exit_trade_date': exit_row['trade_date'], 'next_open': float(entry) if pd.notna(entry) else None, 'next_high': float(hhigh) if pd.notna(hhigh) else None, 'next_low': float(hlow) if pd.notna(hlow) else None, 'next_close': float(exitc) if pd.notna(exitc) else None, 'next_pct_chg': float(pd.to_numeric(exit_row.get('pct_chg'), errors='coerce')) if pd.notna(pd.to_numeric(exit_row.get('pct_chg'), errors='coerce')) else None, 'next_is_limit_up': bool(is_limit_up_close(nxt.get('close'), lup)), 'next_touched_limit_up': bool(touched_limit_up(horizon['high'].max() if 'high' in horizon.columns else None, lup)), 'next_open_to_close_ret': (float(exitc)/float(entry)-1)*100 if pd.notna(entry) and pd.notna(exitc) and float(entry)>0 else None, 'next_open_to_high_ret': (float(hhigh)/float(entry)-1)*100 if pd.notna(entry) and pd.notna(hhigh) and float(entry)>0 else None, 'next_open_to_low_ret': (float(hlow)/float(entry)-1)*100 if pd.notna(entry) and pd.notna(hlow) and float(entry)>0 else None, 'created_at': pd.Timestamp.now().tz_localize(None)}

    def backtest_strategy_pullback_channel(self, start_date: str, end_date: str, min_score: float | None = None, rebuild_signals: bool = True, progress_callback: Callable[[str], None] | None = None, config_path: str | None = None, params: dict[str, Any] | str | None = None, strategy_name: str = 'pullback_channel_v1') -> dict[str, Any]:
        cfg = self.resolve_strategy_pullback_channel_config(config_path=config_path, params=params); strategy_name = strategy_name or str(cfg.get('name') or 'pullback_channel_v1')
        if min_score is None: min_score = float((cfg.get('thresholds') or {}).get('candidate', 65.0) or 65.0)
        exec_cfg = cfg.get('execution') or {}; hold_days = int(exec_cfg.get('hold_days', 5) or 5)
        signals_all, labels_all = [], []
        dates = date_range_yyyymmdd(start_date, end_date)
        for i, td in enumerate(dates, start=1):
            if progress_callback: progress_callback(f'backtest {strategy_name} build signal {td} ({i}/{len(dates)})')
            if rebuild_signals: self.build_strategy_signal_pullback_channel(td, min_score=0.0, build_canonical_if_missing=True, config_path=config_path, params=params, strategy_name=strategy_name)
            sig = self.list_strategy_signals(strategy_name=strategy_name, trade_date=td, min_score=min_score, limit=5000)
            if sig.empty: continue
            for _, srow in sig.iterrows():
                signals_all.append(srow.to_dict()); lab = self._make_strategy_label_with_horizon(strategy_name, td, srow['symbol'], hold_days=hold_days)
                if lab: labels_all.append(lab)
        labels = pd.DataFrame(labels_all)
        if not labels.empty: self.repo.upsert_strategy_labels(strategy_name, labels.drop(columns=['exit_trade_date'], errors='ignore'))
        signals = pd.DataFrame(signals_all); trades = []; now = pd.Timestamp.now().tz_localize(None); run_id = f"bt_{strategy_name}_{normalize_trade_date(start_date)}_{normalize_trade_date(end_date)}_{uuid.uuid4().hex[:8]}"
        if not signals.empty and not labels.empty:
            merged = signals.merge(labels, on=['strategy_name', 'trade_date', 'symbol'], how='inner')
            for _, r in merged.iterrows():
                entry = pd.to_numeric(r.get('next_open'), errors='coerce'); exitp = pd.to_numeric(r.get('next_close'), errors='coerce'); high = pd.to_numeric(r.get('next_high'), errors='coerce'); low = pd.to_numeric(r.get('next_low'), errors='coerce')
                if pd.isna(entry) or pd.isna(exitp) or float(entry) <= 0: continue
                fee = float(exec_cfg.get('fee_rate', 0.0) or 0.0); slip = float(exec_cfg.get('slippage_rate', 0.0) or 0.0)
                ret = (float(exitp)/float(entry)-1.0-2*fee-2*slip)*100.0; maxp = (float(high)/float(entry)-1.0)*100.0 if pd.notna(high) else ret; dd = (float(low)/float(entry)-1.0)*100.0 if pd.notna(low) else min(0.0, ret)
                trades.append({'run_id': run_id, 'strategy_name': strategy_name, 'signal_date': r.get('trade_date'), 'entry_date': r.get('next_trade_date'), 'exit_date': r.get('exit_trade_date'), 'symbol': str(r.get('symbol')).zfill(6), 'name': r.get('name'), 'score_total': float(r.get('score_total')) if pd.notna(r.get('score_total')) else None, 'signal_level': r.get('signal_level'), 'entry_price': float(entry), 'exit_price': float(exitp), 'return_pct': round(ret, 4), 'max_drawdown_pct': round(dd, 4), 'max_profit_pct': round(maxp, 4), 'label_next_limit_up': bool(r.get('next_is_limit_up')), 'reason': r.get('reason'), 'created_at': now})
        trade_df = pd.DataFrame(trades)
        if trade_df.empty: summary = {'total_trades': 0, 'win_rate': 0.0, 'avg_return_pct': None, 'max_drawdown_pct': None, 'hit_next_limit_up_rate': None}
        else:
            returns = pd.to_numeric(trade_df['return_pct'], errors='coerce').fillna(0.0)
            summary = {'total_trades': int(len(trade_df)), 'win_rate': round(float((returns>0).mean()), 4), 'avg_return_pct': round(float(returns.mean()), 4), 'median_return_pct': round(float(returns.median()), 4), 'total_return_pct': None, 'max_drawdown_pct': None, 'hit_next_limit_up_rate': round(float(trade_df['label_next_limit_up'].astype(bool).mean()), 4) if 'label_next_limit_up' in trade_df.columns else None}
        summary.update({'metrics_kind': 'sample_statistics', 'total_return_pct': None, 'max_drawdown_pct': None, 'warnings': ['Portfolio return and drawdown require position/cash simulation and are not calculated.']})
        run_row = {'run_id': run_id, 'strategy_name': strategy_name, 'start_date': self._day_iso(start_date), 'end_date': self._day_iso(end_date), 'min_score': float(min_score), 'entry_mode': str(exec_cfg.get('entry_mode', 'next_open')), 'exit_mode': f"hold_{hold_days}_days_close", 'total_trades': int(summary.get('total_trades') or 0), 'win_rate': summary.get('win_rate'), 'avg_return_pct': summary.get('avg_return_pct'), 'median_return_pct': summary.get('median_return_pct'), 'total_return_pct': summary.get('total_return_pct'), 'max_drawdown_pct': summary.get('max_drawdown_pct'), 'hit_next_limit_up_rate': summary.get('hit_next_limit_up_rate'), 'summary_json': json.dumps({**summary, 'config': cfg, 'hold_days': hold_days}, ensure_ascii=False, default=str), 'created_at': now}
        self.repo.insert_backtest_run(run_row, trade_df)
        return {'status': 'success', 'run_id': run_id, 'strategy_name': strategy_name, **summary, 'top_trades': trade_df.sort_values('return_pct', ascending=False).head(20).to_dict(orient='records') if not trade_df.empty else []}

    def optimize_strategy_pullback_channel(self, start_date: str, end_date: str, config_path: str | None = None, param_grid: dict[str, Any] | str | None = None, base_params: dict[str, Any] | str | None = None, rebuild_signals: bool = True, top_n: int | None = None, sort_by: str | None = None, progress_callback: Callable[[str], None] | None = None, strategy_name: str = 'pullback_channel_v1') -> dict[str, Any]:
        import itertools
        base_cfg = self.resolve_strategy_pullback_channel_config(config_path=config_path, params=base_params); opt_cfg = base_cfg.get('optimization') or {}
        if param_grid is None: param_grid = opt_cfg.get('grid') or {'thresholds.candidate': [55, 60, 65, 70]}
        if isinstance(param_grid, str): param_grid = json.loads(param_grid)
        if not isinstance(param_grid, dict) or not param_grid: raise ValueError('param_grid must be a non-empty dict')
        keys = list(param_grid.keys()); values = [(v if isinstance(v, list) else [v]) for v in (param_grid[k] for k in keys)]; combos = list(itertools.product(*values)); results = []
        for i, combo in enumerate(combos, start=1):
            combo_params = {}
            for k, v in zip(keys, combo): self._set_nested_param(combo_params, k, v)
            merged_params = self._deep_merge_dict(self._normalize_strategy_params(base_params), combo_params); cfg = self.resolve_strategy_pullback_channel_config(config_path=config_path, params=merged_params); min_score = float((cfg.get('thresholds') or {}).get('candidate', 65.0) or 65.0)
            if progress_callback: progress_callback(f'optimize {strategy_name} combo {i}/{len(combos)} params={combo_params}')
            bt = self.backtest_strategy_pullback_channel(start_date, end_date, min_score=min_score, rebuild_signals=rebuild_signals, progress_callback=progress_callback, config_path=config_path, params=merged_params, strategy_name=strategy_name)
            row = {k: v for k, v in bt.items() if k != 'top_trades'}; row['params'] = combo_params; row['params_json'] = json.dumps(combo_params, ensure_ascii=False, default=str); results.append(row)
        sort_key = sort_by or str(opt_cfg.get('sort_by') or 'avg_return_pct')
        if sort_key in {'total_return_pct', 'max_drawdown_pct'}:
            sort_key = 'avg_return_pct'
        def _sort_val(r):
            try: return float(r.get(sort_key)) if r.get(sort_key) is not None else float('-inf')
            except Exception: return float('-inf')
        results = sorted(results, key=_sort_val, reverse=True); n = int(top_n or opt_cfg.get('top_n') or 20)
        return {'status': 'success', 'strategy_name': strategy_name, 'start_date': self._day_iso(start_date), 'end_date': self._day_iso(end_date), 'total_combos': len(combos), 'sort_by': sort_key, 'top_n': n, 'results': results[:n]}
    def list_strategy_backtest_runs(self, strategy_name: str | None = None, limit: int = 20) -> pd.DataFrame:
        sql = 'SELECT * FROM strategy_backtest_run WHERE (? IS NULL OR strategy_name=?) ORDER BY created_at DESC LIMIT ?'
        return self.repo.query_df(sql, [strategy_name, strategy_name, int(limit)])

    def get_strategy_backtest(self, run_id: str, limit: int = 200) -> dict[str, Any]:
        run = self.repo.query_df('SELECT * FROM strategy_backtest_run WHERE run_id=?', [run_id])
        trades = self.repo.query_df('SELECT * FROM strategy_backtest_trade WHERE run_id=? ORDER BY signal_date, score_total DESC NULLS LAST, symbol LIMIT ?', [run_id, int(limit)])
        return {'run': run.iloc[0].to_dict() if not run.empty else None, 'trades': trades.to_dict(orient='records')}


    def get_stock_kline_detail(self, symbol: str, end_date: str | None = None, lookback: int = 160, strategy_name: str | None = None) -> dict[str, Any]:
        """Return local daily bars with lightweight indicators and markers for GUI.

        This is a read-only API helper. It intentionally reads the local parquet
        bar store plus canonical/strategy tables and does not fetch remote data.
        """
        sym = str(symbol).zfill(6)
        bars = self.store.load_bars(sym).copy()
        if bars.empty:
            return {'symbol': sym, 'name': sym, 'bars': [], 'limit_facts': [], 'strategy_signals': [], 'summary': {}}
        bars['trade_date'] = pd.to_datetime(bars['trade_date'], errors='coerce').dt.tz_localize(None)
        bars = bars.dropna(subset=['trade_date']).sort_values('trade_date').drop_duplicates('trade_date', keep='last').reset_index(drop=True)
        if end_date:
            ed = pd.to_datetime(end_date).normalize()
            bars = bars[bars['trade_date'] <= ed]
        if bars.empty:
            return {'symbol': sym, 'name': sym, 'bars': [], 'limit_facts': [], 'strategy_signals': [], 'summary': {}}
        for col in ['open', 'high', 'low', 'close', 'pre_close', 'pct_chg', 'volume', 'amount', 'turnover_rate']:
            if col in bars.columns:
                bars[col] = pd.to_numeric(bars[col], errors='coerce')
        if 'pre_close' not in bars.columns or bars['pre_close'].isna().all():
            bars['pre_close'] = bars['close'].shift(1)
        if 'pct_chg' not in bars.columns or bars['pct_chg'].isna().all():
            bars['pct_chg'] = (bars['close'] / bars['pre_close'] - 1.0) * 100.0
        for n in [5, 10, 20, 60]:
            bars[f'ma{n}'] = bars['close'].rolling(n, min_periods=1).mean()
        if 'volume' in bars.columns:
            bars['vol_ma5'] = bars['volume'].rolling(5, min_periods=1).mean()
        else:
            bars['volume'] = pd.NA
            bars['vol_ma5'] = pd.NA
        limit_close_flags = []
        limit_touch_flags = []
        for _, r in bars.iterrows():
            try:
                rule = get_limit_rule(sym, r['trade_date'], name=r.get('name'), is_st=False)
                lup = calc_limit_up_price(r.get('pre_close'), rule.limit_pct)
                limit_close_flags.append(bool(is_limit_up_close(r.get('close'), lup)))
                limit_touch_flags.append(bool(touched_limit_up(r.get('high'), lup)))
            except Exception:
                limit_close_flags.append(False)
                limit_touch_flags.append(False)
        bars['is_limit_up_close'] = limit_close_flags
        bars['touched_limit_up'] = limit_touch_flags
        full = bars.copy()
        bars = bars.tail(max(20, int(lookback or 160))).copy()
        start_iso = bars['trade_date'].min().date().isoformat()
        end_iso = bars['trade_date'].max().date().isoformat()
        name = str(bars['name'].dropna().iloc[-1]) if 'name' in bars.columns and not bars['name'].dropna().empty else sym
        facts = self.repo.query_df(
            'SELECT trade_date, symbol, name, board_count, limit_status, pool_type, first_limit_time, last_limit_time, open_times, seal_amount, turnover_rate, amount, close, pct_chg, reason, tags, latest_sector '
            'FROM fact_limit_stock_day WHERE symbol=? AND CAST(trade_date AS VARCHAR)>=? AND CAST(trade_date AS VARCHAR)<=? ORDER BY trade_date',
            [sym, start_iso, end_iso],
        )
        sig_sql = 'SELECT strategy_name, trade_date, symbol, name, score_total, signal_level, action_bias, reason FROM strategy_signal WHERE symbol=? AND CAST(trade_date AS VARCHAR)>=? AND CAST(trade_date AS VARCHAR)<=?'
        params: list[Any] = [sym, start_iso, end_iso]
        if strategy_name:
            sig_sql += ' AND strategy_name=?'
            params.append(strategy_name)
        sig_sql += ' ORDER BY trade_date, score_total DESC NULLS LAST'
        signals = self.repo.query_df(sig_sql, params)
        recent = full.tail(60).copy()
        latest = full.iloc[-1]
        close = float(latest['close']) if pd.notna(latest.get('close')) else None
        ma20 = float(latest['ma20']) if pd.notna(latest.get('ma20')) else None
        ma60 = float(latest['ma60']) if pd.notna(latest.get('ma60')) else None
        high20 = float(recent.tail(20)['high'].max()) if 'high' in recent.columns and not recent.tail(20).empty else None
        low20 = float(recent.tail(20)['low'].min()) if 'low' in recent.columns and not recent.tail(20).empty else None
        pct20 = None
        pct60 = None
        try:
            if len(full) >= 21 and pd.notna(full.iloc[-21].get('close')):
                pct20 = (float(latest['close']) / float(full.iloc[-21]['close']) - 1.0) * 100.0
            if len(full) >= 61 and pd.notna(full.iloc[-61].get('close')):
                pct60 = (float(latest['close']) / float(full.iloc[-61]['close']) - 1.0) * 100.0
        except Exception:
            pass
        ma20_slope_5 = None
        try:
            if len(full) >= 6:
                ma20_slope_5 = float(latest['ma20']) - float(full.iloc[-6]['ma20'])
        except Exception:
            pass
        summary = {
            'trade_date': latest['trade_date'],
            'close': close,
            'pct_chg': float(latest['pct_chg']) if pd.notna(latest.get('pct_chg')) else None,
            'ma20': ma20,
            'ma60': ma60,
            'close_above_ma20': bool(close is not None and ma20 is not None and close >= ma20),
            'ma20_slope_5': ma20_slope_5,
            'ma20_slope_up': bool(ma20_slope_5 is not None and ma20_slope_5 > 0),
            'high20': high20,
            'low20': low20,
            'pct20': pct20,
            'pct60': pct60,
            'limit_up_count_20': int(full.tail(20)['is_limit_up_close'].sum()) if 'is_limit_up_close' in full.columns else 0,
            'limit_up_count_60': int(full.tail(60)['is_limit_up_close'].sum()) if 'is_limit_up_close' in full.columns else 0,
        }
        keep_cols = ['trade_date','symbol','name','open','high','low','close','pre_close','pct_chg','volume','amount','turnover_rate','ma5','ma10','ma20','ma60','vol_ma5','is_limit_up_close','touched_limit_up']
        for c in keep_cols:
            if c not in bars.columns:
                bars[c] = pd.NA
        return {
            'symbol': sym,
            'name': name,
            'start_date': start_iso,
            'end_date': end_iso,
            'bars': bars[keep_cols].to_dict(orient='records'),
            'limit_facts': facts.to_dict(orient='records'),
            'strategy_signals': signals.to_dict(orient='records'),
            'summary': summary,
        }


    def get_market_brief(self, trade_date: str, top_n: int = 12) -> dict[str, Any]:
        """Return a compact daily market/shortline brief for the desktop dashboard."""
        td = str(trade_date)
        top_n = max(1, int(top_n or 12))
        stock = self.repo.query_df(
            "SELECT * FROM fact_limit_stock_day WHERE CAST(trade_date AS VARCHAR)=?",
            [td],
        )
        sectors = self.repo.query_df(
            "SELECT * FROM fact_sector_heat_day WHERE CAST(trade_date AS VARCHAR)=? ORDER BY COALESCE(hot_score, 0) DESC, COALESCE(limit_up_count, 0) DESC LIMIT ?",
            [td, top_n],
        )
        ladder = self.repo.query_df(
            "SELECT board_count, count(*) AS n FROM fact_limit_ladder_day WHERE CAST(trade_date AS VARCHAR)=? GROUP BY board_count ORDER BY board_count DESC",
            [td],
        )
        signals = self.repo.query_df(
            "SELECT strategy_name, count(*) AS n, max(score_total) AS max_score FROM strategy_signal WHERE CAST(trade_date AS VARCHAR)=? GROUP BY strategy_name ORDER BY strategy_name",
            [td],
        )
        stage_counts = self.repo.query_df(
            "SELECT research_stage, count(*) AS n FROM shortline_research_pool WHERE last_seen_date IS NOT NULL AND CAST(last_seen_date AS VARCHAR)<=? AND COALESCE(exclude_flag, FALSE)=FALSE GROUP BY research_stage ORDER BY n DESC",
            [td],
        )
        action_counts = self.repo.query_df(
            "SELECT action_bias, count(*) AS n FROM shortline_research_pool WHERE last_seen_date IS NOT NULL AND CAST(last_seen_date AS VARCHAR)<=? AND COALESCE(exclude_flag, FALSE)=FALSE GROUP BY action_bias ORDER BY n DESC",
            [td],
        )
        limit_up_count = 0
        limit_down_count = 0
        open_board_count = 0
        highest_board = 0
        first_board_count = 0
        second_board_count = 0
        high_board_symbols: list[dict[str, Any]] = []
        if not stock.empty:
            limit_up_count = int(stock.get('is_limit_up', pd.Series(dtype=bool)).fillna(False).sum()) if 'is_limit_up' in stock.columns else 0
            limit_down_count = int(stock.get('is_limit_down', pd.Series(dtype=bool)).fillna(False).sum()) if 'is_limit_down' in stock.columns else 0
            open_board_count = int(stock.get('is_open_board', pd.Series(dtype=bool)).fillna(False).sum()) if 'is_open_board' in stock.columns else 0
            if 'board_count' in stock.columns:
                highest_board = int(pd.to_numeric(stock['board_count'], errors='coerce').fillna(0).max())
                first_board_count = int((pd.to_numeric(stock['board_count'], errors='coerce').fillna(0) == 1).sum())
                second_board_count = int((pd.to_numeric(stock['board_count'], errors='coerce').fillna(0) == 2).sum())
                high_board_symbols = stock.sort_values(['board_count', 'amount'], ascending=[False, False]).head(8).to_dict(orient='records')
        return {
            'trade_date': td,
            'summary': {
                'limit_up_count': limit_up_count,
                'limit_down_count': limit_down_count,
                'open_board_count': open_board_count,
                'highest_board': highest_board,
                'first_board_count': first_board_count,
                'second_board_count': second_board_count,
                'stock_rows': int(len(stock)),
                'sector_rows': int(len(sectors)),
            },
            'top_sectors': sectors.to_dict(orient='records'),
            'ladder_counts': ladder.to_dict(orient='records'),
            'strategy_counts': signals.to_dict(orient='records'),
            'stage_counts': stage_counts.to_dict(orient='records'),
            'action_counts': action_counts.to_dict(orient='records'),
            'high_board_symbols': high_board_symbols,
        }

    def get_sector_heat(self, trade_date: str, lookback: int = 20, limit: int = 80) -> dict[str, Any]:
        """Return sector heat ranking and short history for the selected trade date."""
        td = str(trade_date)
        lookback = max(2, int(lookback or 20))
        limit = max(1, int(limit or 80))
        latest = self.repo.query_df(
            "SELECT * FROM fact_sector_heat_day WHERE CAST(trade_date AS VARCHAR)=? ORDER BY COALESCE(hot_score, 0) DESC, COALESCE(limit_up_count, 0) DESC LIMIT ?",
            [td, limit],
        )
        names = [str(x) for x in latest['sector_name'].dropna().tolist()] if not latest.empty and 'sector_name' in latest.columns else []
        if not names:
            return {'trade_date': td, 'items': [], 'history': {}}
        placeholders = ', '.join(['?'] * len(names))
        hist = self.repo.query_df(
            f"""
            SELECT * FROM fact_sector_heat_day
            WHERE sector_name IN ({placeholders}) AND CAST(trade_date AS VARCHAR)<=?
            ORDER BY sector_name, trade_date DESC
            """,
            [*names, td],
        )
        items: list[dict[str, Any]] = []
        history: dict[str, list[dict[str, Any]]] = {}
        for name in names:
            h = hist[hist['sector_name'].astype(str) == name].head(lookback).copy() if not hist.empty else pd.DataFrame()
            records = h.to_dict(orient='records') if not h.empty else []
            history[name] = records
            latest_row = latest[latest['sector_name'].astype(str) == name].iloc[0].to_dict()
            counts = [self._safe_int(r.get('limit_up_count'), 0) for r in records]
            scores = [self._safe_float(r.get('hot_score')) or 0.0 for r in records]
            count_change = (counts[0] - counts[1]) if len(counts) >= 2 else None
            score_change = (scores[0] - scores[1]) if len(scores) >= 2 else None
            days_present = len([c for c in counts if c and c > 0])
            latest_row.update({
                'count_change': count_change,
                'score_change': score_change,
                'days_present': days_present,
                'history_points': len(records),
                'trend_label': '增强' if (count_change is not None and count_change > 0) else ('减弱' if (count_change is not None and count_change < 0) else '持平'),
            })
            items.append(latest_row)
        return {'trade_date': td, 'lookback': lookback, 'items': items, 'history': history}

    def get_sector_stocks(self, sector_name: str, trade_date: str | None = None, lookback: int = 20, limit: int = 200) -> dict[str, Any]:
        """List recent limit-up stocks associated with a sector/theme name."""
        sector = str(sector_name or '').strip()
        if not sector:
            return {'sector_name': '', 'items': []}
        lookback = max(1, int(lookback or 20))
        limit = max(1, int(limit or 200))
        params: list[Any] = [sector, f'%{sector}%', f'%{sector}%']
        date_sql = ''
        if trade_date:
            date_sql = ' AND CAST(trade_date AS VARCHAR)<=?'
            params.append(str(trade_date))
        params.append(limit)
        df = self.repo.query_df(
            f"""
            SELECT * FROM fact_limit_stock_day
            WHERE (latest_sector=? OR COALESCE(tags, '') LIKE ? OR COALESCE(reason, '') LIKE ?)
            {date_sql}
            ORDER BY trade_date DESC, COALESCE(board_count, 0) DESC, COALESCE(amount, 0) DESC
            LIMIT ?
            """,
            params,
        )
        # Keep a compact pool snapshot for action/stage context.
        if df.empty:
            return {'sector_name': sector, 'trade_date': trade_date, 'items': []}
        symbols = [str(x).zfill(6) for x in df['symbol'].dropna().astype(str).unique().tolist()]
        pool_map: dict[str, dict[str, Any]] = {}
        if symbols:
            placeholders = ', '.join(['?'] * len(symbols))
            pool = self.repo.query_df(
                f"SELECT symbol, research_stage, action_bias, active_score, research_status, promoted_to_observe FROM shortline_research_pool WHERE symbol IN ({placeholders})",
                symbols,
            )
            if not pool.empty:
                pool_map = {str(r['symbol']).zfill(6): r.to_dict() for _, r in pool.iterrows()}
        rows = []
        for _, r in df.head(limit).iterrows():
            item = r.to_dict()
            item.update(pool_map.get(str(item.get('symbol') or '').zfill(6), {}))
            rows.append(item)
        return {'sector_name': sector, 'trade_date': trade_date, 'lookback': lookback, 'items': rows}

    def get_status(self) -> dict[str, Any]:
        ev = self.repo.query_df('SELECT count(*) AS n, max(trade_date) AS latest FROM fact_limit_event_daily')
        lb = self.repo.query_df('SELECT count(*) AS n, max(trade_date) AS latest FROM fact_label_next_day')
        dec = self.repo.query_df('SELECT count(*) AS n, max(trade_date) AS latest FROM screening_decision')
        notes = self.repo.query_df('SELECT count(*) AS n, max(trade_date) AS latest FROM note_research')
        evd = self.repo.query_df('SELECT count(*) AS n, max(trade_date) AS latest FROM screening_eval_daily')
        theme = self.repo.query_df('SELECT count(*) AS n, max(trade_date) AS latest FROM theme_mapping')
        daban = self.repo.query_df(
            "SELECT 'limit_list_d' AS table_name, count(*) AS n, max(trade_date) AS latest FROM daban_limit_list_d UNION ALL "
            "SELECT 'limit_list_ths', count(*) AS n, max(trade_date) AS latest FROM daban_limit_list_ths UNION ALL "
            "SELECT 'limit_step', count(*) AS n, max(trade_date) AS latest FROM daban_limit_step UNION ALL "
            "SELECT 'limit_cpt_list', count(*) AS n, max(trade_date) AS latest FROM daban_limit_cpt_list UNION ALL "
            "SELECT 'top_list', count(*) AS n, max(trade_date) AS latest FROM daban_top_list UNION ALL "
            "SELECT 'top_inst', count(*) AS n, max(trade_date) AS latest FROM daban_top_inst"
        )
        daban_status = {str(r['table_name']): {'rows': int(r['n']), 'latest': str(r['latest']) if pd.notna(r['latest']) else None} for _, r in daban.iterrows()}
        canonical = self.repo.query_df("SELECT 'fact_limit_stock_day' AS table_name, count(*) AS n, max(trade_date) AS latest FROM fact_limit_stock_day UNION ALL SELECT 'fact_sector_heat_day', count(*) AS n, max(trade_date) AS latest FROM fact_sector_heat_day UNION ALL SELECT 'shortline_research_pool', count(*) AS n, max(last_seen_date) AS latest FROM shortline_research_pool UNION ALL SELECT 'shortline_alert', count(*) AS n, max(trade_date) AS latest FROM shortline_alert")
        canonical_status = {str(r['table_name']): {'rows': int(r['n']), 'latest': str(r['latest']) if pd.notna(r['latest']) else None} for _, r in canonical.iterrows()}
        return {
            'fact_limit_event_daily_rows': int(ev.iloc[0]['n']) if not ev.empty else 0,
            'fact_limit_event_daily_latest': str(ev.iloc[0]['latest']) if not ev.empty and pd.notna(ev.iloc[0]['latest']) else None,
            'fact_label_next_day_rows': int(lb.iloc[0]['n']) if not lb.empty else 0,
            'fact_label_next_day_latest': str(lb.iloc[0]['latest']) if not lb.empty and pd.notna(lb.iloc[0]['latest']) else None,
            'screening_decision_rows': int(dec.iloc[0]['n']) if not dec.empty else 0,
            'note_research_rows': int(notes.iloc[0]['n']) if not notes.empty else 0,
            'screening_eval_daily_rows': int(evd.iloc[0]['n']) if not evd.empty else 0,
            'theme_mapping_rows': int(theme.iloc[0]['n']) if not theme.empty else 0,
            'theme_mapping_latest': str(theme.iloc[0]['latest']) if not theme.empty and pd.notna(theme.iloc[0]['latest']) else None,
            'daban': daban_status,
            'canonical': canonical_status,
        }

    def export_schema(self) -> None:
        self.repo.export_catalog(self.paths.schema_dir)
