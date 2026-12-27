"""Read committed A-share quotes without confusing a job receipt with stored data."""
from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path
from threading import Lock

import pandas as pd
import pyarrow.parquet as pq

from trade_view.common.symbols import normalize_ts_code
from .client import normalize_date
from .repository import CollectionRepository


PRICES = ('open', 'high', 'low', 'close')
LEGACY_FIELDS = ('ts_code', 'symbol', 'trade_date', 'date', *PRICES, 'volume', 'vol', 'amount',
                 'name', 'provider', 'source', 'adjustment', 'volume_unit', 'amount_unit', 'price_unit')


def _fingerprint(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _code(value) -> str:
    text = str(value).strip()
    if text.endswith('.0') and text[:-2].isdigit():
        text = text[:-2]
    return normalize_ts_code(text.zfill(6) if text.isdigit() else text)


@lru_cache(maxsize=16)
def _list_names(path: Path, fingerprint: tuple) -> dict[str, str]:
    # All supported per-provider stock lists contain symbol (or ts_code) and name.
    parquet = pq.ParquetFile(path)
    columns = parquet.schema_arrow.names
    key = 'ts_code' if 'ts_code' in columns else 'symbol'
    if key not in columns or 'name' not in columns:
        raise ValueError('股票清单缺少代码或名称列')
    rows = parquet.read(columns=[key, 'name']).to_pylist()
    result = {}
    for row in rows:
        try:
            code = _code(row[key])
        except ValueError:
            continue
        if row['name'] and str(row['name']).strip():
            result[code] = str(row['name']).strip()
    return result


@lru_cache(maxsize=16000)
def _file_name(path: Path, fingerprint: tuple) -> str | None:
    parquet = pq.ParquetFile(path)
    columns = parquet.schema_arrow.names
    if 'name' not in columns or not parquet.num_row_groups:
        return None
    group = parquet.num_row_groups - 1
    stat = parquet.metadata.row_group(group).column(columns.index('name')).statistics
    if stat is not None and stat.has_min_max and stat.min == stat.max and isinstance(stat.max, str):
        return stat.max.strip() or None
    names = parquet.read_row_group(group, columns=['name']).column('name').to_pylist()
    return next((str(name).strip() for name in reversed(names) if name and str(name).strip()), None)



def _display_name(code: str, names: dict, files: dict) -> str:
    name = names.get(code)
    if name and name not in {code, code[:6]}:
        return name
    path = files.get(code)
    if path:
        try:
            name = _file_name(path, _fingerprint(path)) or name
        except (OSError, ValueError):
            pass  # Report file corruption when opening that history.
    return name or code[:6]


def _number(value):
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) and num >= 0 else None


def _single_tag(frame: pd.DataFrame, key: str):
    if key not in frame or frame.empty:
        return 'unknown'
    values = set(frame[key].astype('string').fillna('unknown').str.strip().replace('', 'unknown'))
    return next(iter(values)) if len(values) == 1 else 'mixed'


