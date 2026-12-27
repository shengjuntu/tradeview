"""Network-free incremental planning from exact persisted partition evidence.

Rows establish only their own unique-key observations. A single stock/date can
never certify that the corresponding full-market partition was downloaded.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time
from typing import Any

from .repository import normalize_partition_params

DAY_KEY_DATASETS = {'daily', 'adj_factor', 'daily_basic', 'stk_limit'}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _groups(days: list[str]) -> list[tuple[str, str]]:
    output: list[tuple[str, str]] = []
    for day in sorted(set(days)):
        if output and datetime.strptime(day, '%Y%m%d') - datetime.strptime(output[-1][1], '%Y%m%d') == timedelta(days=1):
            output[-1] = (output[-1][0], day)
        else:
            output.append((day, day))
    return output


def _covers(dataset: str, evidence: dict, desired: dict) -> bool:
    """Can evidence for a complete wider scope satisfy the narrower request?"""
    observed = evidence.get('params') or {}
    if not observed:
        return False
    for name, value in observed.items():
        if name in {'start_date', 'end_date'}:
            day = desired.get('trade_date')
            if not day:
                return observed == desired
            if name == 'start_date' and day < value or name == 'end_date' and day > value:
                return False
        elif name == 'ts_code':
            if desired.get(name) != value:
                return False
        elif desired.get(name) != value:
            return False
    # stock_basic exchange/status snapshots do not establish which exchange or
    # status an arbitrary requested symbol belongs to without further evidence.
    if dataset == 'stock_basic' and desired.get('ts_code') and not observed.get('ts_code'):
        return all(desired.get(k) == observed.get(k) for k in ('exchange', 'list_status'))
    return True


def _item(params: dict, reason: str, record: dict | None = None) -> dict:
    return {'params': params, 'reason': reason,
            'previous_status': (record or {}).get('status'),
            'source': (record or {}).get('source'),
            'last_success': (record or {}).get('last_success')}


def _calendar_frame(service, filters):
    # A short-lived read-only cache keeps large existing-symbol previews from
    # repeatedly deserializing the same few thousand calendar rows. Every
    # network calendar write invalidates it in CollectionService.
    key = tuple(sorted(filters.items()))
    cache = getattr(service, '_planning_calendar_cache', None)
    if cache is None:
        cache = service._planning_calendar_cache = {}
    entry = cache.get(key)
    if entry and time.monotonic() - entry[0] < 5:
        return entry[1]
    frame = service.repo.export_frame('trade_cal', **filters)
    cache[key] = (time.monotonic(), frame)
    if len(cache) > 32:
        oldest = min(cache, key=lambda k: cache[k][0])
        cache.pop(oldest, None)
    return frame


def build_plan(service, dataset: str, params: dict, *, overlap_days: int = 5,
               refresh_reference: bool = False, retry_empty_days: int = 1) -> dict:
    clean = service.validate(dataset, params)
    if not 0 <= int(overlap_days) <= 60:
        raise ValueError('overlap_days must be between 0 and 60 trading days')
    if not 0 <= int(retry_empty_days) <= 365:
        raise ValueError('retry_empty_days must be between 0 and 365 days')
    overlap_days, retry_empty_days = int(overlap_days), int(retry_empty_days)
    now = _now()
    records = service.repo.partition_records(dataset, ts_code=clean.get('ts_code'),
                                             start_date=clean.get('trade_date') or clean.get('start_date'),
                                             end_date=clean.get('trade_date') or clean.get('end_date'),
                                             full_market_only=not bool(clean.get('ts_code')))
    date_records: dict[str, list[dict]] = {}
    wide_records = []
    for record in records:
        day = (record.get('params') or {}).get('trade_date')
        if day:
            date_records.setdefault(day, []).append(record)
        else:
            wide_records.append(record)
    partitions: list[dict] = []
    skipped: list[dict] = []
    dependencies: list[dict] = []
    closed = 0
    reference_ttl = timedelta(hours=max(0, float(service.settings.get('reference_ttl_hours', 24))))
    candidates: list[dict] = []
    recent: set[str] = set()

    if dataset == 'stock_basic':
        candidates, closed = service._partitions(dataset, clean)
    elif dataset == 'trade_cal':
        # A calendar row is uniquely identified by exchange+cal_date. An exact
        # observed date is enough here, unlike whole-market price coverage.
        days = service._dates(clean['start_date'], clean['end_date'])
        exchange = clean.get('exchange', 'SSE')
        cached = _calendar_frame(service, {'start_date': clean['start_date'], 'end_date': clean['end_date'], 'exchange': exchange})
        known = set(cached['cal_date'].astype(str)) if not cached.empty else set()
        missing = days if refresh_reference else [d for d in days if d not in known]
        for first, last in _groups(missing):
            groups, _ = service._partitions(dataset, {**clean, 'exchange': exchange, 'start_date': first, 'end_date': last})
            candidates.extend(groups)
        for first, last in _groups([d for d in days if d not in set(missing)]):
            skipped.append(_item({'exchange': exchange, 'start_date': first, 'end_date': last}, 'cached_calendar'))
    else:
        if clean.get('trade_date'):
            # An explicit date remains a valid request without a cached
            # calendar. Only an explicitly known closed day is skipped.
            dates = [clean['trade_date']]
            cached = _calendar_frame(service, {'trade_date': dates[0], 'exchange': 'SSE'})
            known_closed = not cached.empty and not bool(int(cached.iloc[0]['is_open']))
            if known_closed:
                dates = []
                closed = 1
        else:
            days = service._dates(clean['start_date'], clean['end_date'])
            cached = _calendar_frame(service, {'start_date': clean['start_date'], 'end_date': clean['end_date'], 'exchange': 'SSE'})
            known = {str(r['cal_date']): bool(int(r['is_open'])) for r in cached.to_dict('records')}
            missing = [d for d in days if d not in known]
            if missing:
                dependencies = [{'dataset': 'trade_cal', 'params': {'exchange': 'SSE', 'start_date': first, 'end_date': last}}
                                for first, last in _groups(missing)]
                return _result(dataset, clean, [], [], dependencies, overlap_days, retry_empty_days,
                               sum(not opened for opened in known.values()), blocked=True)
            dates = [d for d in days if known[d]]
            closed = len(days) - len(dates)
        recent = set(dates[-overlap_days:]) if overlap_days else set()
        common = {k: v for k, v in clean.items() if k not in {'start_date', 'end_date', 'trade_date'}}
        for day in dates:
            daily, _ = service._partitions(dataset, {**common, 'trade_date': day})
            candidates.extend(daily)

    if len(candidates) > int(service.settings.get('max_partitions', 15000)):
        raise ValueError('Partition count exceeds the configured collection limit')

    physical_counts: dict[tuple, int] = {}
    for desired in candidates:
        desired = normalize_partition_params(dataset, desired)
        likely = date_records.get(desired.get('trade_date'), []) + wide_records
        matches = [r for r in likely if _covers(dataset, r, desired)]
        matches.sort(key=lambda r: (r.get('source') == 'network', r.get('last_attempt') or '',
                                    r.get('status') in {'failed', 'interrupted', 'running', 'cancelled'},
                                    r.get('last_success') or ''), reverse=True)
        record = matches[0] if matches else None
        if not record:
            partitions.append(_item(desired, 'missing'))
            continue
        last_attempt = _timestamp(record.get('last_attempt'))
        status = record.get('status')
        if status in {'failed', 'interrupted', 'cancelled', 'running'}:
            partitions.append(_item(desired, 'retry_' + status, record))
        elif dataset == 'stock_basic' and refresh_reference:
            partitions.append(_item(desired, 'refresh_reference', record))
        elif status == 'empty':
            if desired.get('trade_date') in recent:
                partitions.append(_item(desired, 'repair_overlap', record))
            elif last_attempt and now - last_attempt < timedelta(days=retry_empty_days):
                skipped.append(_item(desired, 'cached_empty', record))
            else:
                partitions.append(_item(desired, 'retry_empty', record))
        elif status == 'success' and bool(record.get('complete')):
            expected_rows = int(record.get('rows') or 0)
            evidence_params = record.get('params') or {}
            scope_key = tuple(sorted(evidence_params.items()))
            if expected_rows > 0:
                if scope_key not in physical_counts:
                    physical_counts[scope_key] = service.repo.partition_rows(dataset, evidence_params)
                if physical_counts[scope_key] < expected_rows:
                    missing = _item(desired, 'storage_gap', record)
                    missing.update(expected_rows=expected_rows, stored_rows=physical_counts[scope_key])
                    partitions.append(missing)
                    continue
            if dataset == 'stock_basic' and (not last_attempt or now - last_attempt >= reference_ttl):
                partitions.append(_item(desired, 'reference_expired', record))
            elif desired.get('trade_date') in recent:
                partitions.append(_item(desired, 'repair_overlap', record))
            else:
                skipped.append(_item(desired, 'verified', record))
        else:
            partitions.append(_item(desired, 'observed_incomplete', record))
    return _result(dataset, clean, partitions, skipped, dependencies, overlap_days, retry_empty_days, closed)


def _result(dataset, params, partitions, skipped, dependencies, overlap_days, retry_empty_days, closed, blocked=False):
    reasons = [p['reason'] for p in partitions]
    summary = {
        'total_partitions': len(partitions) + len(skipped), 'download_partitions': len(partitions),
        'skipped_verified': sum(p['reason'] in {'verified', 'cached_calendar'} for p in skipped),
        'skipped_empty': sum(p['reason'] == 'cached_empty' for p in skipped),
        'repair_partitions': reasons.count('repair_overlap'), 'new_partitions': reasons.count('missing'),
        'retry_partitions': sum(r.startswith('retry_') for r in reasons), 'storage_gap_partitions': reasons.count('storage_gap'), 'closed_days': closed,
        'dependency_requests': len(dependencies),
    }
    return {'dataset': dataset, 'params': params, 'status': 'blocked' if blocked else 'ready',
            'partitions': partitions, 'skipped': skipped, 'dependencies': dependencies,
            'summary': summary, 'overlap_days': overlap_days, 'retry_empty_days': retry_empty_days,
            'coverage_policy': 'Exact complete partition evidence; stock observations never certify full-market coverage.'}
