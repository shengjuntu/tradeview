from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa

from .catalog import DATASETS, Dataset, get_dataset
from .client import normalize_date, normalize_code, validate_params


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def normalize_partition_params(dataset: str, params: dict) -> dict:
    """Canonical request identity; never broaden single-stock or typed pools."""
    clean = validate_params(dataset, params)
    if dataset == 'trade_cal':
        clean.setdefault('exchange', 'SSE')
    return dict(sorted(clean.items()))


def partition_key(dataset: str, params: dict) -> str:
    clean = normalize_partition_params(dataset, params)
    encoded = json.dumps({'dataset': dataset, 'params': clean}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def plain(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    try:
        if pd.isna(value):
            return None
    except (ValueError, TypeError):
        pass
    if hasattr(value, 'item'):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.isoformat()
    return value


class CollectionRepository:
    """Serializes operations on its DuckDB connection and commits each partition atomically."""

    def __init__(self, data_dir: Path):
        import duckdb

        self.root = Path(data_dir) / 'collection'
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / 'canonical.duckdb'
        self.manifest_path = self.root / 'manifests.sqlite'
        self._lock = threading.RLock()
        self.conn = duckdb.connect(str(self.db_path))
        for spec in DATASETS.values():
            fields = ', '.join(f'"{key}" {dtype}' for key, dtype in spec.fields.items())
            symbol_field = '' if 'symbol' in spec.fields else 'symbol VARCHAR,'
            self.conn.execute(f'''CREATE TABLE IF NOT EXISTS collection_{spec.name} (
                _record_id VARCHAR PRIMARY KEY, {fields},
                {symbol_field} source VARCHAR, adjustment VARCHAR,
                volume_shares DOUBLE, amount_cny DOUBLE, ingested_at VARCHAR,
                data_version VARCHAR, _payload_json VARCHAR
            )''')
        with self._manifest() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS collection_run (
                run_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL, finished_at TEXT, params_json TEXT,
                rows INTEGER DEFAULT 0, raw_paths_json TEXT, error TEXT, items_json TEXT
            ); CREATE INDEX IF NOT EXISTS idx_collection_run_created ON collection_run(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_collection_run_dataset ON collection_run(dataset);
            CREATE TABLE IF NOT EXISTS collection_schema (
                dataset TEXT PRIMARY KEY, version INTEGER NOT NULL, definition_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS collection_partition (
                partition_id TEXT PRIMARY KEY,
                dataset TEXT NOT NULL,
                params_json TEXT NOT NULL,
                status TEXT NOT NULL,
                last_attempt TEXT NOT NULL,
                last_success TEXT,
                rows INTEGER NOT NULL DEFAULT 0,
                attempt_rows INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL,
                complete INTEGER NOT NULL DEFAULT 0,
                run_id TEXT,
                last_success_run_id TEXT,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS stock_daily_sync_scope (
                singleton INTEGER PRIMARY KEY CHECK (singleton=1), start_date TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS collection_migration (
                name TEXT PRIMARY KEY, completed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_collection_partition_dataset ON collection_partition(dataset);
            CREATE INDEX IF NOT EXISTS idx_collection_partition_status ON collection_partition(dataset,status);
            ''')
            self._ensure_partition_scope_columns(db)
            for spec in DATASETS.values():
                db.execute('INSERT OR REPLACE INTO collection_schema VALUES(?,?,?)',
                           (spec.name, 1, json.dumps(spec.describe(), ensure_ascii=False)))

    @staticmethod
    def _ensure_partition_scope_columns(db) -> None:
        """Upgrade old ledgers once, without depending on SQLite JSON extensions."""
        columns = {row[1] for row in db.execute('PRAGMA table_info(collection_partition)')}
        for name in ('ts_code', 'trade_date', 'range_start', 'range_end'):
            if name not in columns:
                db.execute(f'ALTER TABLE collection_partition ADD COLUMN {name} TEXT')
        migration = 'partition_scope_columns_v2'
        if not db.execute('SELECT 1 FROM collection_migration WHERE name=?', (migration,)).fetchone():
            cursor = db.execute('SELECT partition_id,params_json FROM collection_partition')
            while True:
                chunk = cursor.fetchmany(5000)
                if not chunk:
                    break
                updates = []
                for row in chunk:
                    try:
                        params = json.loads(row['params_json'])
                    except (TypeError, ValueError):
                        params = {}
                    updates.append((params.get('ts_code'), params.get('trade_date'),
                                    params.get('start_date'), params.get('end_date'), row['partition_id']))
                db.executemany('UPDATE collection_partition SET ts_code=?,trade_date=?,range_start=?,range_end=? WHERE partition_id=?', updates)
            db.execute('INSERT INTO collection_migration VALUES(?,?)', (migration, utc_now()))
        db.execute('CREATE INDEX IF NOT EXISTS idx_collection_partition_scope ON collection_partition(dataset,ts_code,trade_date)')
        db.execute('CREATE INDEX IF NOT EXISTS idx_collection_partition_date ON collection_partition(dataset,trade_date)')

    @contextmanager
    def _manifest(self):
        db = sqlite3.connect(str(self.manifest_path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        try:
            with db:
                yield db
        finally:
            db.close()

    def stock_sync_baseline(self, suggested: str, as_of: str, *, persist: bool = False) -> str:
        """Continue after a pre-upgrade full-market snapshot, or bootstrap recently."""
        with self._manifest() as db:
            saved = db.execute('SELECT start_date FROM stock_daily_sync_scope WHERE singleton=1').fetchone()
            if saved:
                return saved[0]
            last = db.execute(
                """SELECT max(trade_date) FROM collection_partition WHERE dataset='daily' AND ts_code IS NULL
                   AND source='network' AND status='success' AND complete=1 AND rows>0 AND trade_date<=?""",
                [as_of],
            ).fetchone()[0]
            start = min(last, suggested) if last else suggested
            if persist:
                db.execute('INSERT OR IGNORE INTO stock_daily_sync_scope VALUES(1,?)', [start])
                return db.execute('SELECT start_date FROM stock_daily_sync_scope WHERE singleton=1').fetchone()[0]
            return start

    def verified_stock_days(self, dataset: str, start: str, end: str) -> dict[str, int]:
        """Compare complete full-market source evidence to counts of committed bars."""
        if dataset not in {'daily', 'daily_basic'}:
            raise ValueError('Unsupported market-day dataset')
        with self._manifest() as db:
            evidence = dict(db.execute(
                """SELECT trade_date, rows FROM collection_partition
                   WHERE dataset=? AND source='network' AND ts_code IS NULL
                   AND status='success' AND complete=1 AND rows>0 AND trade_date BETWEEN ? AND ?""",
                [dataset, start, end],
            ).fetchall())
        if not evidence:
            return {}
        with self._lock:
            stored = self.conn.execute(
                f"""SELECT trade_date, count(*) FROM collection_{dataset}
                   WHERE trade_date BETWEEN ? AND ? GROUP BY trade_date""", [start, end],
            ).fetchall()
        return {day: count for day, count in stored if evidence.get(day) == count}

    def start_run(self, run_id: str, dataset: str, params: dict) -> None:
        with self._manifest() as db:
            db.execute('INSERT INTO collection_run(run_id,dataset,status,created_at,params_json) VALUES(?,?,?,?,?)',
                       (run_id, dataset, 'running', utc_now(), json.dumps(params, ensure_ascii=False)))

    def finish_run(self, run_id: str, status: str, rows: int, items: list[dict], error: str | None = None) -> None:
        with self._manifest() as db:
            db.execute('UPDATE collection_run SET status=?,finished_at=?,rows=?,raw_paths_json=?,error=?,items_json=? WHERE run_id=?',
                       (status, None if status == 'running' else utc_now(), rows, json.dumps([i['raw_path'] for i in items if i.get('raw_path')]),
                        error, json.dumps(items, ensure_ascii=False), run_id))

    def recover_runs(self) -> None:
        with self._manifest() as db:
            db.execute("UPDATE collection_run SET status='interrupted',finished_at=?,error='Server restarted before this run completed' WHERE status='running'", (utc_now(),))
            db.execute("UPDATE collection_partition SET status='interrupted',complete=0,error='Server restarted before this partition completed' WHERE status='running'")
        self._backfill_partition_ledger()

    def _backfill_partition_ledger(self) -> None:
        """Adopt durable v5.0 validated request evidence once, never infer from rows."""
        migration = 'partition_ledger_from_v5_manifests'
        with self._manifest() as db:
            if db.execute('SELECT 1 FROM collection_migration WHERE name=?', (migration,)).fetchone():
                return
            runs = db.execute('SELECT rowid,* FROM collection_run ORDER BY created_at,rowid').fetchall()
            existing = {row[0] for row in db.execute('SELECT partition_id FROM collection_partition').fetchall()}
        # Separate short transactions avoid holding a SQLite writer while the
        # complete historical manifest list is decoded.
        for raw in runs:
            run = dict(raw)
            try:
                items = json.loads(run.get('items_json') or '[]')
            except (TypeError, ValueError):
                continue
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict) or not isinstance(item.get('params'), dict):
                    continue
                status = item.get('status')
                if status == 'running':
                    status = 'interrupted'
                if status not in {'success', 'empty', 'failed', 'interrupted', 'cancelled'}:
                    continue
                try:
                    key = partition_key(run['dataset'], item['params'])
                    # A checkpoint already created by v5.1 must not be replaced
                    # by older evidence during migration.
                    if key in existing:
                        continue
                    self.record_partition(run['dataset'], item['params'], status,
                                          rows=int(item.get('rows') or 0), source='network',
                                          complete=status == 'success', run_id=run['run_id'],
                                          error=item.get('error'),
                                          observed_at=run.get('finished_at') or run['created_at'])
                except (TypeError, ValueError, KeyError):
                    continue
        with self._manifest() as db:
            db.execute('INSERT OR IGNORE INTO collection_migration VALUES(?,?)', (migration, utc_now()))

    @staticmethod
    def _prepare_partition(dataset: str, params: dict, status: str, rows: int = 0,
                           source: str = 'network', complete: bool = True,
                           run_id: str | None = None, error: str | None = None,
                           observed_at: str | None = None) -> tuple:
        allowed = {'running', 'success', 'empty', 'failed', 'interrupted', 'cancelled'}
        if status not in allowed:
            raise ValueError('Unsupported partition status')
        if source not in {'network', 'legacy', 'legacy_verified'}:
            raise ValueError('Unsupported partition source')
        clean = normalize_partition_params(dataset, params)
        encoded = json.dumps({'dataset': dataset, 'params': clean}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        key = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
        rows = int(rows)
        if rows < 0:
            raise ValueError('rows must not be negative')
        now = utc_now()
        if observed_at:
            try:
                observed = datetime.fromisoformat(str(observed_at).replace('Z', '+00:00'))
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
                now = observed.astimezone(timezone.utc).isoformat(timespec='seconds')
            except (TypeError, ValueError):
                raise ValueError('Invalid observed_at timestamp') from None
        succeeded = status == 'success' and rows > 0
        return (key, dataset, json.dumps(clean, ensure_ascii=False, sort_keys=True), status,
                now, now if succeeded else None, rows if succeeded else 0, rows,
                source, int(bool(complete and succeeded)), run_id, run_id if succeeded else None,
                str(error)[:2000] if error is not None else None,
                clean.get('ts_code'), clean.get('trade_date'), clean.get('start_date'), clean.get('end_date'))

    def record_partition(self, dataset: str, params: dict, status: str, rows: int = 0,
                         source: str = 'network', complete: bool = True,
                         run_id: str | None = None, error: str | None = None,
                         observed_at: str | None = None) -> str:
        """Persist latest attempt; failed/empty refreshes retain older success evidence."""
        return self.record_partitions(dataset, [{'params': params, 'status': status, 'rows': rows,
            'source': source, 'complete': complete, 'run_id': run_id, 'error': error,
            'observed_at': observed_at}])[0]

    def record_partitions(self, dataset: str, entries: list[dict]) -> list[str]:
        """Write a bounded importer checkpoint batch in one SQLite transaction.

        Validate the entire batch before writing, and never replace a newer
        attempt with old file evidence. Callers can stream batches of e.g.5000
        records instead of keeping a multi-million-row ledger in memory.
        """
        get_dataset(dataset)
        prepared = [self._prepare_partition(dataset, **entry) for entry in entries]
        if not prepared:
            return []
        with self._manifest() as db:
            db.executemany('''INSERT INTO collection_partition(
                partition_id,dataset,params_json,status,last_attempt,last_success,
                rows,attempt_rows,source,complete,run_id,last_success_run_id,error,
                ts_code,trade_date,range_start,range_end
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(partition_id) DO UPDATE SET
                params_json=excluded.params_json,
                status=excluded.status,
                last_attempt=excluded.last_attempt,
                last_success=CASE WHEN excluded.last_success IS NOT NULL THEN excluded.last_success ELSE collection_partition.last_success END,
                rows=CASE WHEN excluded.last_success IS NOT NULL THEN excluded.rows ELSE collection_partition.rows END,
                attempt_rows=excluded.attempt_rows,
                source=excluded.source,
                complete=excluded.complete,
                run_id=excluded.run_id,
                last_success_run_id=CASE WHEN excluded.last_success IS NOT NULL THEN excluded.last_success_run_id ELSE collection_partition.last_success_run_id END,
                error=excluded.error,
                ts_code=excluded.ts_code,trade_date=excluded.trade_date,
                range_start=excluded.range_start,range_end=excluded.range_end
            WHERE (excluded.source='network' AND collection_partition.source<>'network')
               OR ((excluded.source='network' OR collection_partition.source<>'network')
                   AND excluded.last_attempt >= collection_partition.last_attempt)
            ''', prepared)
        return [row[0] for row in prepared]

    def partition_records(self, dataset: str, ts_code: str | None = None,
                          start_date: str | None = None, end_date: str | None = None,
                          full_market_only: bool = False) -> list[dict]:
        """Read scoped evidence using indexes, including broader covering requests.

        A symbol filter includes full-market requests with a null ts_code.
        Reference/calendar rows without a trade_date are included only if their
        recorded range intersects the requested dates, or is unbounded.
        """
        get_dataset(dataset)
        clauses, values = ['dataset=?'], [dataset]
        code = None
        if ts_code:
            if full_market_only:
                raise ValueError('ts_code and full_market_only cannot be combined')
            if dataset == 'limit_cpt_list':
                import re
                code = str(ts_code).upper()
                if not re.fullmatch(r'\d{6}\.TI', code):
                    raise ValueError('Invalid concept identifier')
            else:
                code = normalize_code(ts_code)
        elif full_market_only:
            clauses.append('ts_code IS NULL')
        if start_date:
            start_date = normalize_date(start_date)
            clauses.append('(trade_date>=? OR (trade_date IS NULL AND (range_end IS NULL OR range_end>=?)))')
            values.extend([start_date, start_date])
        if end_date:
            end_date = normalize_date(end_date)
            clauses.append('(trade_date<=? OR (trade_date IS NULL AND (range_start IS NULL OR range_start<=?)))')
            values.extend([end_date, end_date])
        if start_date and end_date and start_date > end_date:
            raise ValueError('end_date must not precede start_date')
        with self._manifest() as db:
            query = 'SELECT * FROM collection_partition WHERE ' + ' AND '.join(clauses)
            if code is not None:
                # Separate exact indexed lookups: a single (NULL OR code) clause
                # causes SQLite to scan the whole dataset on large ledgers.
                records = db.execute(query + ' AND ts_code IS NULL', values).fetchall()
                records += db.execute(query + ' AND ts_code=?', values + [code]).fetchall()
                records.sort(key=lambda row: row['params_json'])
            else:
                records = db.execute(query + ' ORDER BY params_json', values).fetchall()
        output = []
        for record in records:
            item = dict(record)
            item['params'] = json.loads(item.pop('params_json'))
            item['complete'] = bool(item['complete'])
            item['completeness'] = item['complete']
            output.append(item)
        return output

    def manifests(self, limit: int = 100) -> list[dict]:
        with self._manifest() as db:
            rows = db.execute('SELECT * FROM collection_run ORDER BY created_at DESC,rowid DESC LIMIT ?', (min(max(int(limit), 1), 1000),)).fetchall()
        output = []
        for row in rows:
            item = dict(row)
            for field in ('params', 'raw_paths', 'items'):
                item[field] = json.loads(item.pop(field + '_json') or ('{}' if field == 'params' else '[]'))
            output.append(item)
        return output

    def latest_manifests(self) -> list[dict]:
        """Return one latest inserted attempt per dataset, without a global cap.

        UI polling must not make a quiet dataset disappear after unrelated
        datasets generate many runs, nor deserialize that unrelated history.
        Rowid reflects durable insertion order even when wall-clock stamps tie.
        """
        with self._manifest() as db:
            rows = []
            # The dataset index includes rowid, so each registered dataset uses
            # one reverse index seek rather than a GROUP BY scan of all runs.
            for dataset in DATASETS:
                row = db.execute('SELECT * FROM collection_run WHERE dataset=? ORDER BY rowid DESC LIMIT 1', (dataset,)).fetchone()
                if row is not None:
                    rows.append(row)
            rows.sort(key=lambda row: row['created_at'], reverse=True)
        output = []
        for row in rows:
            item = dict(row)
            for field in ('params', 'raw_paths', 'items'):
                item[field] = json.loads(item.pop(field + '_json') or ('{}' if field == 'params' else '[]'))
            output.append(item)
        return output

    def raw(self, dataset: str, run_id: str, ordinal: int, frame: pd.DataFrame) -> str:
        get_dataset(dataset)
        directory = self.root / 'raw' / dataset / run_id
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f'{ordinal:05d}.parquet'
        temporary = target.with_suffix('.parquet.tmp')
        frame.to_parquet(temporary, index=False)
        temporary.replace(target)
        return str(target.relative_to(self.root))

    def upsert(self, dataset: str, frame: pd.DataFrame, params: dict, run_id: str) -> int:
        return self._write_rows(dataset, frame, params, run_id, replace=True)

    def merge_rows(self, dataset: str, frame: pd.DataFrame, run_id: str) -> int:
        """Adopt observed legacy rows without deleting or replacing newer data.

        This does not establish full-partition completeness. The importer must
        record the exact evidence scope separately through record_partition.
        """
        return self._write_rows(dataset, frame, {}, run_id, replace=False)

    def assert_legacy_compatible(self, dataset: str, frame: pd.DataFrame) -> None:
        """Reject conflicting revisions of previously adopted legacy keys.

        A new hash proof must not certify a source revision while INSERT IGNORE
        leaves the original legacy value in canonical storage. Existing network
        corrections remain authoritative and are deliberately allowed to differ.
        This method is read-only; importers call it for the complete file before
        any merge, checkpoint or adoption-proof writes.
        """
        spec = get_dataset(dataset)
        if frame is None or frame.empty:
            return
        native_by_key = {}
        for native in frame.to_dict(orient='records'):
            item = plain(native)
            for field in ('trade_date', 'cal_date', 'list_date', 'delist_date', 'pretrade_date'):
                if item.get(field):
                    item[field] = normalize_date(item[field])
            if item.get('ts_code'):
                code = str(item['ts_code']).upper()
                item['ts_code'] = code if dataset == 'limit_cpt_list' else normalize_code(code)
            if item.get('limit_type') == '连板池':
                item['limit_type'] = '连扳池'
            for field in spec.primary_key:
                if item.get(field) is None or str(item.get(field)) == '':
                    if field in {'reason', 'side'}:
                        item[field] = ''
                    else:
                        raise ValueError(f'{dataset}: missing legacy primary key field {field}')
            key = hashlib.sha256(json.dumps([item[k] for k in spec.primary_key], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            native_by_key[key] = item
        keys = list(native_by_key)
        with self._lock:
            for offset in range(0, len(keys), 500):
                chunk = keys[offset:offset + 500]
                slots = ','.join('?' for _ in chunk)
                existing = self.conn.execute(
                    f'SELECT _record_id,data_version,_payload_json FROM collection_{dataset} WHERE _record_id IN ({slots})', chunk).fetchall()
                for record_id, version, payload in existing:
                    if not str(version or '').startswith('legacy_'):
                        continue
                    before = json.loads(payload)
                    after = native_by_key[record_id]
                    for field, dtype in spec.fields.items():
                        left, right = before.get(field), after.get(field)
                        # Missing metadata is not evidence that an actual value
                        # changed; compare only meaningful fields present in both.
                        if left is None or right is None:
                            continue
                        if dtype == 'DOUBLE':
                            try:
                                left, right = float(left), float(right)
                                same = math.isfinite(left) and math.isfinite(right) and math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-12)
                            except (TypeError, ValueError):
                                same = False
                        else:
                            same = str(left) == str(right)
                        if not same:
                            raise ValueError(f'旧数据修订冲突：{dataset} 的同一业务键字段 {field} 与此前接管版本不同；原文件保留，请核对后重新采集该范围，不能静默回退或覆盖。')

    def _write_rows(self, dataset: str, frame: pd.DataFrame, params: dict, run_id: str, *, replace: bool) -> int:
        spec = get_dataset(dataset)
        if frame.empty:
            return 0  # Empty responses NEVER erase a stored partition.
        scope, scope_values, scope_checks = self._replacement_scope(spec, params) if replace else ('', [], [])
        columns = ['_record_id', *spec.fields] + [
            key for key in ('symbol', 'source', 'adjustment', 'volume_shares', 'amount_cny', 'ingested_at', 'data_version')
            if key not in spec.fields
        ] + ['_payload_json']
        records = {key: [] for key in columns}
        seen = set()
        now = utc_now()
        for native in frame.to_dict(orient='records'):
            item = plain(native)
            for key in ('exchange', 'limit_type', 'list_status', 'market'):
                if key in spec.fields and (item.get(key) is None or item.get(key) == '') and params.get(key):
                    item[key] = params[key]
            # Tushare uses `limit` as output, while limit_type is its request parameter.
            if dataset == 'limit_list_d' and not item.get('limit') and params.get('limit_type'):
                item['limit'] = params['limit_type']
            for key in ('trade_date', 'cal_date', 'list_date', 'delist_date', 'pretrade_date'):
                if item.get(key):
                    item[key] = normalize_date(item[key])
            if not replace and item.get('ts_code'):
                code = str(item['ts_code']).upper()
                if dataset == 'limit_cpt_list':
                    import re
                    if not re.fullmatch(r'\d{6}\.TI', code):
                        raise ValueError('Invalid legacy concept identifier')
                    item['ts_code'] = code
                else:
                    item['ts_code'] = normalize_code(code)
            for field, operator, expected in scope_checks:
                actual = item.get(field)
                if actual is None:
                    raise ValueError(f'{dataset}: missing replacement scope field {field}')
                if operator == '=':
                    matches = float(actual) == float(expected) if spec.fields[field] == 'DOUBLE' else str(actual) == str(expected)
                else:
                    matches = str(actual) >= str(expected) if operator == '>=' else str(actual) <= str(expected)
                if not matches:
                    raise ValueError(f'{dataset}: response row outside replacement scope ({field})')
            for key in spec.primary_key:
                if item.get(key) is None or str(item.get(key)) == '':
                    # Empty reason/side are valid upstream categorical values.
                    if key in {'reason', 'side'}:
                        item[key] = ''
                    else:
                        raise ValueError(f'{dataset}: missing primary key field {key}')
            for key, dtype in spec.fields.items():
                if dtype == 'DOUBLE' and item.get(key) is not None:
                    item[key] = float(item[key])
                    if not math.isfinite(item[key]):
                        item[key] = None
            key_values = [item[key] for key in spec.primary_key]
            record_id = hashlib.sha256(json.dumps(key_values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            if record_id in seen:
                raise ValueError(f'{dataset}: duplicate upstream primary key; refusing an ambiguous partition')
            seen.add(record_id)
            ts_code = str(item.get('ts_code') or '')
            item['symbol'] = item.get('symbol') or (ts_code.split('.')[0] if ts_code else None)
            item['source'] = 'tushare'
            item['adjustment'] = 'none' if dataset in {'daily', 'stk_limit'} else None
            item['ingested_at'] = now
            item['data_version'] = run_id
            item['volume_shares'] = item.get('vol') * 100.0 if dataset == 'daily' and item.get('vol') is not None else None
            item['amount_cny'] = item.get('amount') * 1000.0 if dataset == 'daily' and item.get('amount') is not None else None
            stored = {'_record_id': record_id, **item, '_payload_json': json.dumps(item, ensure_ascii=False, allow_nan=False)}
            for key in columns:
                value = stored.get(key)
                if value is not None and key in spec.fields and spec.fields[key] == 'VARCHAR':
                    value = str(value)
                records[key].append(value)
        schema = pa.schema([
            (key, pa.float64() if spec.fields.get(key) == 'DOUBLE' or key in ('volume_shares', 'amount_cny') else pa.string())
            for key in columns
        ])
        batch = pa.Table.from_pydict(records, schema=schema)
        names = ','.join(f'"{name}"' for name in columns)
        # DuckDB 2 keeps a result active after fetchone(), including scalar
        # counts. The planner and other readers may still own that result.
        # Keep the Arrow view and transaction local to a fresh write cursor.
        with self._lock, self.conn.cursor() as writer:
            writer.register('incoming_collection_batch', batch)
            writer.execute('BEGIN TRANSACTION')
            try:
                if replace:
                    # Keep keys that will be updated. Re-inserting a just-deleted
                    # primary key in one transaction is unreliable on DuckDB 1.0.
                    writer.execute(
                        f'DELETE FROM collection_{dataset}{scope} AND _record_id NOT IN '
                        '(SELECT _record_id FROM incoming_collection_batch)', scope_values,
                    )
                conflict = 'REPLACE' if replace else 'IGNORE'
                inserted = writer.execute(
                    f'INSERT OR {conflict} INTO collection_{dataset}({names}) SELECT {names} FROM incoming_collection_batch'
                ).fetchall()[0][0]
                writer.execute('COMMIT')
            except Exception:
                writer.execute('ROLLBACK')
                raise
        return inserted

    def _replacement_scope(self, spec: Dataset, params: dict) -> tuple[str, list, list]:
        """A missing partition is an error, never an implicit full-table rewrite."""
        if spec.name == 'stock_basic':
            if not params.get('ts_code') and not (params.get('exchange') and params.get('list_status')):
                raise ValueError('stock_basic replacement requires ts_code or exchange and list_status')
        elif spec.name == 'trade_cal':
            if not params.get('exchange') or not params.get('start_date') or not params.get('end_date'):
                raise ValueError('trade_cal replacement requires exchange and bounded dates')
        elif not params.get('trade_date'):
            raise ValueError(f'{spec.name} replacement requires an explicit trade_date partition')
        clauses, values, checks = [], [], []
        for key in ('trade_date', 'start_date', 'end_date', 'ts_code', 'exchange', 'list_status', 'limit_type', 'is_open', 'market'):
            value = params.get(key)
            if value is None or value == '':
                continue
            field = spec.date_field if key in {'trade_date', 'start_date', 'end_date'} else ('limit' if key == 'limit_type' and spec.name == 'limit_list_d' else key)
            if field not in spec.fields:
                raise ValueError(f'{spec.name}: unsupported replacement scope field {key}')
            value = normalize_date(value) if key in {'trade_date', 'start_date', 'end_date'} else value
            operator = '>=' if key == 'start_date' else '<=' if key == 'end_date' else '='
            clauses.append(f'"{field}" {operator} ?')
            values.append(value)
            checks.append((field, operator, value))
        if not clauses:
            raise ValueError('A replacement scope is required')
        return ' WHERE ' + ' AND '.join(clauses), values, checks

    def partition_rows(self, dataset: str, params: dict) -> int:
        """Count physical canonical rows inside one explicit validated scope.

        This checks storage presence only, not upstream completeness. Complete
        ledger evidence must still be required before callers reuse a scope.
        Exact unique-key scopes use the indexed record ID for old per-stock
        histories instead of scanning the entire dataset for every date.
        """
        spec = get_dataset(dataset)
        clean = normalize_partition_params(dataset, params)
        where, values, checks = self._replacement_scope(spec, clean)
        equalities = {field: value for field, operator, value in checks if operator == '='}
        if all(field in equalities for field in spec.primary_key):
            record_id = hashlib.sha256(json.dumps([equalities[field] for field in spec.primary_key],
                                                 ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            where += ' AND _record_id=?'
            values.append(record_id)
        with self._lock:
            return int(self.conn.execute(f'SELECT count(*) FROM collection_{dataset}{where}', values).fetchone()[0])

    def _where(self, spec: Dataset, filters: dict) -> tuple[str, list]:
        allowed = {'ts_code', 'trade_date', 'start_date', 'end_date', 'exchange', 'list_status', 'limit_type', 'market'}
        if set(filters) - allowed:
            raise ValueError('Unsupported query filter')
        clauses, values = [], []
        for key, value in filters.items():
            if value is None or value == '':
                continue
            field = spec.date_field if key in {'start_date', 'end_date', 'trade_date'} else ('limit' if key == 'limit_type' and spec.name == 'limit_list_d' else key)
            if field not in spec.fields:
                raise ValueError(f'{key} is not a filter for {spec.name}')
            operator = '>=' if key == 'start_date' else '<=' if key == 'end_date' else '='
            clauses.append(f'"{field}" {operator} ?')
            values.append(normalize_date(value) if key in {'start_date', 'end_date', 'trade_date'} else str(value))
        return (' WHERE ' + ' AND '.join(clauses) if clauses else ''), values

    def query(self, dataset: str, limit: int = 100, offset: int = 0, **filters) -> dict:
        spec = get_dataset(dataset)
        where, values = self._where(spec, filters)
        limit, offset = min(max(int(limit), 1), 1000), max(int(offset), 0)
        order = ','.join(f'"{key}"' + (' DESC' if key == spec.date_field else '') for key in spec.primary_key)
        with self._lock:
            total = self.conn.execute(f'SELECT count(*) FROM collection_{dataset}{where}', values).fetchone()[0]
            rows = self.conn.execute(f'SELECT _payload_json FROM collection_{dataset}{where} ORDER BY {order} LIMIT ? OFFSET ?', values + [limit, offset]).fetchall()
        return {'dataset': dataset, 'items': [json.loads(row[0]) for row in rows], 'total': total, 'limit': limit, 'offset': offset}

    def export_frame(self, dataset: str, **filters) -> pd.DataFrame:
        spec = get_dataset(dataset)
        where, values = self._where(spec, filters)
        with self._lock:
            rows = self.conn.execute(f'SELECT _payload_json FROM collection_{dataset}{where}', values).fetchall()
        return pd.DataFrame([json.loads(row[0]) for row in rows])

    def counts(self) -> dict[str, int]:
        with self._lock:
            return {name: self.conn.execute(f'SELECT count(*) FROM collection_{name}').fetchone()[0] for name in DATASETS}

    def coverage(self, dataset: str) -> dict:
        spec = get_dataset(dataset)
        if spec.date_field is None:
            return {'date_field': None, 'min_date': None, 'max_date': None}
        with self._lock:
            row = self.conn.execute(f'SELECT min("{spec.date_field}"),max("{spec.date_field}") FROM collection_{dataset}').fetchone()
        return {'date_field': spec.date_field, 'min_date': row[0], 'max_date': row[1]}

    def close(self):
        with self._lock:
            self.conn.close()
