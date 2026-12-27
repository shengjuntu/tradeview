from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .catalog import DATASETS, get_dataset
from .client import CollectionError, TushareClient, normalize_code, normalize_date, validate_params
from .repository import CollectionRepository


class CollectionService:
    def __init__(self, data_dir: Path, settings: dict | None = None, client: Any = None):
        self.settings = settings or {}
        self.repo = CollectionRepository(Path(data_dir))
        self.repo.recover_runs()
        self.client = client if isinstance(client, TushareClient) else TushareClient(self.settings, client=client)
        self._sync_lock = threading.RLock()

    def catalog(self) -> list[dict]:
        return [item.describe() for item in DATASETS.values()]

    def validate(self, dataset: str, params: dict) -> dict:
        clean = validate_params(dataset, params)
        if clean.get('start_date'):
            self._dates(clean['start_date'], clean['end_date'])
        return clean

    def status(self) -> dict:
        counts = self.repo.counts()
        latest = {}
        for run in self.repo.latest_manifests():
            latest.setdefault(run['dataset'], run)
        datasets = []
        for name, spec in DATASETS.items():
            run = latest.get(name, {})
            datasets.append({'name': name, 'label': spec.label, 'rows': counts[name],
                             'last_sync': run.get('finished_at'), 'status': run.get('status', 'never'),
                             'schema_version': 1, **self.repo.coverage(name),
                             'error': run.get('error') or next((item.get('error') for item in run.get('items', []) if item.get('error')), None),
                             'warnings': ['Some requested partitions returned no rows'] if any(item.get('status') == 'empty' for item in run.get('items', [])) else []})
        return {'datasets': datasets, 'tushare_configured': self.client.configured,
                'storage': {'canonical': str(self.repo.db_path), 'manifests': str(self.repo.manifest_path),
                            'raw': str(self.repo.root / 'raw'), 'schema_version': 1}}

    def _dates(self, start: str, end: str) -> list[str]:
        first = datetime.strptime(start, '%Y%m%d')
        last = datetime.strptime(end, '%Y%m%d')
        days = (last - first).days + 1
        if days > int(self.settings.get('max_range_days', 3660)):
            raise ValueError('Date range exceeds the configured collection limit')
        return [(first + timedelta(days=i)).strftime('%Y%m%d') for i in range(days)]

    def _calendar(self, start: str, end: str) -> dict[str, bool]:
        days = self._dates(start, end)
        frame = self.repo.export_frame('trade_cal', start_date=start, end_date=end, exchange='SSE')
        have = set(frame['cal_date'].astype(str)) if not frame.empty else set()
        if set(days) - have:
            result = self.sync('trade_cal', {'start_date': start, 'end_date': end, 'exchange': 'SSE'})
            if result['status'] != 'success':
                raise CollectionError('Trading-calendar dependency did not complete; refusing to guess trading days')
            frame = self.repo.export_frame('trade_cal', start_date=start, end_date=end, exchange='SSE')
        out = {str(row['cal_date']): bool(int(row['is_open'])) for row in frame.to_dict(orient='records')}
        if set(days) - set(out):
            raise CollectionError('Trading calendar is incomplete for this range')
        return out

    def _partitions(self, dataset: str, params: dict) -> tuple[list[dict], int]:
        if dataset == 'stock_basic':
            if params.get('ts_code'):
                return [dict(params)], 0
            # Split by exchange/status so delisted stocks are available for historical research.
            return [{**params, 'exchange': ex, 'list_status': status}
                    for ex in ([params['exchange']] if params.get('exchange') else ['SSE', 'SZSE', 'BSE'])
                    for status in ([params['list_status']] if params.get('list_status') else ['L', 'D', 'P'])], 0
        if dataset == 'trade_cal':
            days = self._dates(params['start_date'], params['end_date'])
            # Bounded calendar requests also avoid an unexpectedly capped long response.
            return [{**params, 'exchange': params.get('exchange', 'SSE'), 'start_date': days[i], 'end_date': days[min(i + 365, len(days) - 1)]}
                    for i in range(0, len(days), 366)], 0
        if params.get('trade_date'):
            partitions, skipped = [dict(params)], 0
        else:
            days = self._dates(params['start_date'], params['end_date'])
            calendar = self._calendar(params['start_date'], params['end_date'])
            common = {k: v for k, v in params.items() if k not in {'start_date', 'end_date'}}
            partitions = [{**common, 'trade_date': day} for day in days if calendar[day]]
            skipped = sum(not calendar[day] for day in days)
        if dataset == 'limit_list_ths' and 'limit_type' not in params:
            partitions = [{**p, 'limit_type': kind} for p in partitions for kind in ('涨停池', '连扳池', '炸板池', '跌停池', '冲刺涨停')]
        if dataset == 'limit_list_ths':
            partitions = [{**p, 'market': market} for p in partitions
                          for market in ([params['market']] if params.get('market') else ['HS', 'GEM', 'STAR'])]
        if dataset == 'limit_list_d' and 'limit_type' not in params:
            partitions = [{**p, 'limit_type': kind} for p in partitions for kind in ('U', 'D', 'Z')]
        return partitions, skipped

    def _validate_response(self, dataset: str, frame: pd.DataFrame, params: dict) -> None:
        spec = get_dataset(dataset)
        if len(frame) >= spec.max_rows:
            raise CollectionError(f'{dataset}: response reached the documented row cap ({spec.max_rows}); partition may be truncated, canonical data was not updated')
        if frame.empty:
            return
        if dataset == 'stock_basic' and ('name' not in frame or frame['name'].fillna('').astype(str).str.strip().eq('').any()):
            raise CollectionError('stock_basic: missing stock name; previous stock list was preserved')
        required_numeric = {'daily_basic': ('close',), 'daily': ('open', 'high', 'low', 'close', 'pre_close', 'vol', 'amount'),
                            'adj_factor': ('adj_factor',), 'stk_limit': ('pre_close', 'up_limit', 'down_limit'),
                            'trade_cal': ('is_open',)}.get(dataset, ())
        for field in required_numeric:
            if field not in frame or pd.to_numeric(frame[field], errors='coerce').isna().any():
                raise CollectionError(f'{dataset}: missing or invalid numeric field {field}')
            numeric = pd.to_numeric(frame[field], errors='coerce')
            if not numeric.map(lambda x: float('-inf') < float(x) < float('inf')).all():
                raise CollectionError(f'{dataset}: non-finite numeric field {field}')
        if dataset == 'daily':
            if (pd.to_numeric(frame['vol']) < 0).any() or (pd.to_numeric(frame['amount']) < 0).any():
                raise CollectionError('daily: negative volume or amount')
            prices = frame[['open', 'high', 'low', 'close']].apply(pd.to_numeric)
            if (prices <= 0).any().any() or (prices['high'] < prices[['open', 'close', 'low']].max(axis=1)).any() or (prices['low'] > prices[['open', 'close', 'high']].min(axis=1)).any():
                raise CollectionError('daily: inconsistent OHLC prices')
        if dataset == 'trade_cal' and not pd.to_numeric(frame['is_open']).isin([0, 1]).all():
            raise CollectionError('trade_cal: is_open must be 0 or 1')
        if spec.date_field:
            if spec.date_field not in frame.columns:
                raise CollectionError(f'{dataset}: response is missing {spec.date_field}')
            dates = frame[spec.date_field].map(normalize_date)
            if params.get('trade_date') and (dates != params['trade_date']).any():
                raise CollectionError(f'{dataset}: upstream returned dates outside the requested partition')
            if params.get('start_date') and ((dates < params['start_date']) | (dates > params['end_date'])).any():
                raise CollectionError(f'{dataset}: upstream returned dates outside the requested range')
            if dataset == 'trade_cal' and not params.get('is_open'):
                expected = set(self._dates(params['start_date'], params['end_date']))
                if set(dates) != expected:
                    raise CollectionError('Trading calendar is incomplete for this range; previous calendar was preserved')
        if params.get('ts_code') and ('ts_code' not in frame or (frame['ts_code'].astype(str) != params['ts_code']).any()):
            raise CollectionError(f'{dataset}: upstream returned codes outside the requested partition')
        if 'ts_code' in spec.fields:
            if 'ts_code' not in frame:
                raise CollectionError(f'{dataset}: response is missing ts_code')
            for code in frame['ts_code'].astype(str):
                if dataset == 'limit_cpt_list':
                    import re
                    if not re.fullmatch(r'\d{6}\.TI', code):
                        raise CollectionError('limit_cpt_list: invalid concept identifier')
                elif normalize_code(code) != code:
                    raise CollectionError(f'{dataset}: response must use canonical ts_code identifiers')
        for field in ('exchange', 'list_status'):
            if params.get(field) and field in frame and (frame[field].astype(str) != params[field]).any():
                raise CollectionError(f'{dataset}: upstream returned {field} outside the requested partition')

    def plan_incremental(self, dataset: str, params: dict, overlap_days: int = 5,
                         refresh_reference: bool = False, retry_empty_days: int = 1) -> dict:
        from .incremental import build_plan
        with self._sync_lock:
            return build_plan(self, dataset, params, overlap_days=overlap_days,
                              refresh_reference=refresh_reference, retry_empty_days=retry_empty_days)

    def sync_incremental(self, dataset: str, params: dict, overlap_days: int = 5,
                         progress_callback: Callable | None = None,
                         refresh_reference: bool = False, retry_empty_days: int = 1) -> dict:
        clean = self.validate(dataset, params)
        with self._sync_lock:
            plan = self.plan_incremental(dataset, clean, overlap_days, refresh_reference, retry_empty_days)
            dependency_results = []
            for dependency in plan['dependencies']:
                if progress_callback:
                    progress_callback('Resolving trading-calendar dependency before incremental planning')
                result = self.sync(dependency['dataset'], dependency['params'], progress_callback=progress_callback)
                dependency_results.append(result)
                if result['status'] != 'success':
                    return {'dataset': dataset, 'status': 'failed', 'rows': 0, 'items': [],
                            'failed': 1, 'empty': 0, 'warnings': ['Trading-calendar dependency did not complete.'],
                            'plan': plan, 'dependencies': dependency_results, 'error': 'Calendar dependency failed'}
            if dependency_results:
                plan = self.plan_incremental(dataset, clean, overlap_days, refresh_reference, retry_empty_days)
            if plan['status'] == 'blocked':
                return {'dataset': dataset, 'status': 'failed', 'rows': 0, 'items': [], 'failed': 1,
                        'empty': 0, 'warnings': ['Trading calendar remains incomplete.'], 'plan': plan}
            result = self._execute_partitions(dataset, clean, [p['params'] for p in plan['partitions']],
                                              plan['summary']['closed_days'], progress_callback)
            result.update({'mode': 'incremental', 'plan': plan, 'dependencies': dependency_results,
                           **plan['summary']})
            if plan['summary']['skipped_empty']:
                result['warnings'].append('Previously empty partitions are waiting for their retry interval; no new completeness is inferred.')
                if result['status'] == 'success' and (dataset in {'daily', 'adj_factor', 'daily_basic', 'stk_limit', 'trade_cal'}
                                                      or plan['summary']['skipped_empty'] == plan['summary']['total_partitions']):
                    result['status'] = 'partial'
            return result

    def sync(self, dataset: str, params: dict, progress_callback: Callable | None = None) -> dict:
        clean = self.validate(dataset, params)
        with self._sync_lock:
            # _partitions may resolve a calendar dependency. Do so before a run
            # begins, so an error cannot leave this run permanently running.
            try:
                partitions, skipped = self._partitions(dataset, clean)
            except Exception as exc:
                if exc.__class__.__name__ == 'JobCancelled':
                    raise
                return {'dataset': dataset, 'status': 'failed', 'rows': 0, 'items': [], 'failed': 1,
                        'empty': 0, 'skipped_closed': 0, 'warnings': [], 'error': self.client.sanitize(exc)}
            return self._execute_partitions(dataset, clean, partitions, skipped, progress_callback)

    def _execute_partitions(self, dataset: str, clean: dict, partitions: list[dict], skipped: int,
                            progress_callback: Callable | None = None) -> dict:
        spec = get_dataset(dataset)
        run_id = 'collect_' + uuid.uuid4().hex
        self.repo.start_run(run_id, dataset, clean)
        items = []
        rows = 0
        try:
            if len(partitions) > int(self.settings.get('max_partitions', 15000)):
                raise ValueError('Partition count exceeds the configured collection limit')
            for ordinal, partition in enumerate(partitions, 1):
                item = {'params': partition, 'status': 'running', 'rows': 0, 'raw_path': None, 'error': None}
                if progress_callback:
                    progress_callback(f'{dataset}: {ordinal}/{len(partitions)} {partition.get("trade_date", partition.get("start_date", ""))}')
                self.repo.record_partition(dataset, partition, 'running', complete=False, run_id=run_id)
                try:
                    request = dict(partition)
                    if dataset in {'stock_basic', 'stk_limit'}:
                        request['fields'] = ','.join(spec.fields)
                    if request.get('limit_type') == '连板池':
                        request['limit_type'] = '连扳池'
                    frame = self.client.query(dataset, **request)
                    item['raw_path'] = self.repo.raw(dataset, run_id, ordinal, frame)
                    self._validate_response(dataset, frame, partition)
                    item['rows'] = self.repo.upsert(dataset, frame, partition, run_id)
                    if dataset == 'trade_cal':
                        getattr(self, '_planning_calendar_cache', {}).clear()
                    item['status'] = 'empty' if frame.empty else 'success'
                    rows += item['rows']
                    self.repo.record_partition(dataset, partition, item['status'], rows=item['rows'],
                                               complete=not frame.empty, run_id=run_id)
                except Exception as exc:
                    if exc.__class__.__name__ == 'JobCancelled':
                        self.repo.record_partition(dataset, partition, 'cancelled', complete=False, run_id=run_id)
                        raise
                    item['status'] = 'failed'
                    item['error'] = self.client.sanitize(exc)
                    self.repo.record_partition(dataset, partition, 'failed', complete=False, run_id=run_id, error=item['error'])
                items.append(item)
                self.repo.finish_run(run_id, 'running', rows, items)
            failures = sum(i['status'] == 'failed' for i in items)
            empty = sum(i['status'] == 'empty' for i in items)
            all_empty = bool(items) and empty == len(items)
            status = 'failed' if failures == len(items) and failures else 'partial' if failures or all_empty or (empty and dataset in {'daily', 'adj_factor', 'daily_basic', 'stk_limit', 'trade_cal'}) else 'success'
            warnings = ['Some selected partitions returned no rows; existing data was preserved.'] if empty else []
            self.repo.finish_run(run_id, status, rows, items)
            return {'run_id': run_id, 'dataset': dataset, 'status': status, 'rows': rows,
                    'items': items, 'failed': failures, 'empty': empty, 'skipped_closed': skipped, 'warnings': warnings}
        except Exception as exc:
            if exc.__class__.__name__ == 'JobCancelled':
                self.repo.finish_run(run_id, 'cancelled', rows, items, error='Collection cancelled')
                raise
            message = self.client.sanitize(exc)
            self.repo.finish_run(run_id, 'failed', rows, items, error=message)
            return {'run_id': run_id, 'dataset': dataset, 'status': 'failed', 'rows': rows,
                    'items': items, 'failed': 1, 'empty': 0, 'skipped_closed': skipped, 'warnings': [], 'error': message}

    def query(self, dataset: str, limit: int = 100, offset: int = 0, **filters) -> dict:
        clean = {k: v for k, v in filters.items() if v is not None and v != ''}
        if clean.get('ts_code'):
            clean['ts_code'] = normalize_code(clean['ts_code']) if dataset != 'limit_cpt_list' else str(clean['ts_code']).upper()
        return self.repo.query(dataset, limit=limit, offset=offset, **clean)

    def export_frame(self, dataset: str, **filters) -> pd.DataFrame:
        return self.repo.export_frame(dataset, **filters)

    def manifests(self, limit: int = 100) -> list[dict]:
        return self.repo.manifests(limit)

    def close(self):
        self.repo.close()
