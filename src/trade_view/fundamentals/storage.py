from __future__ import annotations

from pathlib import Path
import shutil
import pandas as pd

from trade_view.data.storage import atomic_write_parquet as _atomic_write_parquet, parquet_path_lock

SYNC_TABLES = [
    'income',
    'balancesheet',
    'cashflow',
    'indicator',
    'forecast',
    'express',
    'dividend',
    'fina_audit',
    'disclosure_date',
]


def atomic_write_parquet(df: pd.DataFrame, path: Path) -> None:
    _atomic_write_parquet(df, path)


def normalize_financial_df(df: pd.DataFrame, symbol: str, table_name: str, source: str = 'tushare') -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    out.columns = [str(c).strip() for c in out.columns]
    if 'symbol' not in out.columns:
        out['symbol'] = str(symbol).zfill(6)
    else:
        out['symbol'] = out['symbol'].astype(str).str.zfill(6)
    if 'ts_code' not in out.columns:
        out['ts_code'] = out['symbol']
    out['source'] = source
    out['table_name'] = table_name
    out['updated_at'] = pd.Timestamp.now().tz_localize(None)
    for col in ('ann_date', 'f_ann_date', 'end_date', 'record_date', 'ex_date', 'pay_date', 'div_listdate', 'pre_date', 'actual_date'):
        if col in out.columns:
            out[col] = pd.to_datetime(out[col], errors='coerce').dt.tz_localize(None)
    return out


class LocalFundamentalsStore:
    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self.raw_dir = self.root_dir / 'raw'
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        for name in SYNC_TABLES:
            (self.raw_dir / name).mkdir(parents=True, exist_ok=True)

    def table_dir(self, table_name: str) -> Path:
        return self.raw_dir / table_name

    def symbol_path(self, table_name: str, symbol: str) -> Path:
        return self.table_dir(table_name) / f'{str(symbol).zfill(6)}.parquet'

    def save_table(self, table_name: str, symbol: str, df: pd.DataFrame) -> Path:
        path = self.symbol_path(table_name, symbol)
        atomic_write_parquet(df, path)
        return path

    def merge_table(self, table_name: str, symbol: str, df: pd.DataFrame) -> Path:
        """Retain historical reports and revisions when adding a bounded range.

        An empty new response never rewrites an existing file. The original file
        is backed up once before the first v5.1 merge, without guessing units.
        """
        if table_name not in SYNC_TABLES:
            raise ValueError('unsupported financial table')
        path = self.symbol_path(table_name, symbol)
        if not path.resolve().is_relative_to(self.root_dir.resolve()):
            raise ValueError('financial path resolves outside the configured store')
        if df is None or df.empty:
            return path
        with parquet_path_lock(path):
            old = pd.read_parquet(path) if path.exists() else pd.DataFrame()
            if not old.empty:
                backup = self.root_dir.parent / 'runtime' / 'backups' / 'fundamentals_before_v51' / table_name / path.name
                if not backup.exists():
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, backup)
                frames = [old, df]
                # Different announcement dates represent distinct revisions;
                # same business key is replaced by the newly fetched record.
                keys = ['symbol', 'end_date', 'ann_date', 'f_ann_date', 'report_type', 'comp_type']
                if table_name == 'forecast':
                    keys += ['type']
                elif table_name == 'dividend':
                    keys += ['div_proc', 'record_date', 'ex_date', 'imp_ann_date']
                elif table_name == 'disclosure_date':
                    keys += ['pre_date', 'actual_date']
                merged = pd.concat(frames, ignore_index=True, sort=False)
                present = [key for key in keys if key in merged.columns]
                for key in present:
                    if key.endswith('_date'):
                        merged[key] = pd.to_datetime(merged[key], errors='coerce')
                identity_dates = [key for key in ('end_date', 'ann_date', 'f_ann_date', 'pre_date') if key in present]
                if not identity_dates or merged[identity_dates].isna().all(axis=1).any():
                    raise ValueError('financial rows lack valid identity dates; refusing ambiguous historical merge')
                merged = merged.drop_duplicates(present, keep='last')
                sort_cols = [key for key in ('end_date', 'ann_date', 'f_ann_date', 'pre_date') if key in merged]
                merged = merged.sort_values(sort_cols, na_position='first').reset_index(drop=True)
            else:
                merged = df.copy()
            atomic_write_parquet(merged, path)
        return path

    def load_table(self, table_name: str, symbol: str) -> pd.DataFrame:
        path = self.symbol_path(table_name, symbol)
        if not path.exists():
            return pd.DataFrame()
        return pd.read_parquet(path)

    def list_symbols(self, table_name: str | None = None) -> list[str]:
        if table_name:
            return sorted(p.stem for p in self.table_dir(table_name).glob('*.parquet'))
        symbols: set[str] = set()
        for name in SYNC_TABLES:
            symbols.update(self.list_symbols(name))
        return sorted(symbols)
