"""Inventory and explicit non-destructive adoption of pre-v5 TradeView data.

An observed date range is not a download-completeness claim. Files are inspected
one at a time, imported only into the new canonical store, and never rewritten.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Iterator
import uuid

import pandas as pd
import pyarrow.parquet as pq

from trade_view.common.db import database_lock
from trade_view.common.symbols import normalize_ts_code
from trade_view.data.storage import parquet_path_lock
from .catalog import DATASETS


ISSUE_LIMIT = 200
BATCH_ROWS = 32768
DATE_FIELDS = ('trade_date', 'cal_date', 'ann_date', 'f_ann_date', 'pub_time', 'publish_time', 'end_date', 'pre_date', 'updated_at')
SYMBOL_FIELDS = ('ts_code', 'symbol', 'con_code', 'stock_code')
DAILY_TAGS = {'provider': 'tushare', 'adjustment': 'unadjusted', 'volume_unit': 'shares', 'amount_unit': 'CNY', 'price_unit': 'CNY', 'bar_schema_version': '2'}
FINANCIAL = ('income', 'balancesheet', 'cashflow', 'indicator', 'forecast', 'express', 'dividend', 'fina_audit', 'disclosure_date')
GRAPH = ('anns_d', 'cninfo_anns', 'dc_index', 'dc_member', 'fina_mainbz', 'index_classify', 'index_member_all', 'stock_basic', 'stock_company', 'ths_index', 'ths_member')
SHORTLINE = ('limit_cpt_list', 'limit_list_d', 'limit_list_ths', 'limit_step', 'top_inst', 'top_list')
MODULES = ('daily', 'fundamentals', 'company_graph', 'knowledge', 'observe', 'shortline', 'analytics', 'research', 'runtime', 'workspace')


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _redact_message(value: Any) -> str:
    text = str(value)
    for key, secret in os.environ.items():
        if secret and (key in {'TUSHARE_TOKEN', 'TRADE_VIEW_API_KEY'} or (len(secret) >= 4 and re.search(r'token|password|secret|api[_-]?key|authorization', key, re.I))):
            text = text.replace(secret, '[REDACTED]')
    pattern = r"(?i)((?:token|password|secret|api[_-]?key|authorization)\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]\"']+)"
    return re.sub(pattern, r'\1[REDACTED]', text)[:500]


def _safe_error(exc: BaseException) -> str:
    # Our validation errors explain a safe action (unit confirmation, conflict,
    # missing field). Arrow errors may include arbitrary embedded metadata.
    if isinstance(exc, ValueError) and not type(exc).__module__.startswith('pyarrow'):
        return f'{type(exc).__name__}: {_redact_message(exc)}'[:500]
    return f'{type(exc).__name__}: file could not be inspected or validated'


def _json_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', encoding='utf-8', prefix=path.name + '.', suffix='.tmp', dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _date_series(series: pd.Series) -> pd.Series:
    values = series.astype('string').str.replace(r'^(\d{8})\.0$', r'\1', regex=True)
    return pd.to_datetime(values, errors='coerce', format='mixed', utc=True).dt.strftime('%Y%m%d')


def _day(value: Any) -> str | None:
    if value is None:
        return None
    dates = _date_series(pd.Series([value]))
    return None if pd.isna(dates.iloc[0]) else str(dates.iloc[0])


@dataclass(frozen=True)
class LegacySource:
    name: str
    label: str
    relative: str
    module: str
    dataset: str | None = None
    kind: str = 'raw_parquet'


def _sources() -> list[LegacySource]:
    return [
        LegacySource('daily', '旧日线文件', 'daily', 'daily', 'daily', 'daily_projection'),
        LegacySource('stock_list_tushare', '旧Tushare股票清单', 'stock_list_tushare.parquet', 'daily', 'stock_basic', 'reference_projection'),
        *[LegacySource(f'fundamentals.{name}', f'基本面 {name}', f'fundamentals/raw/{name}', 'fundamentals') for name in FINANCIAL],
        *[LegacySource(f'company_graph.{name}', f'公司图谱 {name}', f'company_graph/raw/{name}', 'company_graph', 'stock_basic' if name == 'stock_basic' else None) for name in GRAPH],
        *[LegacySource(name, DATASETS[name].label, f'shortline/limit_up/raw/daban/{name}', 'shortline', name) for name in SHORTLINE],
    ]


class LegacyInventory:
    def __init__(self, data_dir: Path, collection=None):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.collection = collection
        self.cache_path = self.data_dir / 'runtime' / 'legacy_inventory.json'
        self.adoption_path = self.data_dir / 'runtime' / 'legacy_adoption.json'
        self._outside_paths: set[str] = set()
        self.evidence_path = self.data_dir / 'runtime' / 'legacy_inventory.sqlite'
        self._evidence_lock = database_lock(self.evidence_path)
        self._evidence_connection = None
        self._operation_id = None
        self._operation_status = None
        self._recorded_paths: set[str] = set()
        self._pending_evidence = 0

    @contextmanager
    def _operation(self, operation: str, run_id: str | None = None):
        """Keep every file result, including those omitted from bounded summaries."""
        if not self.data_dir.is_dir():
            raise ValueError('Configured data directory does not exist')
        if not self._inside(self.evidence_path):
            raise ValueError('Inventory ledger resolves outside the configured data directory')
        with self._evidence_lock:
            self.evidence_path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(self.evidence_path), timeout=30)
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA busy_timeout=5000')
            db.executescript("""
                CREATE TABLE IF NOT EXISTS legacy_operation (
                    run_id TEXT PRIMARY KEY, operation TEXT NOT NULL,
                    status TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS legacy_file (
                    run_id TEXT NOT NULL, operation TEXT NOT NULL, dataset TEXT NOT NULL,
                    path TEXT NOT NULL, status TEXT NOT NULL, rows INTEGER,
                    min_date TEXT, max_date TEXT, error TEXT, policy TEXT,
                    kind TEXT, last_attempt TEXT NOT NULL,
                    PRIMARY KEY(run_id,dataset,path)
                );
                CREATE INDEX IF NOT EXISTS idx_legacy_file_query ON legacy_file(run_id,dataset,status,path);
                CREATE INDEX IF NOT EXISTS idx_legacy_operation_latest ON legacy_operation(operation,started_at DESC);
            """)
            db.execute("UPDATE legacy_operation SET status='interrupted',finished_at=? WHERE status='running'", (_now(),))
            active_id = run_id or 'legacy_' + operation + '_' + uuid.uuid4().hex
            db.execute('INSERT INTO legacy_operation VALUES(?,?,?,?,NULL)', (active_id, operation, 'running', _now()))
            db.commit()
            self._evidence_connection = db
            self._operation_id = active_id
            self._operation_status = 'success'
            self._recorded_paths.clear()
            self._pending_evidence = 0
            try:
                yield active_id
            except BaseException as exc:
                self._operation_status = 'cancelled' if exc.__class__.__name__ == 'JobCancelled' else 'failed'
                raise
            finally:
                db.execute('UPDATE legacy_operation SET status=?,finished_at=? WHERE run_id=?',
                           (self._operation_status, _now(), active_id))
                db.commit()
                db.close()
                self._evidence_connection = None
                self._operation_id = None

    def _record_file(self, path: Path | str, dataset: str, status: str, *, rows: int | None = None,
                     min_date: str | None = None, max_date: str | None = None,
                     error: str | None = None, policy: str | None = None, kind: str | None = None) -> None:
        if self._evidence_connection is None:
            return
        relative = path.relative_to(self.data_dir).as_posix() if isinstance(path, Path) else str(path)
        self._evidence_connection.execute("""INSERT OR REPLACE INTO legacy_file(
            run_id,operation,dataset,path,status,rows,min_date,max_date,error,policy,kind,last_attempt
        ) VALUES(?,(SELECT operation FROM legacy_operation WHERE run_id=?),?,?,?,?,?,?,?,?,?,?)""",
            (self._operation_id, self._operation_id, dataset, relative, status, rows,
             min_date, max_date, error, policy, kind, _now()))
        self._recorded_paths.add(relative)
        self._pending_evidence += 1
        if self._pending_evidence >= 100:
            self._evidence_connection.commit()
            self._pending_evidence = 0

    def files(self, dataset: str | None = None, status: str | None = None,
              limit: int = 100, offset: int = 0, operation: str | None = None,
              run_id: str | None = None) -> dict:
        """Paginate the exact latest snapshot, or an explicit historical run.

        Default is the most recent scan/adoption operation. Select operation to
        independently inspect its most recent snapshot. Rows from removed files
        in older scans are never silently blended into the current inventory.
        """
        if operation not in {None, 'scan', 'adopt'}:
            raise ValueError('operation must be scan or adopt')
        limit, offset = min(max(int(limit), 1), 1000), max(0, int(offset))
        empty = {'items': [], 'total': 0, 'limit': limit, 'offset': offset,
                 'run_id': None, 'operation': operation, 'snapshot_status': 'never', 'snapshot_complete': False, 'coverage_complete': False,
                 'snapshot_kind': 'file_observation_snapshot'}
        if not self.evidence_path.exists() or not self._inside(self.evidence_path):
            return empty
        with sqlite3.connect(self.evidence_path.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
            db.row_factory = sqlite3.Row
            clauses, values = [], []
            if run_id:
                clauses.append('run_id=?'); values.append(run_id)
            if operation:
                clauses.append('operation=?'); values.append(operation)
            where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
            snapshot = db.execute('SELECT * FROM legacy_operation' + where + ' ORDER BY started_at DESC,rowid DESC LIMIT 1', values).fetchone()
            if snapshot is None:
                return empty
            file_clauses, file_values = ['run_id=?'], [snapshot['run_id']]
            if dataset is not None:
                file_clauses.append('dataset=?'); file_values.append(dataset)
            if status is not None:
                file_clauses.append('status=?'); file_values.append(status)
            file_where = ' WHERE ' + ' AND '.join(file_clauses)
            total = db.execute('SELECT count(*) FROM legacy_file' + file_where, file_values).fetchone()[0]
            rows = db.execute('SELECT * FROM legacy_file' + file_where + ' ORDER BY dataset,path LIMIT ? OFFSET ?', file_values + [limit, offset]).fetchall()
        return {'items': [dict(row) for row in rows], 'total': int(total), 'limit': limit, 'offset': offset,
                'run_id': snapshot['run_id'], 'operation': snapshot['operation'],
                'snapshot_status': snapshot['status'], 'snapshot_complete': snapshot['status'] in {'success', 'partial'},
                'coverage_complete': False, 'snapshot_kind': 'file_observation_snapshot',
                'started_at': snapshot['started_at'], 'finished_at': snapshot['finished_at']}

    def _inside(self, path: Path) -> bool:
        try:
            return path.resolve().is_relative_to(self.data_dir)
        except (OSError, RuntimeError):
            return False

    def _persist(self, path: Path, payload: dict) -> None:
        if not self._inside(path):
            raise ValueError('Runtime cache resolves outside the configured data directory')
        _json_write(path, payload)

    def _walk(self, path: Path) -> Iterator[Path]:
        if not self._inside(path):
            self._outside_paths.add(path.relative_to(self.data_dir).as_posix())
            return
        if path.is_file():
            yield path
            return
        if not path.is_dir():
            return
        for directory, dirs, files in os.walk(path, followlinks=False):
            dirs[:] = sorted(name for name in dirs if self._inside(Path(directory) / name) and not (Path(directory) / name).is_symlink())
            for name in sorted(files):
                file = Path(directory) / name
                if self._inside(file):
                    yield file
                else:
                    self._outside_paths.add(file.relative_to(self.data_dir).as_posix())

    def _files(self, source: LegacySource) -> Iterator[Path]:
        for path in self._walk(self.data_dir / source.relative):
            if path.suffix.lower() == '.parquet':
                yield path

    def _read_frames(self, path: Path, columns: list[str] | None = None) -> Iterator[pd.DataFrame]:
        parquet = pq.ParquetFile(path)
        for batch in parquet.iter_batches(batch_size=BATCH_ROWS, columns=columns):
            yield batch.to_pandas()

    @staticmethod
    def _daily_policy(frame: pd.DataFrame) -> str:
        if frame.empty:
            return 'empty'
        source_matches = 'source' not in frame or (frame['source'].notna().all() and set(frame['source'].astype(str).str.lower()) == {'tushare'})
        if source_matches and all(key in frame and frame[key].notna().all() and set(frame[key].astype(str)) == {expected} for key, expected in DAILY_TAGS.items()):
            # Metadata, not numerical magnitude, establishes unit provenance.
            return 'verified_schema2'
        has_new_tags = any(key in frame and frame[key].notna().any() for key in DAILY_TAGS)
        if not has_new_tags and 'source' in frame and frame['source'].notna().all() and set(frame['source'].astype(str).str.lower()) == {'tushare'}:
            return 'v4_tushare_native_confirmation_required'
        return 'blocked_unknown_or_mixed_provenance'

    def _parquet_info(self, path: Path, daily: bool = False) -> dict:
        parquet = pq.ParquetFile(path)
        names = parquet.schema_arrow.names
        date_field = next((field for field in DATE_FIELDS if field in names), None)
        symbol_field = next((field for field in SYMBOL_FIELDS if field in names), None)
        metadata_cols = [c for c in (*DAILY_TAGS, 'source') if c in names] if daily else []
        columns = list(dict.fromkeys([field for field in (date_field, symbol_field) if field] + metadata_cols))
        dates_min = dates_max = None
        symbols: set[str] = set()
        invalid_dates = 0
        policies: set[str] = set()
        for frame in self._read_frames(path, columns):
            if date_field:
                dates = _date_series(frame[date_field])
                invalid_dates += int((frame[date_field].notna() & dates.isna()).sum())
                dates = dates.dropna()
                if not dates.empty:
                    low, high = str(dates.min()), str(dates.max())
                    dates_min = low if dates_min is None else min(dates_min, low)
                    dates_max = high if dates_max is None else max(dates_max, high)
            if symbol_field:
                symbols.update(frame[symbol_field].dropna().astype(str).str.split('.').str[0].tolist())
            if daily:
                policies.add(self._daily_policy(frame))
        if daily and not symbols and re.fullmatch(r'\d{6}', path.stem):
            symbols.add(path.stem)
        return {'rows': parquet.metadata.num_rows, 'min_date': dates_min, 'max_date': dates_max,
                'date_field': date_field, 'symbols': symbols, 'invalid_dates': invalid_dates,
                'daily_policy': next(iter(policies)) if len(policies) == 1 else 'blocked_unknown_or_mixed_provenance',
                'columns': names}

    def _scan_source(self, source: LegacySource, issues: list[dict], progress_callback: Callable | None = None) -> dict:
        result = {'name': source.name, 'label': source.label, 'module': source.module,
                  'kind': source.kind, 'path': source.relative, 'dataset': source.dataset,
                  'files': 0, 'readable_files': 0, 'failed_files': 0, 'rows': 0,
                  'min_date': None, 'max_date': None, 'symbols_count': 0, 'format': ['parquet'],
                  'status': 'not_found', 'coverage_complete': False, 'coverage_kind': 'observed_only',
                  'rows_kind': 'physical_rows_in_files_not_deduplicated', 'first_file_mtime': None,
                  'last_file_mtime': None, 'collection_started_at': None, 'warnings': [],
                  'importable': source.dataset is not None, 'reason': '', 'sample_files': [],
                  'verified_files': 0, 'confirmation_required_files': 0, 'blocked_files': 0}
        symbols: set[str] = set()
        base = self.data_dir / source.relative
        if base.exists() and not self._inside(base):
            result['status'] = 'blocked'
            result['reason'] = 'Path resolves outside the configured data directory'
            result['importable'] = False
            return result
        for file in self._files(source):
            result['files'] += 1
            relative = file.relative_to(self.data_dir).as_posix()
            if progress_callback: progress_callback(f'Inspecting {relative} ({result["files"]} files)')
            if len(result['sample_files']) < 8:
                result['sample_files'].append(relative)
            try:
                info = self._parquet_info(file, daily=source.dataset == 'daily')
                result['readable_files'] += 1
                result['rows'] += int(info['rows'])
                symbols.update(info['symbols'])
                for field, aggregate in [('min_date', min), ('max_date', max)]:
                    if info[field]:
                        result[field] = info[field] if result[field] is None else aggregate(result[field], info[field])
                mtime = datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat(timespec='seconds')
                result['first_file_mtime'] = min(result['first_file_mtime'] or mtime, mtime)
                result['last_file_mtime'] = max(result['last_file_mtime'] or mtime, mtime)
                self._record_file(file, source.name, 'partial' if info['invalid_dates'] else 'observed',
                                  rows=int(info['rows']), min_date=info['min_date'], max_date=info['max_date'],
                                  error=f'{info["invalid_dates"]} invalid date values' if info['invalid_dates'] else None,
                                  policy=info['daily_policy'] if source.dataset == 'daily' else 'observed_only', kind=source.kind)
                if info['invalid_dates']:
                    result['warnings'].append(f'{relative}: {info["invalid_dates"]} rows have invalid date values')
                if source.dataset == 'daily':
                    policy = info['daily_policy']
                    if policy == 'verified_schema2': result['verified_files'] += 1
                    elif policy == 'v4_tushare_native_confirmation_required': result['confirmation_required_files'] += 1
                    else: result['blocked_files'] += 1
            except Exception as exc:
                result['failed_files'] += 1
                self._record_file(file, source.name, 'failed', error=_safe_error(exc), kind=source.kind)
                if len(issues) < ISSUE_LIMIT:
                    issues.append({'path': relative, 'dataset': source.name, 'status': 'failed', 'error': _safe_error(exc)})
        result['symbols_count'] = len(symbols)
        if result['failed_files']:
            result['status'] = 'partial' if result['readable_files'] else 'failed'
        elif result['files']:
            result['status'] = 'observed'
        elif base.exists():
            result['status'] = 'empty'
        result['warnings'] = result['warnings'][:20]
        if source.dataset == 'daily':
            if result['confirmation_required_files']:
                result['warnings'].append('Old Tushare daily units need explicit v4_tushare_native confirmation; no magnitude-based unit inference is used.')
            if result['blocked_files']:
                result['warnings'].append('Some files have unknown/mixed provider, adjustment or units and cannot be adopted automatically.')
            result['importable'] = bool(result['verified_files'] or result['confirmation_required_files'])
        elif source.dataset is None:
            result['reason'] = 'Existing subsystem data is inventoried and retained; use its dedicated incremental task rather than importing into an unrelated core table.'
        if source.dataset != 'daily':
            result['importable'] = source.dataset is not None and result['readable_files'] > 0 and result['rows'] > 0
        result['reason'] = result['reason'] or 'Observed rows and date bounds do not establish uninterrupted or full-market coverage.'
        return result

    def _database_info(self, path: Path, issues: list[dict]) -> dict:
        relative = path.relative_to(self.data_dir).as_posix()
        info = {'path': relative, 'format': path.suffix.lower().lstrip('.'), 'status': 'observed',
                'read_only_queries': True, 'tables': [], 'tables_truncated': False}
        connection = None
        try:
            if path.suffix.lower() == '.sqlite':
                import sqlite3
                connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
                tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                quote = lambda name: '"' + str(name).replace('"', '""') + '"'
                for table in tables[:128]:
                    rows = connection.execute(f'SELECT count(*) FROM {quote(table)}').fetchone()[0]
                    columns = [row[1] for row in connection.execute(f'PRAGMA table_info({quote(table)})')]
                    statuses = dict(connection.execute(f'SELECT status,count(*) FROM {quote(table)} GROUP BY status LIMIT 40').fetchall()) if 'status' in columns else {}
                    info['tables'].append({'name': table, 'rows': int(rows), 'columns': columns,
                                           'status_counts': {str(k): int(v) for k,v in statuses.items()}, 'coverage_complete': False})
            else:
                import duckdb
                with database_lock(path):
                    try:
                        connection = duckdb.connect(str(path), read_only=True)
                    except duckdb.ConnectionException as exc:
                        # The service may already hold this file with its normal
                        # connection configuration; all queries below remain SELECT.
                        if 'different configuration' not in str(exc): raise
                        connection = duckdb.connect(str(path))
                    tables = [row[0] for row in connection.execute('SHOW TABLES').fetchall()]
                    quote = lambda name: '"' + str(name).replace('"', '""') + '"'
                    for table in tables[:128]:
                        columns = [row[0] for row in connection.execute(f'DESCRIBE {quote(table)}').fetchall()]
                        date_col = next((name for name in DATE_FIELDS if name in columns), None)
                        symbol_col = next((name for name in SYMBOL_FIELDS if name in columns), None)
                        fields = ['count(*)'] + ([f'min({quote(date_col)}), max({quote(date_col)})'] if date_col else [])
                        if symbol_col: fields.append(f'count(DISTINCT {quote(symbol_col)})')
                        values = connection.execute(f'SELECT {",".join(fields)} FROM {quote(table)}').fetchone()
                        row = {'name': table, 'rows': int(values[0]), 'columns': columns,
                               'coverage_complete': False, 'date_field': date_col,
                               'min_date': _day(values[1]) if date_col else None,
                               'max_date': _day(values[2]) if date_col else None,
                               'symbols_count': int(values[-1]) if symbol_col else None}
                        statuses = connection.execute(f'SELECT status,count(*) FROM {quote(table)} GROUP BY status LIMIT 40').fetchall() if 'status' in columns else []
                        row['status_counts'] = {str(key): int(value) for key,value in statuses}
                        info['tables'].append(row)
            info['tables_truncated'] = len(tables) > 128
        except Exception as exc:
            info['status'] = 'failed'
            info['error'] = _safe_error(exc)
            if len(issues) < ISSUE_LIMIT:
                issues.append({'path': relative, 'status': 'failed', 'error': info['error']})
        finally:
            if connection is not None: connection.close()
        return info

    def scan(self, progress_callback: Callable | None = None) -> dict:
        with self._operation('scan'):
            result = self._scan(progress_callback)
            self._operation_status = result['status']
            return result

    def _scan(self, progress_callback: Callable | None = None) -> dict:
        if not self.data_dir.is_dir():
            raise ValueError('Configured data directory does not exist')
        self._outside_paths.clear()
        issues: list[dict] = []
        datasets = []
        for source in _sources():
            if progress_callback: progress_callback(f'Inspecting {source.name}')
            datasets.append(self._scan_source(source, issues, progress_callback))
        modules = []
        databases = []
        for name in MODULES:
            path = self.data_dir / name
            files = size = outside = 0
            if path.exists() and not self._inside(path):
                modules.append({'name': name, 'status': 'blocked', 'files': 0, 'bytes': 0})
                continue
            for file in self._walk(path):
                if progress_callback and files % 100 == 0: progress_callback(f'Inspecting module {name}: {files} files')
                if file in {self.cache_path, self.adoption_path} or file.name.startswith(self.evidence_path.name): continue
                try:
                    files += 1
                    size += file.stat().st_size
                    if file.suffix.lower() in {'.duckdb', '.sqlite'}:
                        database = self._database_info(file, issues)
                        databases.append(database)
                        self._record_file(file, f'database.{name}', database['status'], error=database.get('error'), kind=file.suffix.lstrip('.'))
                    elif file.relative_to(self.data_dir).as_posix() not in self._recorded_paths:
                        self._record_file(file, f'module.{name}', 'observed', kind=file.suffix.lstrip('.') or 'file')
                except OSError as exc:
                    outside += 1
                    self._record_file(file, f'module.{name}', 'failed', error=_safe_error(exc))
            modules.append({'name': name, 'status': 'present' if path.exists() else 'not_found',
                            'files': files, 'bytes': size, 'unreadable_files': outside})
        for path in sorted(self._outside_paths):
            self._record_file(path, 'blocked_path', 'blocked', error='Path resolves outside the configured data directory')
            if len(issues) < ISSUE_LIMIT:
                issues.append({'path': path, 'status': 'blocked', 'error': 'Path resolves outside the configured data directory'})
        result = {'data_dir': str(self.data_dir), 'scan_id': self._operation_id, 'scanned_at': _now(), 'status': 'partial' if issues else 'success',
                  'modules': modules, 'datasets': datasets, 'databases': databases, 'issues': issues,
                  'issues_total': sum(int(item['failed_files']) for item in datasets) + sum(item['status'] == 'failed' for item in databases) + len(self._outside_paths),
                  'issues_truncated': len(issues) >= ISSUE_LIMIT,
                  'warnings': ['Date bounds describe observed data, not complete coverage. File modification times do not establish when collection began.',
                               'No new-format completeness ledger is inferred from old directories or row counts.'],
                  'source_files_modified': False}
        self._persist(self.cache_path, result)
        return result

    def last_scan(self) -> dict | None:
        if not self.cache_path.exists() or not self._inside(self.cache_path): return None
        try:
            return json.loads(self.cache_path.read_text(encoding='utf-8'))
        except (OSError, ValueError): return None

    def adoption_for_file(self, relative_path: str) -> dict | None:
        path = self.data_dir / relative_path
        if not self._inside(path) or path.is_symlink(): return None
        state = self._adoption_state()
        return state.get('files', {}).get(path.relative_to(self.data_dir).as_posix())

    def _adoption_state(self) -> dict:
        if self.adoption_path.exists() and self._inside(self.adoption_path):
            try:
                state = json.loads(self.adoption_path.read_text(encoding='utf-8'))
                if isinstance(state, dict) and isinstance(state.get('files'), dict): return state
            except (OSError, ValueError): pass
        return {'schema_version': 1, 'files': {}}

    def _native_daily(self, frame: pd.DataFrame, path: Path, policy: str) -> pd.DataFrame:
        found = self._daily_policy(frame)
        if found != 'verified_schema2' and not (found == 'v4_tushare_native_confirmation_required' and policy == 'v4_tushare_native'):
            raise ValueError('Daily provider/units are unverified; explicit compatible policy is required')
        out = frame.copy()
        if 'ts_code' not in out:
            source = out['symbol'] if 'symbol' in out else pd.Series(path.stem, index=out.index)
            out['ts_code'] = source.map(normalize_ts_code)
        else:
            out['ts_code'] = out['ts_code'].map(normalize_ts_code)
        if re.fullmatch(r'\d{6}', path.stem) and not out['ts_code'].str.startswith(path.stem + '.').all():
            raise ValueError('Daily file contains symbols outside its filename scope')
        if 'volume' not in out or 'amount' not in out: raise ValueError('Missing daily volume or amount')
        out['vol'] = pd.to_numeric(out['volume'], errors='coerce') / (100.0 if found == 'verified_schema2' else 1.0)
        out['amount'] = pd.to_numeric(out['amount'], errors='coerce') / (1000.0 if found == 'verified_schema2' else 1.0)
        if 'trade_date' not in out: raise ValueError('Missing trade_date')
        out['trade_date'] = _date_series(out['trade_date'])
        fields = ['open', 'high', 'low', 'close', 'pre_close', 'vol', 'amount']
        if out['trade_date'].isna().any(): raise ValueError('Invalid daily date')
        for name in fields:
            if name not in out: raise ValueError('Missing daily numeric field')
            out[name] = pd.to_numeric(out[name], errors='coerce')
            if out[name].isna().any() or not out[name].map(lambda value: float('-inf') < float(value) < float('inf')).all():
                raise ValueError('Invalid daily numeric field')
        prices = out[['open', 'high', 'low', 'close']]
        if (prices <= 0).any().any() or (prices.high < prices.max(axis=1)).any() or (prices.low > prices.min(axis=1)).any() or (out[['vol', 'amount']] < 0).any().any():
            raise ValueError('Invalid daily OHLC or negative volume')
        return out

    def _native(self, source: LegacySource, frame: pd.DataFrame, path: Path, policy: str) -> pd.DataFrame:
        if source.dataset == 'daily': return self._native_daily(frame, path, policy)
        out = frame.copy()
        dataset = source.dataset
        spec = DATASETS[dataset]
        if 'ts_code' not in out:
            if 'symbol' not in out: raise ValueError('Missing ts_code/symbol')
            out['ts_code'] = out['symbol'].map(normalize_ts_code)
        elif dataset != 'limit_cpt_list':
            out['ts_code'] = out['ts_code'].map(normalize_ts_code)
        if dataset == 'limit_cpt_list' and not out['ts_code'].astype(str).str.fullmatch(r'\d{6}\.TI').all():
            raise ValueError('Invalid concept code')
        if spec.date_field:
            if spec.date_field not in out: raise ValueError('Missing native date field')
            out[spec.date_field] = _date_series(out[spec.date_field])
            if out[spec.date_field].isna().any(): raise ValueError('Invalid native date field')
        if dataset == 'limit_list_ths':
            if 'limit_type' not in out: raise ValueError('THS raw file has no pool provenance')
            out['limit_type'] = out['limit_type'].replace('连板池', '连扳池')
            if 'market' not in out:
                def market(code):
                    symbol = str(code).split('.')[0]
                    if symbol.startswith(('688', '689')): return 'STAR'
                    if symbol.startswith(('300', '301')): return 'GEM'
                    if symbol.startswith(('0', '6')): return 'HS'
                    raise ValueError('Unsupported THS market code')
                out['market'] = out.ts_code.map(market)
        for field in spec.primary_key:
            if field in {'side', 'reason'} and field not in out: out[field] = ''
            if field not in out or out[field].isna().any(): raise ValueError('Missing native primary key')
        return out

    def adopt(self, datasets: list[str] | None = None, daily_policy: str = 'verified_only', progress_callback: Callable | None = None) -> dict:
        with self._operation('adopt'):
            result = self._adopt(datasets, daily_policy, progress_callback)
            self._operation_status = result['status']
            return result

    def _adopt(self, datasets: list[str] | None = None, daily_policy: str = 'verified_only', progress_callback: Callable | None = None) -> dict:
        if daily_policy not in {'verified_only', 'v4_tushare_native'}:
            raise ValueError('Unknown daily adoption policy')
        if self.collection is None: raise ValueError('A collection service is required to adopt legacy data')
        available = _sources()
        known = {source.name for source in available} | {source.dataset for source in available if source.dataset}
        if datasets is not None and set(datasets) - known: raise ValueError('Unknown legacy dataset selection')
        sources = [source for source in available if source.dataset and (datasets is None or source.name in datasets or source.dataset in datasets)]
        run_id = self._operation_id
        self._outside_paths.clear()
        items = []
        successes = failures = observed_rows = inserted = empty_files = item_count = 0
        proofs = self._adoption_state()
        for source in sources:
            for path in self._files(source):
                relative = path.relative_to(self.data_dir).as_posix()
                if progress_callback: progress_callback(f'Adopting {relative}')
                item = {'dataset': source.dataset, 'source_dataset': source.name, 'path': relative, 'status': 'running', 'rows': 0, 'source_rows': None, 'min_date': None, 'max_date': None, 'error': None}
                try:
                    with parquet_path_lock(path):
                        before = _hash_file(path)
                        item['source_rows'] = pq.ParquetFile(path).metadata.num_rows
                        count = file_inserted = 0
                        file_evidence = []
                        file_policy = None
                        evidence_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec='seconds')
                        # Complete validation pass before any canonical writes.
                        seen_daily_keys = set()
                        for frame in self._read_frames(path):
                            date_field = DATASETS[source.dataset].date_field
                            if date_field and date_field in frame:
                                observed_dates = _date_series(frame[date_field]).dropna()
                                if not observed_dates.empty:
                                    item['min_date'] = min(item['min_date'] or str(observed_dates.min()), str(observed_dates.min()))
                                    item['max_date'] = max(item['max_date'] or str(observed_dates.max()), str(observed_dates.max()))
                            native = self._native(source, frame, path, daily_policy)
                            # An old canonical legacy snapshot is immutable evidence.
                            # Reject a revised source file before writing any rows or
                            # replacing its previous byte-level adoption proof.
                            self.collection.repo.assert_legacy_compatible(source.dataset, native)
                            count += len(native)
                            if source.dataset == 'daily':
                                current_policy = self._daily_policy(frame)
                                if file_policy is not None and current_policy != file_policy:
                                    raise ValueError('Daily source mixes unit policies across batches')
                                file_policy = current_policy
                                keys = list(zip(native.ts_code, native.trade_date))
                                if len(set(keys)) != len(keys) or seen_daily_keys.intersection(keys):
                                    raise ValueError('Daily source contains duplicate symbol/date keys')
                                seen_daily_keys.update(keys)
                            if progress_callback: progress_callback(f'Validated {relative}: {count} rows')
                        if not count:
                            item.update(status='empty', rows=0)
                            self._record_file(path, source.name, 'empty', rows=0, policy=daily_policy if source.dataset == 'daily' else 'observed_only', kind=source.kind)
                            empty_files += 1
                            item_count += 1
                            if len(items) < 1000: items.append(item)
                            continue
                        for frame in self._read_frames(path):
                            native = self._native(source, frame, path, daily_policy)
                            native = native.drop_duplicates(list(DATASETS[source.dataset].primary_key), keep='last')
                            file_inserted += self.collection.repo.merge_rows(source.dataset, native, run_id)
                            date_field = DATASETS[source.dataset].date_field
                            group_fields = ['ts_code'] + ([date_field] if date_field else [])
                            extras = [field for field in ('limit_type', 'market', 'exchange', 'list_status') if field in native and field in DATASETS[source.dataset].params]
                            if source.dataset == 'limit_list_d' and 'limit' in native: extras.append('limit')
                            group_fields += extras
                            evidence = []
                            for values, group in native.groupby(group_fields, dropna=False):
                                values = values if isinstance(values, tuple) else (values,)
                                keyed = dict(zip(group_fields, values))
                                scope = {'ts_code': str(keyed.pop('ts_code'))}
                                if date_field: scope['trade_date'] = str(keyed.pop(date_field))
                                for field, value in keyed.items():
                                    if pd.notna(value): scope['limit_type' if field == 'limit' else field] = str(value)
                                evidence.append({'params': scope, 'status': 'success', 'rows': len(group),
                                    'source': 'legacy_verified' if source.dataset == 'daily' else 'legacy',
                                    'complete': source.dataset == 'daily', 'run_id': run_id, 'observed_at': evidence_at})
                            file_evidence.extend(evidence)
                            if progress_callback: progress_callback(f'Imported {relative}: {len(native)} rows')
                        if _hash_file(path) != before: raise ValueError('Source changed during adoption')
                        self.collection.repo.record_partitions(source.dataset, file_evidence)
                        item.update(status='success', rows=count, rows_inserted=file_inserted, source_files_modified=False,
                                    evidence='exact_symbol_date_validated' if source.dataset == 'daily' else 'observed_rows_incomplete_scope')
                        if source.dataset == 'daily':
                            proofs['files'][relative] = {'sha256': before, 'dataset': 'daily', 'policy': daily_policy,
                                'units': {'volume': 'shares' if file_policy == 'verified_schema2' else 'lots',
                                          'amount': 'CNY' if file_policy == 'verified_schema2' else 'thousand_CNY',
                                          'adjustment': 'unadjusted'},
                                'rows': count, 'adopted_at': _now(), 'source_mtime': evidence_at, 'run_id': run_id}
                            self._persist(self.adoption_path, proofs)
                        successes += 1
                        observed_rows += count
                        inserted += file_inserted
                except Exception as exc:
                    if exc.__class__.__name__ == 'JobCancelled': raise
                    failures += 1
                    item.update(status='failed', error=_safe_error(exc))
                    if isinstance(exc, ValueError):
                        item['reason'] = _redact_message(exc)
                self._record_file(path, source.name, item['status'], rows=item.get('source_rows'),
                                  min_date=item.get('min_date'), max_date=item.get('max_date'), error=item.get('reason') or item.get('error'),
                                  policy=daily_policy if source.dataset == 'daily' else 'observed_only', kind=source.kind)
                item_count += 1
                if len(items) < 1000: items.append(item)
        for outside in sorted(self._outside_paths):
            self._record_file(outside, 'blocked_path', 'blocked', error='Path resolves outside the configured data directory')
            failures += 1
            item_count += 1
            if len(items) < 1000:
                items.append({'path': outside, 'status': 'blocked', 'error': 'Path resolves outside the configured data directory'})
        result = {'run_id': run_id, 'status': 'partial' if failures and successes else 'failed' if failures else 'success',
                  'files_adopted': successes, 'files_failed': failures, 'files_empty': empty_files, 'rows_observed': observed_rows, 'rows_inserted': inserted,
                  'proofs_count': len(proofs['files']), 'daily_policy': daily_policy, 'source_files_modified': False,
                  'items': items, 'items_total': item_count, 'items_truncated': item_count > len(items),
                  'warnings': ['Imported observations do not establish full-market or uninterrupted calendar coverage.',
                               'Canonical imports preserve original files; metadata conversion of a legacy daily projection requires its recorded hash proof and backup.']}
        return result