class StockRead:
    def __init__(self, repo: CollectionRepository, data_dir: Path):
        self.repo = repo
        self.root = Path(data_dir).resolve()
        self._dir_lock = Lock()
        self._dir_stamp = None
        self._files = {}

    def _legacy_files(self) -> dict[str, Path]:
        daily = self.root / 'daily'
        if daily.is_symlink() or not daily.is_dir():
            return {}
        with self._dir_lock:
            stamp = _fingerprint(daily)
            if self._dir_stamp != stamp:
                files = {}
                for path in sorted(daily.glob('*.parquet')):
                    if path.is_symlink() or not path.is_file():
                        continue
                    try:
                        files[normalize_ts_code(path.stem)] = path
                    except ValueError:
                        continue
                self._files = files
                self._dir_stamp = stamp
            return self._files

    def _names(self, warnings: list[str]) -> dict[str, str]:
        result = {}
        for path in sorted(self.root.glob('stock_list_*.parquet')):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                result.update(_list_names(path, _fingerprint(path)))
            except (ValueError, OSError):
                warnings.append(f'股票清单 {path.name} 无法读取，相关股票仍可按代码查找。')
        return result

    def overview(self) -> dict:
        """Physical canonical counts. A per-symbol export can overlap these rows."""
        with self.repo._lock:
            first, last, rows, symbols = self.repo.conn.execute("""
                SELECT min(trade_date), max(trade_date), count(*), count(DISTINCT ts_code)
                FROM collection_daily
            """).fetchone()
            days = self.repo.conn.execute("""
                SELECT trade_date, count(*) FROM collection_daily
                GROUP BY trade_date ORDER BY trade_date DESC LIMIT 10
            """).fetchall()
        return {'first_date': first, 'latest_date': last, 'total_rows': rows,
                'stock_count': symbols, 'latest_stock_count': days[0][1] if days else 0,
                'recent_days': [{'trade_date': day, 'stock_count': n} for day, n in days],
                'legacy_file_count': len(self._legacy_files())}

    def quotes(self, date: str | None = None, q: str = '', limit: int = 50, offset: int = 0) -> dict:
        """Browse the actual market snapshot, treating an explicitly requested date literally."""
        day = normalize_date(date) if date else None
        limit, offset = min(max(int(limit), 1), 200), max(int(offset), 0)
        with self.repo._lock:
            dates = [row[0] for row in self.repo.conn.execute("""
                SELECT DISTINCT trade_date FROM collection_daily ORDER BY trade_date DESC LIMIT 60
            """).fetchall()]
            if not day and dates:
                day = dates[0]
            # One date contains at most the trading universe, irrespective of database history.
            # Detach its narrow typed rows together so count, search and page stay consistent
            # if the collector replaces the snapshot while optional local names are resolved.
            rows = self.repo.conn.execute("""
                SELECT d.ts_code, b.name, d.open, d.high, d.low, d.close, d.volume_shares,
                       d.amount_cny, d.pct_chg
                FROM collection_daily d LEFT JOIN collection_stock_basic b USING (ts_code)
                WHERE d.trade_date = ? ORDER BY d.ts_code
            """, [day]).fetchall() if day else []
        warnings = []
        names = self._names(warnings)
        names.update((row[0], row[1]) for row in rows if row[1])
        query = q.strip().casefold()
        files = self._legacy_files()
        if query:
            rows = [row for row in rows if query in row[0].casefold()
                    or query in _display_name(row[0], names, files).casefold()]
        items = []
        for code, _, o, h, low, close, volume, amount, pct in rows[offset:offset + limit]:
            items.append({'ts_code': code, 'name': _display_name(code, names, files), 'trade_date': day,
                          'open': o, 'high': h, 'low': low, 'close': close, 'pct_chg': pct,
                          'volume': _number(volume), 'amount': _number(amount)})
        return {'trade_date': day, 'dates': dates, 'total': len(rows), 'limit': limit, 'offset': offset,
                'items': items, 'source': 'canonical', 'volume_unit': 'shares', 'amount_unit': 'CNY',
                'warnings': warnings}

    def symbols(self, q: str = '', limit: int = 20) -> dict:
        """Return symbols with stored rows or a legacy file, never a master-list-only hit."""
        limit = min(max(int(limit), 1), 100)
        query = q.strip().casefold()
        files = self._legacy_files()
        warnings = []
        names = self._names(warnings)
        with self.repo._lock:
            canonical = {row[0] for row in self.repo.conn.execute(
                'SELECT DISTINCT ts_code FROM collection_daily').fetchall()}
            names.update(self.repo.conn.execute(
                "SELECT ts_code, name FROM collection_stock_basic WHERE coalesce(trim(name), '') <> ''"
            ).fetchall())

        # Search code prefixes directly, keeping SH/SZ/BJ and leading zeroes.
        # When the master list is missing, name searches also consult cached
        # Parquet footer names. The ordinary code/list view opens only displayed files.
        codes = sorted(canonical | files.keys())
        matches = []
        text_query = any(ord(char) > 127 or char.isalpha() for char in query)
        for code in codes:
            name = (_display_name(code, names, files) if text_query and query not in code.casefold()
                    else names.get(code, ''))
            if query and query not in code.casefold() and query not in name.casefold():
                continue
            # Favor an exact code/name over earlier substring matches.
            priority = 0 if query in {code.casefold(), code[:6], name.casefold()} else 1
            matches.append((priority if query else 0, code))
            if not query and len(matches) >= limit:
                break
        items = []
        for _, code in sorted(matches)[:limit]:
            items.append({'ts_code': code, 'name': _display_name(code, names, files),
                          'source': 'canonical' if code in canonical else 'legacy'})
        return {'items': items, 'limit': limit, 'warnings': warnings}

    def _canonical_bars(self, code: str, limit: int):
        # Scan the requested symbol once. Push the latest-N selection into
        # DuckDB; the aggregate also distinguishes a missing from an unusable series.
        with self.repo._lock:
            name = self.repo.conn.execute(
                'SELECT name FROM collection_stock_basic WHERE ts_code=?', [code]).fetchone()
            rows = self.repo.conn.execute("""
                WITH bars AS MATERIALIZED (
                  SELECT trade_date, open, high, low, close, volume_shares, amount_cny,
                         coalesce(isfinite(open) AND isfinite(high) AND isfinite(low) AND isfinite(close)
                           AND low > 0 AND low <= least(open, close) AND high >= greatest(open, close),
                           false) AS valid
                  FROM collection_daily WHERE ts_code = ?
                ), stats AS (SELECT count(*) AS n, count(*) FILTER (WHERE NOT valid) AS bad FROM bars),
                recent AS (SELECT * FROM bars WHERE valid ORDER BY trade_date DESC LIMIT ?)
                SELECT trade_date, open, high, low, close, volume_shares, amount_cny, n, bad
                FROM stats LEFT JOIN recent ON true ORDER BY trade_date
            """, [code, limit]).fetchall()
        items = [{'trade_date': day, 'open': o, 'high': h, 'low': l, 'close': c,
                  'volume': _number(vol), 'amount': _number(amount)}
                 for day, o, h, l, c, vol, amount, _, _ in rows if day is not None]
        return (name[0] if name else None), rows[0][-2], rows[0][-1], items

    def _legacy_bars(self, path: Path, code: str, limit: int) -> dict:
        try:
            parquet = pq.ParquetFile(path)
            columns = [key for key in LEGACY_FIELDS if key in parquet.schema_arrow.names]
            frame = parquet.read(columns=columns).to_pandas()
        except (OSError, ValueError) as exc:
            raise ValueError(f'个股文件 {path.name} 无法读取，请检查原文件或重新同步。') from exc
        date_col = 'trade_date' if 'trade_date' in frame else 'date'
        if date_col not in frame or not set(PRICES).issubset(frame.columns):
            raise ValueError(f'个股文件 {path.name} 缺少交易日或开高低收字段。')
        for column in ('ts_code', 'symbol'):
            if column in frame:
                try:
                    identifiers = {_code(value) for value in frame[column].dropna().unique()}
                    if identifiers and identifiers != {code}:
                        raise ValueError
                except ValueError as exc:
                    raise ValueError(f'个股文件 {path.name} 内的股票代码与文件名不一致。') from exc
        provider_key = 'provider' if 'provider' in frame and frame['provider'].notna().any() else 'source'
        provider = _single_tag(frame, provider_key)
        adjustment = _single_tag(frame, 'adjustment')
        if 'mixed' in {provider, adjustment, _single_tag(frame, 'price_unit')}:
            raise ValueError(f'个股文件 {path.name} 包含不同的行情来源、复权方式或价格单位，无法绘制同一条 K 线。')
        volume_unit, amount_unit = _single_tag(frame, 'volume_unit'), _single_tag(frame, 'amount_unit')
        labels = frame['name'].dropna() if 'name' in frame else []
        name = str(labels.iloc[-1]) if len(labels) else None
        day_strings = frame[date_col].astype('string').str.replace(r'^(\d{8})\.0$', r'\1', regex=True)
        frame['trade_date'] = pd.to_datetime(day_strings, format='mixed', errors='coerce').dt.strftime('%Y%m%d')
        for column in PRICES:
            frame[column] = pd.to_numeric(frame[column], errors='coerce')
        valid = frame['trade_date'].notna() & ~frame.duplicated('trade_date', keep=False)
        for column in PRICES:
            valid &= (frame[column] > 0) & (frame[column] < math.inf)
        valid &= (frame['low'] <= frame[['open', 'close']].min(axis=1)) & (
            frame['high'] >= frame[['open', 'close']].max(axis=1))
        invalid = int(len(frame) - valid.sum())
        selected = frame.loc[valid].sort_values('trade_date').tail(limit)
        items = []
        for row in selected.to_dict(orient='records'):
            volume = _number(row.get('volume', row.get('vol'))) if volume_unit != 'mixed' else None
            amount = _number(row.get('amount')) if amount_unit != 'mixed' else None
            items.append({'trade_date': row['trade_date'], **{key: float(row[key]) for key in PRICES},
                          'volume': volume, 'amount': amount})
        return {'items': items, 'invalid_rows': invalid, 'provider': provider, 'adjustment': adjustment,
                'volume_unit': volume_unit, 'amount_unit': amount_unit, 'name': name}

    def candles(self, ts_code: str, limit: int = 120, source: str = 'auto') -> dict:
        code = normalize_ts_code(ts_code)
        limit = min(max(int(limit), 1), 1000)
        if source not in {'auto', 'canonical', 'legacy'}:
            raise ValueError('行情来源必须为 auto、canonical 或 legacy。')
        name, total, bad, bars = self._canonical_bars(code, limit)
        path = self._legacy_files().get(code)
        available = (['canonical'] if total else []) + (['legacy'] if path else [])
        selected = source if source != 'auto' else next(iter(available), 'canonical')
        warnings = []
        result = {'items': bars, 'invalid_rows': bad, 'provider': 'tushare', 'adjustment': 'none',
                  'volume_unit': 'shares', 'amount_unit': 'CNY'}
        if selected == 'legacy':
            if path:
                result = self._legacy_bars(path, code, limit)
                name = name or result['name']
                if result['adjustment'] == 'unknown':
                    warnings.append('个股文件未记录复权方式。')
                if result['volume_unit'] in {'unknown', 'mixed'} or result['amount_unit'] in {'unknown', 'mixed'}:
                    warnings.append('个股文件的量额单位尚未确认。')
            else:
                result = {'items': [], 'invalid_rows': 0, 'provider': None, 'adjustment': None,
                          'volume_unit': None, 'amount_unit': None}
        if result['invalid_rows']:
            warnings.append(f"已跳过 {result['invalid_rows']} 条日期重复、缺失或价格异常的记录。")
        if not name:
            name = self._names(warnings).get(code)
        if not name and path and selected == 'canonical':
            try:
                name = _file_name(path, _fingerprint(path))
            except (OSError, ValueError):
                pass  # The optional name lookup is independent of committed prices.
        return {**result, 'ts_code': code, 'name': name or code[:6], 'source': selected,
                'available_sources': available, 'warnings': warnings}
