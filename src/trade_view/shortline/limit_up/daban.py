from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pandas as pd

DABAN_CORE_APIS = [
    'limit_list_d',
    'limit_list_ths',
    'limit_step',
    'limit_cpt_list',
]

DABAN_ALL_APIS = DABAN_CORE_APIS + [
    'top_list',
    'top_inst',
]

DEFAULT_THS_LIMIT_TYPES = ['涨停池', '连板池', '炸板池', '跌停池']


def split_symbols(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        out = []
        for x in value:
            out.extend(split_symbols(str(x)) or [])
        return out
    items = [x.strip() for x in str(value).replace('，', ',').split(',') if x.strip()]
    return items or None


from trade_view.common.symbols import normalize_ts_code


def symbol_from_ts_code(ts_code: Any) -> str | None:
    if ts_code is None or pd.isna(ts_code):
        return None
    return str(ts_code).split('.')[0].zfill(6)


def safe_df(df: Any) -> pd.DataFrame:
    return df if isinstance(df, pd.DataFrame) else pd.DataFrame()


def normalize_trade_date(value: str | pd.Timestamp) -> str:
    return pd.to_datetime(str(value)).strftime('%Y%m%d')


def date_range_yyyymmdd(start_date: str, end_date: str) -> list[str]:
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    if end < start:
        raise ValueError('end_date must be >= start_date')
    return [d.strftime('%Y%m%d') for d in pd.date_range(start, end, freq='D')]


class TushareDabanAdapter:
    def __init__(self, token: str | None = None) -> None:
        token = token or os.getenv('TUSHARE_TOKEN')
        if not token:
            raise RuntimeError('TUSHARE_TOKEN is required for limit-up daban sync')
        import tushare as ts  # type: ignore
        self.pro = ts.pro_api(token)

    @staticmethod
    def _clean_params(params: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in params.items() if v is not None and v != ''}

    def limit_list_d(self, **params: Any) -> pd.DataFrame:
        return safe_df(self.pro.limit_list_d(**self._clean_params(params)))

    def limit_list_ths(self, **params: Any) -> pd.DataFrame:
        return safe_df(self.pro.limit_list_ths(**self._clean_params(params)))

    def limit_step(self, **params: Any) -> pd.DataFrame:
        return safe_df(self.pro.limit_step(**self._clean_params(params)))

    def limit_cpt_list(self, **params: Any) -> pd.DataFrame:
        return safe_df(self.pro.limit_cpt_list(**self._clean_params(params)))

    def top_list(self, **params: Any) -> pd.DataFrame:
        # Some Tushare versions expose top_list only via query.
        try:
            return safe_df(self.pro.top_list(**self._clean_params(params)))
        except AttributeError:
            return safe_df(self.pro.query('top_list', **self._clean_params(params)))

    def top_inst(self, **params: Any) -> pd.DataFrame:
        try:
            return safe_df(self.pro.top_inst(**self._clean_params(params)))
        except AttributeError:
            return safe_df(self.pro.query('top_inst', **self._clean_params(params)))


@dataclass
class DabanRawStore:
    root_dir: Path

    @property
    def raw_dir(self) -> Path:
        return self.root_dir / 'raw' / 'daban'

    def ensure(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    def save(self, api_name: str, trade_date: str, df: pd.DataFrame) -> Path:
        self.ensure()
        out_dir = self.raw_dir / api_name
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f'{trade_date}.parquet'
        safe_df(df).to_parquet(path, index=False)
        return path


def _add_common_columns(df: pd.DataFrame, api_name: str) -> pd.DataFrame:
    df = safe_df(df).copy()
    if df.empty:
        return df
    if 'ts_code' in df.columns and 'symbol' not in df.columns:
        df['symbol'] = df['ts_code'].map(symbol_from_ts_code)
    if 'trade_date' in df.columns:
        df['trade_date'] = pd.to_datetime(df['trade_date'].astype(str), errors='coerce')
    df['source'] = api_name
    df['updated_at'] = pd.Timestamp.now().tz_localize(None)
    return df


def normalize_for_table(api_name: str, df: pd.DataFrame) -> pd.DataFrame:
    df = _add_common_columns(df, api_name)
    if df.empty:
        return df

    numeric_cols = {
        'limit_list_d': ['close', 'pct_chg', 'amount', 'limit_amount', 'float_mv', 'total_mv', 'turnover_ratio', 'fd_amount', 'open_times', 'limit_times'],
        'limit_list_ths': ['price', 'pct_chg', 'open_num', 'limit_order', 'limit_amount', 'turnover_rate', 'free_float', 'lu_limit_order', 'limit_up_suc_rate', 'turnover', 'rise_rate', 'sum_float'],
        'limit_step': ['nums'],
        'limit_cpt_list': ['days', 'cons_nums', 'up_nums', 'pct_chg'],
        'top_list': ['close', 'pct_change', 'turnover_rate', 'amount', 'l_sell', 'l_buy', 'l_amount', 'net_amount', 'net_rate', 'amount_rate', 'float_values'],
        'top_inst': ['buy', 'buy_rate', 'sell', 'sell_rate', 'net_buy'],
    }.get(api_name, [])
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    if api_name == 'limit_cpt_list' and 'rank' in df.columns and 'hot_rank' not in df.columns:
        df = df.rename(columns={'rank': 'hot_rank'})
    return df


def manifest_row(api_name: str, trade_date: str, rows: int, raw_path: str | None, status: str, message: str = '', params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        'sync_id': f'{api_name}_{trade_date}_{uuid.uuid4().hex[:8]}',
        'api_name': api_name,
        'trade_date': pd.to_datetime(trade_date),
        'rows': int(rows),
        'raw_path': raw_path,
        'params_json': __import__('json').dumps(params or {}, ensure_ascii=False),
        'status': status,
        'message': message,
        'synced_at': pd.Timestamp.now().tz_localize(None),
    }


ProgressCallback = Callable[[str], None]
