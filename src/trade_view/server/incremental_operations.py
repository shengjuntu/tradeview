"""Observable incremental workflows over existing, explicitly adopted storage."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone

import pandas as pd

from trade_view.common.symbols import normalize_ts_code
from trade_view.data.storage import standardize_daily_bar


def adopted_daily_frame(legacy, path: Path, old: pd.DataFrame) -> pd.DataFrame:
    """Convert only a hash-matched, explicitly confirmed v4 file; backup first."""
    relative = str(path.relative_to(legacy.data_dir)).replace('\\', '/')
    proof = legacy.adoption_for_file(relative)
    if not proof or proof.get('policy') != 'v4_tushare_native':
        raise ValueError('旧日线单位未确认；请先在数据台账盘点并选择原v4 Tushare格式接管，不需要删除或重下历史。')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if proof.get('sha256') != digest:
        raise ValueError('旧日线自接管后已变化，请重新盘点接管；原文件保留。')
    symbol = path.stem
    name = old.iloc[-1].get('name')
    name = str(name) if name is not None and pd.notna(name) else symbol
    converted = standardize_daily_bar(old, symbol, name, 'tushare',
                                     adjustment='unadjusted', volume_multiplier=100.0,
                                     amount_multiplier=1000.0, volume_unit='shares', amount_unit='CNY')
    backup = legacy.data_dir / 'runtime' / 'legacy_backups' / 'daily' / f'{symbol}_{digest[:16]}.parquet'
    backup.parent.mkdir(parents=True, exist_ok=True)
    if backup.exists():
        if hashlib.sha256(backup.read_bytes()).hexdigest() != digest:
            raise ValueError('旧日线备份校验冲突，原文件保留。')
    else:
        shutil.copy2(path, backup)
    log = legacy.data_dir / 'runtime' / 'legacy_daily_migrations.jsonl'
    with log.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps({'path': relative, 'sha256': digest,
                                 'backup': str(backup.relative_to(legacy.data_dir)),
                                 'at': datetime.now(timezone.utc).isoformat(), 'rows': len(old)}, ensure_ascii=False) + '\n')
    return converted


class IncrementalOperations:
    def __init__(self, collection, operations, legacy, specialized):
        self.collection = collection
        self.operations = operations
        self.legacy = legacy
        self.specialized = specialized

    def plan(self, payload: dict) -> dict:
        dataset = payload['dataset']
        params = self.collection.validate(dataset, payload.get('params') or {})
        opts = {k: payload.get(k, default) for k, default in [('overlap_days', 5), ('retry_empty_days', 1), ('refresh_reference', False)]}
        if payload.get('universe', 'requested') != 'existing_symbols':
            return self._plan_labels(self.collection.plan_incremental(dataset, params, **opts))
        if dataset != 'daily' or params.get('ts_code'):
            raise ValueError('已有股票逐只续采适用于daily，且不要同时填写单股票代码。')
        with self.collection.repo._lock:
            symbols = [row[0] for row in self.collection.repo.conn.execute('SELECT DISTINCT ts_code FROM collection_daily ORDER BY ts_code').fetchall()]
        if not symbols:
            raise ValueError('尚无已接管的日线，请先盘点并接管已有目录，或选择请求范围采集。')
        if len(symbols) > 15000:
            raise ValueError('已有股票数量超过单次规划限制，请分批指定股票。')
        summary = defaultdict(int)
        parts, dependencies, warnings = [], {}, []
        max_downloads = int(self.collection.settings.get('max_incremental_partitions', 100000))
        for symbol in symbols:
            plan = self.collection.plan_incremental(dataset, {**params, 'ts_code': symbol}, **opts)
            for key, value in plan.get('summary', {}).items():
                if isinstance(value, (int, float)):
                    summary[key] += int(value)
            for item in plan.get('partitions', []):
                parts.append(item)
                if len(parts) > max_downloads:
                    raise ValueError('本次需补查分区过多，请缩小日期范围后分批执行。')
            for dep in plan.get('dependencies', []):
                dependencies[json.dumps(dep, sort_keys=True)] = dep
        # When many existing stocks require the same day, fetch one bounded
        # market snapshot instead of issuing thousands of identical day calls.
        grouped = defaultdict(list)
        for item in parts:
            grouped[item['params'].get('trade_date')].append(item)
        effective = []
        threshold = max(2, int(self.collection.settings.get('batch_day_threshold', 20)))
        for day, items in sorted(grouped.items()):
            if day and len(items) >= threshold:
                effective.append({'params': {'trade_date': day}, 'reason': 'batch_existing_symbols',
                                  'requested_symbols': len(items), 'source': 'planned'})
            else:
                effective.extend(items)
        summary['planned'] = len(effective)
        summary['download_partitions'] = len(effective)
        summary['existing_symbols'] = len(symbols)
        summary['batch_saved_requests'] = len(parts) - len(effective)
        warnings.append('已有股票历史按股票与日期证据复用；中间缺日仍可能是停牌，补查空返回单独记录。批量日请求可能同时获得其他股票。')
        return self._plan_labels({'dataset': dataset, 'params': params, 'universe': 'existing_symbols',
                'status': 'blocked' if dependencies else 'ready', 'summary': dict(summary),
                'partitions': effective, 'dependencies': list(dependencies.values()),
                'warnings': warnings, 'overlap_days': opts['overlap_days']})

    @staticmethod
    def _plan_labels(plan):
        summary = plan.setdefault('summary', {})
        summary['planned'] = summary.get('download_partitions', len(plan.get('partitions', [])))
        summary['repair'] = summary.get('repair_partitions', 0)
        summary['failed'] = summary.get('retry_partitions', 0)
        summary['missing'] = summary.get('new_partitions', 0) + sum(item.get('reason') == 'storage_gap' for item in plan.get('partitions', []))
        summary['unknown'] = sum(item.get('reason') == 'observed_incomplete' for item in plan.get('partitions', []))
        return plan

    def run(self, jm, job_id: str, payload: dict) -> dict:
        dataset = payload['dataset']
        params = self.collection.validate(dataset, payload.get('params') or {})
        def progress(message):
            jm.check_cancelled(job_id)
            match = re.search(r': (\d+)/(\d+)', str(message))
            jm.set_progress(job_id, int(match[1]) - 1 if match else 0,
                            total=int(match[2]) if match else None,
                            current_item=dataset, message=str(message))
        if payload.get('universe', 'requested') == 'existing_symbols':
            plan = self.plan(payload)
            for dependency in plan.get('dependencies', []):
                jm.check_cancelled(job_id)
                result = self.collection.sync(dependency['dataset'], dependency['params'], progress_callback=progress)
                if result['status'] != 'success':
                    return {'status': 'failed', 'dependency': result, 'plan': plan}
            plan = self.plan(payload)
            if plan.get('status') == 'blocked':
                return {'status': 'failed', 'dataset': dataset, 'plan': plan, 'error': '交易日历仍不完整，未执行采集或物化；请核对前置依赖。'}
            results = []
            for i, item in enumerate(plan['partitions'], 1):
                jm.check_cancelled(job_id)
                result = self.collection.sync(dataset, item['params'], progress_callback=progress)
                results.append(result)
                jm.record_item(job_id, i, f'{dataset}:{item["params"]}', result['status'], rows=result.get('rows', 0), detail=result)
                jm.set_progress(job_id, i, total=len(plan['partitions']), current_item=dataset)
            failed = sum(result['status'] == 'failed' for result in results)
            partial = sum(result['status'] == 'partial' for result in results)
            result = {'status': 'failed' if results and failed == len(results) else 'partial' if failed or partial else 'success',
                      'dataset': dataset, 'mode': 'incremental', 'plan': plan,
                      'rows': sum(r.get('rows', 0) for r in results),
                      'items': [item for r in results for item in r.get('items', [])],
                      'summary': plan['summary']}
        else:
            result = self.collection.sync_incremental(dataset, params,
                overlap_days=payload.get('overlap_days', 5), retry_empty_days=payload.get('retry_empty_days', 1),
                refresh_reference=payload.get('refresh_reference', False), progress_callback=progress)
            for i, item in enumerate(result.get('items', []), 1):
                jm.record_item(job_id, i, str(item.get('params', {})), item.get('status', 'unknown'), rows=item.get('rows', 0), detail=item)
        jm.check_cancelled(job_id)
        try:
            if result.get('status') == 'success':
                result['projection'] = self.operations.materialize(dataset, params)
            else:
                # Materialize successful narrow partitions only; never describe
                # an unfinished full range as current in the research interface.
                projected = []
                for item in result.get('items', []):
                    if item.get('status') == 'success':
                        projected.append(self.operations.materialize(dataset, item['params']))
                result['projection'] = {'status': 'partial', 'items': projected}
        except Exception as exc:
            result['projection'] = {'status': 'failed', 'error': str(exc)}
            result['status'] = 'partial' if result.get('rows') else 'failed'
        items = result.get('items', [])
        summary = result.get('summary', {})
        jm.set_progress(job_id, len(items), total=len(items), current_item=dataset,
                        success_count=sum(item.get('status') == 'success' for item in items),
                        failed_count=sum(item.get('status') == 'failed' for item in items),
                        skipped_count=int(summary.get('skipped_verified', 0)) + int(summary.get('skipped_empty', 0)),
                        message=f"增量处理结束：{result.get('status')}；本次请求{len(items)}个分区")
        return result

    def scan(self, jm, job_id, payload):
        jm.set_progress(job_id, 0, total=1, message='扫描真实旧目录，不访问上游')
        def progress(message):
            jm.check_cancelled(job_id)
            jm.set_progress(job_id, 0, total=1, message=str(message))
        result = self.legacy.scan(progress_callback=progress)
        jm.check_cancelled(job_id)
        jm.set_progress(job_id, 1, total=1, message='目录盘点已完成')
        return {'status': 'partial' if result.get('status') == 'partial' else 'success', 'inventory': result}

    def adopt(self, jm, job_id, payload):
        def progress(message):
            jm.check_cancelled(job_id)
            jm.set_progress(job_id, 0, message=str(message))
        result = self.legacy.adopt(payload.get('datasets'), daily_policy=payload.get('daily_policy', 'verified_only'), progress_callback=progress)
        total = int(result.get('files_adopted', 0)) + int(result.get('files_failed', 0)) + int(result.get('files_empty', 0))
        jm.set_progress(job_id, total, total=total, success_count=result.get('files_adopted', 0), failed_count=result.get('files_failed', 0), skipped_count=result.get('files_empty', 0), message='旧数据接管结束，逐文件结果可在台账查看')
        return result

    def specialized_run(self, jm, job_id, payload):
        def progress(message):
            jm.check_cancelled(job_id)
            jm.set_progress(job_id, 0, message=str(message))
        result = self.specialized.sync(payload['plan'], progress_callback=progress)
        for i, item in enumerate(result.get('items', []), 1):
            jm.record_item(job_id, i, str(item.get('symbol') or item.get('dataset')), item.get('status', 'unknown'), rows=item.get('rows', 0), detail=item)
        total = len(result.get('items', []))
        jm.set_progress(job_id, total, total=total, failed_count=result.get('failed', 0), skipped_count=result.get('empty', 0), message='专用数据续采结束，逐股票请求范围和失败原因已记录')
        return result

    def scoped_run(self, jm, job_id, payload):
        scope = dict(payload)
        batch_id = scope.pop('resume_of', job_id)
        plan = self.specialized.exact_scope(**scope)
        total = len(plan['items'])
        counts = {'success': 0, 'failed': 0, 'empty': 0, 'partial': 0}

        def progress(event):
            jm.set_progress(job_id, event['current'], total=total, current_item=event['symbol'],
                            message=f"采集 {event['dataset']} · {event['symbol']}")

        def record(index, item):
            status = item['status']
            counts[status] += 1
            scope = f"{item['symbol']} · {item['start_date']}–{item['end_date']}"
            jm.record_item(job_id, index, scope, status, rows=item['rows'], message=item.get('error') or status, detail=item)
            jm.set_progress(job_id, index, total=total, current_item=item['symbol'],
                            success_count=counts['success'], failed_count=counts['failed'] + counts['partial'],
                            skipped_count=counts['empty'], message=scope)

        return self.specialized.run_plan(plan, progress_callback=progress, on_result=record, run_id=batch_id)
