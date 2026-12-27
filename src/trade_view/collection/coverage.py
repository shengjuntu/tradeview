"""Read-only, evidence-based coverage reporting. Min/max is never completeness."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
import json
from typing import Any
from zoneinfo import ZoneInfo

from .catalog import get_dataset
from .client import normalize_date, normalize_code


def record_params(record: dict) -> dict:
    value = record.get('params', record.get('params_json', {}))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            value = {}
    return value if isinstance(value, dict) else {}


def _stamp(record: dict):
    return (record.get('source') == 'network', str(record.get('last_attempt') or record.get('updated_at') or record.get('observed_at') or ''))


def _is_complete(record: dict) -> bool:
    return record.get('complete') in (True, 1, '1', 'true') or record.get('completeness') == 'complete'


def _same_scope(evidence: dict, expected: dict) -> bool:
    # A broader market result covers a selected stock; the reverse does not.
    for key in ('ts_code', 'limit_type', 'market', 'exchange', 'list_status', 'is_open'):
        actual, wanted = evidence.get(key), expected.get(key)
        if actual and actual != wanted:
            return False
        if key in ('limit_type', 'market') and wanted and not actual:
            return False  # Historical unlabelled mixed pools cannot certify a pool.
    day = expected.get('trade_date') or expected.get('cal_date')
    if evidence.get('trade_date'):
        return evidence['trade_date'] == day
    if evidence.get('start_date') and evidence.get('end_date') and day:
        return evidence['start_date'] <= day <= evidence['end_date']
    return not day


class CoverageReport:
    def __init__(self, collection):
        self.collection = collection
        self.repo = collection.repo

    def status(self):
        result = self.collection.status()
        with self.repo._manifest() as db:
            ledger = {row['dataset']: dict(row) for row in db.execute(
                "SELECT dataset,min(last_attempt) AS first_visible_attempt,max(last_attempt) AS last_attempt,"
                "sum(CASE WHEN status='success' AND complete=1 THEN 1 ELSE 0 END) AS verified_partitions,"
                "sum(CASE WHEN status IN ('failed','interrupted') THEN 1 ELSE 0 END) AS failed_partitions,"
                "sum(CASE WHEN status='empty' THEN 1 ELSE 0 END) AS empty_partitions,"
                "sum(CASE WHEN complete=0 THEN 1 ELSE 0 END) AS unverified_partitions "
                "FROM collection_partition GROUP BY dataset").fetchall()}
            starts = {row['dataset']: row['first_recorded_attempt'] for row in db.execute(
                'SELECT dataset,min(created_at) AS first_recorded_attempt FROM collection_run GROUP BY dataset').fetchall()}
        for dataset in result['datasets']:
            dataset.update({'last_attempt': None, 'verified_partitions': 0, 'failed_partitions': 0, 'empty_partitions': 0, 'unverified_partitions': 0})
            dataset.update(ledger.get(dataset['name'], {}))
            dataset['first_recorded_attempt'] = starts.get(dataset['name'])
            dataset['coverage_complete'] = False
            dataset['coverage_policy'] = 'Date bounds are observations; inspect requested scope in the partition ledger.'
        return result

    def _observed(self, dataset: str, start: str | None, end: str | None, ts_code: str | None, selectors: dict):
        spec = get_dataset(dataset)
        filters = {key: value for key, value in selectors.items() if value is not None}
        if spec.date_field and start:
            filters.update(start_date=start, end_date=end)
        if ts_code and 'ts_code' in spec.fields:
            filters['ts_code'] = ts_code
        where, values = self.repo._where(spec, filters)
        with self.repo._lock:
            if spec.date_field:
                result = self.repo.conn.execute(f'SELECT "{spec.date_field}",count(*) FROM collection_{dataset}{where} GROUP BY 1', values).fetchall()
                dates = {str(day): int(count) for day, count in result}
                return {'rows': sum(dates.values()), 'min_date': min(dates) if dates else None,
                        'max_date': max(dates) if dates else None, 'date_field': spec.date_field,
                        'coverage_complete': False}, dates
            count = self.repo.conn.execute(f'SELECT count(*) FROM collection_{dataset}{where}', values).fetchone()[0]
            return {'rows': int(count), 'min_date': None, 'max_date': None,
                    'date_field': None, 'coverage_complete': False}, {}

    def get(self, dataset: str, start_date=None, end_date=None, ts_code=None,
            limit=200, offset=0, status=None, **selectors) -> dict[str, Any]:
        status_filter = status
        spec = get_dataset(dataset)
        if status and status not in {'verified', 'failed', 'interrupted', 'empty', 'pending', 'unknown', 'closed'}:
            raise ValueError('Unsupported coverage status filter')
        if ts_code:
            ts_code = str(ts_code).upper() if dataset == 'limit_cpt_list' else normalize_code(ts_code)
        today = datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d')
        end = normalize_date(end_date or today)
        start = normalize_date(start_date or (datetime.strptime(end, '%Y%m%d') - timedelta(days=29)).strftime('%Y%m%d'))
        days_count = (datetime.strptime(end, '%Y%m%d') - datetime.strptime(start, '%Y%m%d')).days + 1
        if days_count < 1 or days_count > int(self.collection.settings.get('max_range_days', 3660)):
            raise ValueError('Coverage range is invalid or exceeds configured max_range_days')
        validate = dict(selectors)
        if ts_code:
            validate['ts_code'] = ts_code
        if spec.date_field:
            validate.update(start_date=start, end_date=end)
        clean_scope = self.collection.validate(dataset, validate)
        selectors = {key: value for key, value in clean_scope.items() if key not in {'ts_code', 'start_date', 'end_date', 'trade_date'}}
        observed, counts = self._observed(dataset, start if spec.date_field else None, end, ts_code, selectors)
        records = self.repo.partition_records(dataset, ts_code=ts_code,
            start_date=start, end_date=end, full_market_only=not bool(ts_code))
        warnings = ['起止日期仅表示已观察到数据，不表示中间或全市场完整。']
        physical_checks = {}
        if dataset == 'stock_basic':
            items = []
            for row in sorted(records, key=_stamp, reverse=True):
                params = record_params(row)
                if any(params.get(key) != value for key, value in selectors.items()) or (ts_code and params.get('ts_code') != ts_code):
                    continue
                items.append({**row, 'params': params, 'date': None,
                              'status': self._physical_status(dataset, row, physical_checks)[0], 'reason': '按交易所和上市状态核对；这是当前快照，不是历史连续日数据。'})
            summary = dict(Counter(item['status'] for item in items))
            return self._page({'dataset': dataset, 'requested': {'start_date': start, 'end_date': end, 'ts_code': ts_code, **selectors},
                    'observed': observed, 'summary': {**summary, 'total': len(items)}, 'items': items,
                    'total': len(items), 'limit': limit, 'offset': offset, 'warnings': warnings, 'calendar_complete': None}, status_filter, limit, offset)
        calendar_frame = self.repo.export_frame('trade_cal', start_date=start, end_date=end, exchange=selectors.get('exchange') or 'SSE')
        calendar = {str(r['cal_date']): int(r['is_open']) for r in calendar_frame.to_dict('records')} if not calendar_frame.empty else {}
        days = [(datetime.strptime(start, '%Y%m%d') + timedelta(days=i)).strftime('%Y%m%d') for i in range(days_count)]
        calendar_complete = all(day in calendar for day in days)
        if not calendar_complete and dataset != 'trade_cal':
            warnings.append('交易日历不完整：未核实的日期不会按周末规则猜测休市，也不会直接标为漏采。')
        indexed = {}
        ranged = []
        for record in records:
            params = record_params(record)
            pair = (record, params)
            if params.get('trade_date'):
                indexed.setdefault(params['trade_date'], []).append(pair)
            elif params.get('start_date'):
                ranged.append(pair)
        result = []
        for day in days:
            expected = self._expected(dataset, day, ts_code, selectors)
            applicable = indexed.get(day, []) + ranged
            states = []
            for partition in expected:
                candidates = [row for row, params in applicable if _same_scope(params, partition)]
                latest = max(candidates, key=_stamp) if candidates else None
                evidence_status, gap = self._physical_status(dataset, latest, physical_checks)
                states.append({'params': partition, 'record': latest, 'status': evidence_status, 'storage_gap': gap})
            # Present the worst unresolved component and preserve the exact retry scope.
            priority = {'failed': 0, 'interrupted': 0, 'pending': 1, 'unknown': 2, 'empty': 3, 'verified': 4}
            chosen = min(states, key=lambda item: priority.get(item['status'], 2))
            status = chosen['status']
            if dataset != 'trade_cal' and calendar.get(day) == 0 and not counts.get(day):
                status, reason = 'closed', '本地交易日历确认休市，无需下载。'
            elif status == 'verified':
                sources = sorted({str(s['record'].get('source', 'network')) for s in states if s['record']})
                reason = f'当前请求范围的 {len(states)} 个分区均有成功完整证据；来源：' + ','.join(sources)
            elif status in {'failed', 'interrupted'}:
                reason = '最近一次尝试失败或中断；已有历史数据不因此消失，需重试该范围。'
            elif status == 'empty':
                reason = '接口曾返回空结果；不能直接判定为停牌或已完整，旧记录保留，按重查策略再次核实。'
            elif chosen.get('storage_gap'):
                reason = '采集日志曾成功，但当前标准库存储行数不足；不能认定覆盖完整，需要修复重采。'
            elif counts.get(day):
                reason = f'本地观察到 {counts[day]} 行，但缺少当前请求范围的完整采集证据。'
            elif calendar.get(day) == 1:
                status = 'pending'
                reason = '已确认交易日但尚无该范围成功证据，可能漏采/停牌/未入库，需要补查。'
            else:
                reason = '没有当前范围的成功证据，且交易日历未核实；状态未知。'
            evidence = chosen.get('record') or {}
            result.append({'date': day, 'ts_code': ts_code, 'status': status, 'reason': reason,
                           'rows': counts.get(day, 0), 'source': evidence.get('source'),
                           'last_attempt': evidence.get('last_attempt'), 'last_success': evidence.get('last_success'),
                           'error': evidence.get('error'), 'params': chosen['params'],
                           'verified_partitions': sum(s['status'] == 'verified' for s in states),
                           'expected_partitions': len(states), 'coverage_complete': status == 'verified', 'storage_gap': chosen.get('storage_gap', False),
                           'parts': [{**s['params'], 'status': s['status'], 'error': (s['record'] or {}).get('error')} for s in states]})
        summary = dict(Counter(row['status'] for row in result))
        for status in ('verified', 'failed', 'empty', 'pending', 'unknown', 'closed', 'repair'):
            summary.setdefault(status, 0)
        summary['interrupted'] = summary.get('interrupted', 0)
        summary['failed'] += summary['interrupted']
        summary['total'] = len(result)
        summary['observed_dates'] = len(counts)
        summary['missing'] = summary['pending']
        return self._page({'dataset': dataset, 'requested': {'start_date': start, 'end_date': end, 'ts_code': ts_code, **selectors},
                'observed': observed, 'summary': summary, 'items': result,
                'total': len(result), 'limit': limit, 'offset': offset, 'warnings': warnings,
                'calendar_complete': calendar_complete}, status_filter, limit, offset)

    def _physical_status(self, dataset, record, cache):
        status = self._status(record)
        if status != 'verified' or not record or not int(record.get('rows') or 0):
            return status, False
        params = record_params(record)
        key = json.dumps(params, sort_keys=True, ensure_ascii=False)
        if key not in cache:
            cache[key] = self.repo.partition_rows(dataset, params)
        gap = cache[key] < int(record.get('rows') or 0)
        return ('unknown' if gap else status), gap

    @staticmethod
    def _page(result, status, limit, offset):
        items = result['items']
        result['unfiltered_total'] = len(items)
        if status:
            statuses = {'unknown', 'pending'} if status == 'unknown' else {'failed', 'interrupted'} if status == 'failed' else {status}
            items = [item for item in items if item.get('status') in statuses]
        result.update(items=items[offset:offset+limit], total=len(items), filtered_status=status)
        return result

    @staticmethod
    def _status(record):
        if not record:
            return 'unknown'
        status = record.get('status', record.get('last_status'))
        if status in {'failed', 'interrupted', 'running', 'queued'}:
            return status if status in {'failed', 'interrupted'} else 'pending'
        if status == 'empty':
            return 'empty'
        if status == 'success' and _is_complete(record):
            return 'verified'
        return 'unknown'

    @staticmethod
    def _expected(dataset, day, code, selectors):
        base = {'trade_date': day}
        if code:
            base['ts_code'] = code
        if dataset == 'trade_cal':
            return [{'cal_date': day, 'exchange': selectors.get('exchange') or 'SSE'}]
        if dataset == 'limit_list_ths':
            return [{**base, 'limit_type': pool, 'market': market}
                    for pool in ([selectors['limit_type']] if selectors.get('limit_type') else ['涨停池', '连扳池', '炸板池', '跌停池', '冲刺涨停'])
                    for market in ([selectors['market']] if selectors.get('market') else ['HS', 'GEM', 'STAR'])]
        if dataset == 'limit_list_d':
            return [{**base, 'limit_type': pool} for pool in ([selectors['limit_type']] if selectors.get('limit_type') else ['U', 'D', 'Z'])]
        return [base]
