"""Observable incremental jobs over existing per-stock specialist stores.

A local maximum is a watermark, not a certificate that earlier history is
complete. Plans expose unverified prefixes and the exact date convention used.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import contextmanager
from typing import Any
import hashlib
import json
import sqlite3
import uuid
import os
import re

import pandas as pd

from trade_view.common.db import database_lock
from trade_view.common.symbols import normalize_symbol
from trade_view.collection.client import normalize_date

def redact_text(value):
    # Collection must remain independent of server.app imports. Errors exposed
    # to the acquisition ledger never contain configured provider credentials.
    text = str(value)
    for key in ('TUSHARE_TOKEN', 'TRADE_VIEW_API_KEY'):
        secret = os.environ.get(key)
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return re.sub(r'(?i)(token|api[_-]?key|authorization|password)\s*[:=]\s*[^\s,;]+', r'\1=[REDACTED]', text)[:2000]


FINANCIAL = {
    'income': ('利润表', 'ann_date', 'announcement_date'),
    'balancesheet': ('资产负债表', 'ann_date', 'announcement_date'),
    'cashflow': ('现金流量表', 'ann_date', 'announcement_date'),
    'indicator': ('财务指标', 'end_date', 'report_period'),
    'forecast': ('业绩预告', 'ann_date', 'announcement_date'),
    'express': ('业绩快报', 'ann_date', 'announcement_date'),
    'dividend': ('分红送股', 'ann_date', 'announcement_date_local_filter'),
    'fina_audit': ('审计意见', 'ann_date', 'announcement_date'),
    'disclosure_date': ('披露计划', 'pre_date', 'planned_disclosure_date_local_filter'),
}
KNOWLEDGE = {'anns_d': '公告知识', 'irm_qa_sh': '上交所互动问答', 'irm_qa_sz': '深交所互动问答'}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False)


class SpecializedIncremental:
    def __init__(self, data_dir: Path, fundamentals_engine, company_graph_engine, knowledge_engine=None):
        self.data_dir = Path(data_dir)
        self.fundamentals = fundamentals_engine
        self.company_graph = company_graph_engine
        self.knowledge = knowledge_engine
        self.db_path = self.data_dir / 'runtime' / 'specialized_incremental.sqlite'
        self._active_attempts: set[str] = set()

    def catalog(self) -> list[dict]:
        rows = [{'name': 'fundamentals.' + name, 'label': label, 'incremental': True,
                 'date_field': field, 'date_basis': basis, 'unit': 'stock',
                 'coverage_semantics': 'Observed report dates are not proof of complete historical coverage',
                 'rows_semantics': 'returned_rows_not_new_records',
                 'source_path': 'fundamentals/raw/' + name}
                for name, (label, field, basis) in FINANCIAL.items()]
        rows.append({'name': 'company_graph.announcements', 'label': '巨潮公告索引', 'incremental': True,
                     'date_field': 'ann_date', 'date_basis': 'announcement_date', 'unit': 'stock',
                     'provider': 'cninfo', 'pdf_policy': 'existing files retained; this job syncs index only'})
        rows += [{'name': 'company_graph.' + name, 'label': label, 'incremental': False,
                  'reason': 'Current snapshot relationships are not a date-complete historical series; use explicit snapshot refresh'}
                 for name, label in [('products', '主营产品关系'), ('industries', '行业关系'), ('themes', '题材关系')]]
        rows += [{'name': 'knowledge.' + name, 'label': label, 'incremental': self.knowledge is not None,
                  'date_field': 'pub_time', 'date_basis': 'publication_date', 'unit': 'stock'}
                 for name, label in KNOWLEDGE.items()]
        rows.append({'name': 'knowledge.research_report', 'label': '研究报告', 'incremental': False,
                     'reason': 'The retained legacy normalizer does not normalize research_report rows; no completeness claim is made'})
        return rows

    def _spec(self, dataset):
        selected = next((row for row in self.catalog() if row['name'] == dataset), None)
        if selected is None:
            raise ValueError('Unknown specialized dataset')
        if not selected.get('incremental'):
            raise ValueError(selected.get('reason') or 'This specialized collector is unavailable')
        return selected

    @contextmanager
    def _db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('''CREATE TABLE IF NOT EXISTS specialized_attempt (
            attempt_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, dataset TEXT NOT NULL,
            symbol TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
            date_basis TEXT NOT NULL, status TEXT NOT NULL, rows INTEGER DEFAULT 0,
            started_at TEXT NOT NULL, finished_at TEXT, error TEXT, detail_json TEXT
        )''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_specialized_checkpoint ON specialized_attempt(dataset,symbol,started_at DESC)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_specialized_run ON specialized_attempt(run_id)')
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _effective_status_sql(self):
        active = sorted(self._active_attempts)
        if active:
            expr = "CASE WHEN status='running' AND attempt_id NOT IN (" + ','.join('?' for _ in active) + ") THEN 'interrupted' ELSE status END"
        else:
            expr = "CASE WHEN status='running' THEN 'interrupted' ELSE status END"
        return expr, active

    @staticmethod
    def _retryable_sql():
        # Compare immutable request scope, including whether documents were requested.
        # A wider successful request can satisfy a narrower failure. An unrelated
        # interval/source or an index-only collection cannot resolve a PDF failure.
        return """effective_status IN ('failed','partial','interrupted') AND NOT EXISTS (
            SELECT 1 FROM specialized_attempt n WHERE n.dataset=a.dataset AND n.symbol=a.symbol
            AND n.rowid > a.sequence AND n.start_date<=a.start_date AND n.end_date>=a.end_date
            AND (n.status IN ('success','empty') OR (n.start_date=a.start_date AND n.end_date=a.end_date))
            AND (a.dataset<>'company_graph.announcements' OR (
                coalesce(json_extract(n.detail_json,'$.provider'),'cninfo')=
                coalesce(json_extract(a.detail_json,'$.provider'),'cninfo')
                AND coalesce(json_extract(n.detail_json,'$.download_pdf'),0)=
                    coalesce(json_extract(a.detail_json,'$.download_pdf'),0)))
        )"""

    def history_page(self, limit=100, offset=0, dataset=None, status=None) -> dict:
        limit, offset = max(1, min(1000, int(limit))), max(0, int(offset))
        if dataset and dataset not in {row['name'] for row in self.catalog()}:
            raise ValueError('Unknown specialized dataset')
        if status and status not in {'success', 'empty', 'failed', 'partial', 'interrupted', 'running'}:
            raise ValueError('Unsupported specialized attempt status')
        if not self.db_path.exists():
            return {'items': [], 'total': 0, 'limit': limit, 'offset': offset}
        expression, params = self._effective_status_sql()
        filters = []
        if dataset:
            filters.append('dataset=?')
            params.append(dataset)
        if status:
            filters.append('effective_status=?')
            params.append(status)
        where = ' WHERE ' + ' AND '.join(filters) if filters else ''
        cte = f'WITH attempts AS (SELECT *,rowid AS sequence,{expression} AS effective_status FROM specialized_attempt) '
        with sqlite3.connect(self.db_path.resolve().as_uri() + '?mode=ro', uri=True) as conn:
            conn.row_factory = sqlite3.Row
            total = conn.execute(cte + 'SELECT count(*) FROM attempts' + where, params).fetchone()[0]
            rows = conn.execute(cte + 'SELECT a.*, (' + self._retryable_sql() + ') AS retryable FROM attempts a'
                                + where + ' ORDER BY started_at DESC,sequence DESC LIMIT ? OFFSET ?',
                                params + [limit, offset]).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item['retryable'] = bool(item['retryable'])
            effective = item.pop('effective_status')
            item.pop('sequence', None)
            if effective != item['status']:
                item['original_status'] = item['status']
                item['status'] = effective
                item['error'] = 'No active worker owns this persisted attempt; review and retry the requested scope'
            item['detail'] = json.loads(item.pop('detail_json') or '{}')
            out.append(item)
        return {'items': out, 'total': total, 'limit': limit, 'offset': offset}

    def history(self, limit=100) -> list[dict]:
        return self.history_page(limit=limit)['items']

    def _checkpoint_index(self, dataset, start, end):
        """Latest state is not limited by the number of rows shown in the UI."""
        if not self.db_path.exists():
            return {}
        output = {}
        with sqlite3.connect(self.db_path.resolve().as_uri() + '?mode=ro', uri=True) as conn:
            conn.row_factory = sqlite3.Row
            queries = [
                ('latest', 'dataset=?', [dataset]),
                ('completed', "dataset=? AND status IN ('success','empty') AND start_date<=? AND end_date>=?", [dataset, end, start]),
            ]
            for kind, where, args in queries:
                sql = f"""SELECT * FROM (
                    SELECT *,row_number() OVER(PARTITION BY symbol ORDER BY started_at DESC,rowid DESC) AS rn
                    FROM specialized_attempt WHERE {where}
                ) WHERE rn=1"""
                for row in conn.execute(sql, args):
                    item = dict(row)
                    if item['status'] == 'running' and item['attempt_id'] not in self._active_attempts:
                        item['status'] = 'interrupted'
                    output.setdefault(item['symbol'], {})[kind] = item
        return output

    def status(self) -> dict:
        page = self.history_page(1000)
        totals = {}
        if self.db_path.exists():
            expression, params = self._effective_status_sql()
            with sqlite3.connect(self.db_path.resolve().as_uri() + '?mode=ro', uri=True) as conn:
                totals = dict(conn.execute(f'SELECT effective_status,count(*) FROM (SELECT {expression} AS effective_status FROM specialized_attempt) GROUP BY effective_status', params).fetchall())
        return {'history': page['items'], 'attempts_visible': len(page['items']), 'total_attempts': page['total'],
                'totals': totals, 'history_limit': page['limit'],
                'storage': str(self.db_path), 'coverage_complete': False,
                'warnings': ['Legacy observed dates are watermarks, not complete requested-range certificates.']}

    def _local_symbols(self, dataset) -> list[str]:
        if dataset.startswith('fundamentals.'):
            table = dataset.split('.', 1)[1]
            directory = self.data_dir / 'fundamentals' / 'raw' / table
            return sorted(p.stem for p in directory.glob('*.parquet') if p.stem.isdigit() and len(p.stem) == 6)
        engine = self.company_graph if dataset.startswith('company_graph.') else self.knowledge
        table = 'company_doc_manifest' if dataset.startswith('company_graph.') else 'knowledge_document'
        with database_lock(engine.paths.duckdb_path):
            query = f'SELECT DISTINCT symbol FROM {table} WHERE symbol IS NOT NULL'
            params = []
            if table == 'knowledge_document':
                query += ' AND source_type=?'
                params.append(dataset.split('.', 1)[1])
            rows = engine.repo.conn.execute(query, params).fetchall()
        return sorted({normalize_symbol(row[0]) for row in rows})

    def _observed(self, dataset, symbol, field) -> dict:
        if dataset.startswith('fundamentals.'):
            path = self.data_dir / 'fundamentals' / 'raw' / dataset.split('.', 1)[1] / f'{symbol}.parquet'
            if not path.resolve().is_relative_to(self.data_dir.resolve()):
                raise ValueError('Local financial file resolves outside configured data_dir')
            if not path.exists():
                return {'rows': 0, 'min_date': None, 'max_date': None, 'coverage_complete': False}
            # Read only the date column; no adapter or network initialization.
            import pyarrow.parquet as pq
            columns = pq.ParquetFile(path).schema.names
            if field not in columns:
                return {'rows': pq.ParquetFile(path).metadata.num_rows, 'min_date': None, 'max_date': None,
                        'coverage_complete': False, 'warning': f'Local file has no {field}; its historical range cannot be determined'}
            frame = pd.read_parquet(path, columns=[field])
            dates = pd.to_datetime(frame[field], errors='coerce')
            return {'rows': len(frame), 'min_date': dates.min().strftime('%Y%m%d') if dates.notna().any() else None,
                    'max_date': dates.max().strftime('%Y%m%d') if dates.notna().any() else None,
                    'coverage_complete': False, 'invalid_dates': int(dates.isna().sum())}
        engine = self.company_graph if dataset.startswith('company_graph.') else self.knowledge
        table = 'company_doc_manifest' if dataset.startswith('company_graph.') else 'knowledge_document'
        query = f'SELECT count(*),min({field}),max({field}) FROM {table} WHERE symbol=?'
        params = [symbol]
        if table == 'knowledge_document':
            query += ' AND source_type=?'
            params.append(dataset.split('.', 1)[1])
        with database_lock(engine.paths.duckdb_path):
            row = engine.repo.conn.execute(query, params).fetchone()
        return {'rows': row[0], 'min_date': pd.Timestamp(row[1]).strftime('%Y%m%d') if row[1] else None,
                'max_date': pd.Timestamp(row[2]).strftime('%Y%m%d') if row[2] else None, 'coverage_complete': False}

    def plan(self, dataset: str, symbols: list[str] | None, start_date: str, end_date: str, overlap_days: int = 30) -> dict:
        spec = self._spec(dataset)
        start, end = normalize_date(start_date), normalize_date(end_date)
        if start > end:
            raise ValueError('end_date must not precede start_date')
        if not 0 <= int(overlap_days) <= 3660:
            raise ValueError('overlap_days must be between 0 and 3660 calendar days')
        selected = sorted({normalize_symbol(s) for s in (symbols or self._local_symbols(dataset))})
        if not selected:
            raise ValueError('No local stock universe exists; specify symbols explicitly')
        if len(selected) > 10000:
            raise ValueError('Too many symbols in one specialized plan')
        items = []
        checkpoints = self._checkpoint_index(dataset, start, end)
        for symbol in selected:
            try:
                observed = self._observed(dataset, symbol, spec['date_field'])
                begin, reason = start, 'initial_or_missing_history'
                watermark = observed.get('max_date')
                if watermark and start <= watermark <= end:
                    begin = max(start, (datetime.strptime(watermark, '%Y%m%d') - timedelta(days=int(overlap_days))).strftime('%Y%m%d'))
                    reason = 'observed_watermark_tail_and_overlap'
                elif watermark and watermark > end:
                    reason = 'historical_scope_unverified_refetch_requested_range'
                symbol_history = checkpoints.get(symbol, {})
                completed = symbol_history.get('completed')
                checkpoint = None
                if completed:
                    # Successful empty probes advance the requested watermark,
                    # not the observed-data watermark. Otherwise stocks with no
                    # new reports repeatedly download the same months forever.
                    checkpoint_end = min(end, completed['end_date'])
                    checkpoint_begin = max(start, (datetime.strptime(checkpoint_end, '%Y%m%d')
                                                   - timedelta(days=int(overlap_days))).strftime('%Y%m%d'))
                    begin = max(begin, checkpoint_begin)
                    reason = 'completed_request_checkpoint_and_overlap'
                    checkpoint = {key: completed[key] for key in ('start_date', 'end_date', 'status', 'finished_at')}
                    checkpoint['semantics'] = 'request_completed_not_independent_upstream_completeness_proof'
                latest = symbol_history.get('latest')
                last_failure = latest if latest and latest['status'] in {'failed', 'interrupted', 'running'} else None
                if last_failure:
                    failed_start = last_failure['start_date']
                    failed_end = last_failure['end_date']
                    if failed_end >= start and failed_start <= end:
                        begin = min(begin, max(start, failed_start))
                        reason = 'retry_failed_scope_with_overlap'
                unknown = {'start_date': start, 'end_date': (datetime.strptime(begin, '%Y%m%d') - timedelta(days=1)).strftime('%Y%m%d')} if begin > start else None
                items.append({'symbol': symbol, 'start_date': begin, 'end_date': end, 'status': 'planned',
                              'reason': reason, 'date_basis': spec['date_basis'], 'observed': observed,
                              'unknown_prefix': unknown, 'checkpoint': checkpoint})
            except Exception as exc:
                items.append({'symbol': symbol, 'status': 'blocked', 'reason': 'local_inventory_failed', 'error': redact_text(str(exc)),
                              'start_date': start, 'end_date': end, 'date_basis': spec['date_basis']})
        payload = {'dataset': dataset, 'symbols': selected, 'requested': {'start_date': start, 'end_date': end},
                   'overlap_days': int(overlap_days), 'date_basis': spec['date_basis'], 'items': items,
                   'summary': {'planned': sum(i['status'] == 'planned' for i in items), 'blocked': sum(i['status'] == 'blocked' for i in items),
                               'unverified_prefixes': sum(bool(i.get('unknown_prefix')) for i in items)},
                   'warnings': ['Per-symbol maxima only select the recent tail. Unverified earlier history and revisions outside overlap remain unresolved.',
                                'overlap_days uses calendar days; report-period and publication-date datasets have different time semantics.']}
        if dataset.endswith(('.dividend', '.disclosure_date')):
            payload['warnings'].append('The legacy upstream endpoint has no verified date-range pagination: it fetches a bounded single-stock response and filters locally; network transfer may include older rows.')
        payload['plan_id'] = hashlib.sha256(_json(payload).encode()).hexdigest()[:24]
        return payload

    def _start(self, run_id, dataset, item):
        attempt = 'special_' + uuid.uuid4().hex
        with self._db() as conn:
            conn.execute('INSERT INTO specialized_attempt VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         [attempt, run_id, dataset, item['symbol'], item['start_date'], item['end_date'], item['date_basis'],
                          'running', 0, _now(), None, None, _json(item)])
        self._active_attempts.add(attempt)
        return attempt

    def _finish(self, attempt, status, rows, error=None, detail=None):
        with self._db() as conn:
            conn.execute('UPDATE specialized_attempt SET status=?,rows=?,finished_at=?,error=?,detail_json=coalesce(?,detail_json) WHERE attempt_id=?',
                         [status, int(rows), _now(), error, _json(detail) if detail is not None else None, attempt])
        self._active_attempts.discard(attempt)

    def _announcement_result(self, symbol, start, end, provider='cninfo', download_pdf=False):
        frame = self.company_graph.sync_announcements(
            symbols=[symbol], start_date=start, end_date=end, provider=provider,
            download_pdf=download_pdf, overwrite_pdf=False,
        )
        outcome = frame.attrs['collection_outcome']
        if outcome['status'] == 'failed':
            raise RuntimeError(outcome['message'])
        return len(frame), {**outcome, 'provider': provider, 'download_pdf': download_pdf}

    def exact_scope(self, dataset, symbols, start_date, end_date, provider='cninfo', download_pdf=False):
        spec = self._spec(dataset)
        stocks = sorted({normalize_symbol(s) for s in symbols})
        start, end = normalize_date(start_date), normalize_date(end_date)
        if not stocks or len(stocks) > 10000 or start > end:
            raise ValueError('请选择股票并检查采集起止日期。')
        items = [{'symbol': stock, 'start_date': start, 'end_date': end,
                  'date_basis': spec['date_basis'], 'status': 'planned'} for stock in stocks]
        if dataset == 'company_graph.announcements':
            if provider not in {'tushare', 'cninfo'}:
                raise ValueError('请选择有效的公告来源。')
            for item in items:
                item.update(provider=provider, download_pdf=bool(download_pdf))
        elif download_pdf:
            raise ValueError('只有公告采集支持下载 PDF。')
        return {'dataset': dataset, 'items': items, 'warnings': [], 'plan_id': None}

    def failed_scope(self, attempt_id):
        if not self.db_path.exists():
            raise ValueError('找不到该采集记录。')
        expression, params = self._effective_status_sql()
        with self._db() as db:
            row = db.execute(f'WITH target AS (SELECT *,rowid AS sequence,{expression} AS effective_status '
                             'FROM specialized_attempt WHERE attempt_id=?) '
                             'SELECT a.*, (' + self._retryable_sql() + ') AS retryable FROM target a',
                             [*params, attempt_id]).fetchone()
        if not row:
            raise ValueError('找不到该采集记录。')
        if not row['retryable']:
            raise ValueError('这条记录已经处理，或已有更新的采集尝试。请刷新历史记录。')
        detail = json.loads(row['detail_json'] or '{}')
        return {'dataset': row['dataset'], 'symbols': [row['symbol']], 'start_date': row['start_date'],
                'end_date': row['end_date'], 'provider': detail.get('provider', 'cninfo'),
                'download_pdf': detail.get('download_pdf', False)}

    def remaining_scope(self, batch_id, payload):
        """Read durable attempts even when a process died before updating its job items."""
        symbols = set(payload['symbols'])
        completed, seen = set(), set()
        if self.db_path.exists():
            with self._db() as db:
                rows = db.execute("""SELECT symbol,status,detail_json FROM specialized_attempt
                    WHERE dataset=? AND start_date<=? AND end_date>=?
                      AND rowid >= (SELECT min(rowid) FROM specialized_attempt WHERE run_id=?)
                    ORDER BY rowid""",
                    [payload['dataset'], payload['start_date'], payload['end_date'], batch_id])
                for row in rows:
                    symbol = row['symbol']
                    if symbol not in symbols:
                        continue
                    if payload['dataset'] == 'company_graph.announcements':
                        detail = json.loads(row['detail_json'] or '{}')
                        if (detail.get('provider', 'cninfo') != payload['provider'] or
                                bool(detail.get('download_pdf')) != payload['download_pdf']):
                            continue
                    seen.add(symbol)
                    if row['status'] in {'success', 'empty'}:
                        completed.add(symbol)
        return {'symbols': sorted(symbols - completed), 'remaining_count': len(symbols - completed),
                'completed_count': len(completed), 'unattempted_symbols': sorted(symbols - seen),
                'incomplete_symbols': sorted(seen - completed)}

    def sync(self, plan: dict, progress_callback=None) -> dict:
        requested = plan.get('requested') or {}
        current = self.plan(plan['dataset'], plan.get('symbols'), requested['start_date'], requested['end_date'], plan.get('overlap_days', 30))
        return self.run_plan(current, progress_callback=progress_callback, requested_plan_id=plan.get('plan_id'))

    def run_plan(self, current, *, progress_callback=None, on_result=None, requested_plan_id=None, run_id=None):
        dataset = current['dataset']
        run_id = run_id or ('special_run_' + uuid.uuid4().hex)
        results = []
        for index, item in enumerate(current['items'], 1):
            if progress_callback:
                progress_callback({'current': index - 1, 'total': len(current['items']), 'symbol': item['symbol'], 'dataset': dataset})
            if item['status'] != 'planned':
                attempt = self._start(run_id, dataset, item)
                blocked = {**item, 'attempt_id': attempt, 'status': 'failed', 'rows': 0}
                self._finish(attempt, 'failed', 0, error=item.get('error') or item.get('reason'), detail=blocked)
                results.append(blocked)
                if on_result:
                    on_result(index, blocked)
                continue
            attempt = self._start(run_id, dataset, item)
            try:
                symbol, start, end = item['symbol'], item['start_date'], item['end_date']
                if dataset.startswith('fundamentals.'):
                    frame = self.fundamentals.sync_table(dataset.split('.', 1)[1], [symbol], start_date=start, end_date=end)
                    count = int(pd.to_numeric(frame.get('rows', pd.Series(dtype=int)), errors='coerce').fillna(0).sum())
                    detail = {'date_basis': item['date_basis'], 'file_history_preserved': True}
                elif dataset == 'company_graph.announcements':
                    options = {key: item[key] for key in ('provider', 'download_pdf') if key in item}
                    count, detail = self._announcement_result(symbol, start, end, **options)
                else:
                    result = self.knowledge.sync(dataset.split('.', 1)[1], symbols=[symbol], start_date=start, end_date=end)
                    count, detail = int(result.get('rows') or 0), {'source_type': dataset.split('.', 1)[1]}
                status = 'partial' if detail.get('status') == 'partial' else 'success' if count else 'empty'
                result = {**item, 'attempt_id': attempt, 'status': status, 'rows': count, 'detail': detail}
                if status == 'partial':
                    result['error'] = detail.get('message')
                self._finish(attempt, status, count, error=result.get('error'), detail=result)
            except BaseException as exc:
                if exc.__class__.__name__ == 'JobCancelled':
                    self._finish(attempt, 'interrupted', 0, error='Job cancelled; completed earlier symbols retained')
                    raise
                if not isinstance(exc, Exception):
                    self._finish(attempt, 'interrupted', 0, error='Execution interrupted')
                    raise
                message = redact_text(str(exc))
                result = {**item, 'attempt_id': attempt, 'status': 'failed', 'rows': 0, 'error': message}
                self._finish(attempt, 'failed', 0, error=message, detail=result)
            results.append(result)
            if on_result:
                on_result(index, result)
        failed = sum(i['status'] == 'failed' for i in results)
        empty = sum(i['status'] == 'empty' for i in results)
        status = 'failed' if failed == len(results) and failed else 'partial' if failed or empty or any(i['status'] == 'partial' for i in results) else 'success'
        return {'run_id': run_id, 'dataset': dataset, 'plan_id': current['plan_id'],
                'requested_plan_id': requested_plan_id, 'status': status, 'items': results,
                'rows': sum(i.get('rows', 0) for i in results), 'failed': failed, 'empty': empty,
                'coverage_complete': False, 'warnings': current['warnings']}
