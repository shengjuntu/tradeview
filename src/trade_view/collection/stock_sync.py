"""Date-free daily A-share collection for the stock workspace."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from .client import TushareClient, normalize_date

CHINA_TIME = timezone(timedelta(hours=8))
INITIAL_WINDOW_DAYS = 90
PUBLICATION_HOUR = 15


def _date(value: str) -> date:
    return datetime.strptime(value, '%Y%m%d').date()


def _key(day: date) -> str:
    return day.strftime('%Y%m%d')


def _cached_calendar(collection, start: str, end: str) -> dict[str, bool]:
    repo = collection.repo
    with repo._lock:
        rows = repo.conn.execute(
            """SELECT cal_date,is_open FROM collection_trade_cal
               WHERE exchange='SSE' AND cal_date BETWEEN ? AND ?""", [start, end],
        ).fetchall()
    return {day: bool(opened) for day, opened in rows if opened in (0, 1)}


def stock_publication_date(now: datetime | None = None) -> date:
    """Latest civil date eligible for post-close quotes on the Shanghai clock."""
    clock = now or datetime.now(CHINA_TIME)
    if clock.tzinfo is not None:
        clock = clock.astimezone(CHINA_TIME)
    return clock.date() - timedelta(days=int(clock.hour < PUBLICATION_HOUR))


def stock_sync_window(collection, *, now: datetime | None = None) -> dict:
    """Cheap local preview; never interpret an unobserved holiday as a session."""
    end = stock_publication_date(now)
    initial_start = end - timedelta(days=INITIAL_WINDOW_DAYS - 1)
    start = collection.repo.stock_sync_baseline(_key(initial_start), _key(end))
    # A known open day is the target only if all days after it are known closed.
    recent = _cached_calendar(collection, _key(end - timedelta(days=30)), _key(end))
    cursor = end
    while recent.get(_key(cursor)) is False:
        cursor -= timedelta(days=1)
    target = _key(cursor) if recent.get(_key(cursor)) else None
    return {'start_date': start, 'end_date': _key(end), 'target_trade_date': target,
            'initial_window_days': INITIAL_WINDOW_DAYS, 'publication_hour': PUBLICATION_HOUR,
            'timezone': 'Asia/Shanghai'}


def _calendar_requests(start: str, end: str, known: dict, limit: int):
    """Fetch only missing contiguous calendar dates, with bounded upstream calls."""
    cursor, last = _date(start), _date(end)
    while cursor <= last:
        if _key(cursor) in known:
            cursor += timedelta(days=1)
            continue
        first = cursor
        cursor += timedelta(days=1)
        while cursor <= last and (cursor - first).days < limit and _key(cursor) not in known:
            cursor += timedelta(days=1)
        yield _key(first), _key(cursor - timedelta(days=1))


def _error(result: dict, fallback: str) -> str:
    return (result.get('error') or next((i['error'] for i in result.get('items', [])
                                        if i.get('error')), None) or fallback)


def _source_error(collection) -> str:
    variable = str(collection.settings.get('token_env', 'TUSHARE_TOKEN'))
    return f'行情源未配置。请在 Trade-View 服务端设置 {variable} 并重启服务。'


STAGE_LABELS = {'stock_basic': '股票清单', 'calendar': '交易日历', 'daily': '每日行情', 'daily_basic': '每日指标'}
EXCHANGES = ('SSE', 'SZSE', 'BSE')


def _stage(name):
    return {'id': name, 'stage': name, 'status': 'skipped', 'rows': 0, 'attempted': 0, 'skipped': 0,
            'message': '不在本次重试范围内', 'failed_items': []}


def _stage_checkpoint(jm, job_id, stage):
    detail = {key: value for key, value in stage.items() if key not in ('days', 'pending_dates')}
    if stage['status'] == 'running':
        detail['failed_count'] = len(stage['failed_items'])
        detail.pop('failed_items', None)
    jm.record_item(job_id, tuple(STAGE_LABELS).index(stage['stage']) + 1, stage['stage'],
                   stage['status'], rows=stage['rows'], message=stage['message'], detail=detail)


def _begin_stage(jm, job_id, stage):
    stage.update(status='running', message=f"正在核对{STAGE_LABELS[stage['stage']]}")
    jm.set_progress(job_id, 0, current_item=stage['stage'], message=stage['message'])
    _stage_checkpoint(jm, job_id, stage)


def _fail(stage, scope, error):
    stage['failed_items'].append({**scope, 'error': error})
    stage.setdefault('error', error)


def _sync_master(collection, jm, job_id, stage, exchanges, *, refresh=None):
    successes = 0
    for exchange in exchanges:
        jm.check_cancelled(job_id)
        scope = {'exchange': exchange, 'list_status': 'L'}
        if refresh is not None and exchange not in refresh:
            stage['skipped'] += 1
            continue
        plan = collection.plan_incremental('stock_basic', scope, retry_empty_days=0,
                                           refresh_reference=refresh is not None)
        if not plan['partitions']:
            stage['skipped'] += 1
            continue
        if not collection.client.configured:
            _fail(stage, scope, _source_error(collection))
            continue
        jm.set_progress(job_id, stage['attempted'] + stage['skipped'], total=len(exchanges),
                        current_item=exchange, message=f'正在更新 {exchange} 上市股票清单')
        stage['attempted'] += 1
        response = collection.sync('stock_basic', scope)
        if response['status'] == 'success' and response['rows'] > 0:
            stage['rows'] += response['rows']
            successes += 1
        else:
            _fail(stage, scope, _error(response, '该交易所股票清单返回空数据'))
        _stage_checkpoint(jm, job_id, stage)
    stage['status'] = 'success'
    if stage['failed_items']:
        stage['status'] = 'partial' if successes or stage['skipped'] else 'failed'
    stage['message'] = f"股票清单写入 {stage['rows']} 条，复用 {stage['skipped']} 个交易所，失败 {len(stage['failed_items'])} 个"


def _sync_calendar(collection, jm, job_id, stage, known, start, end):
    stage['skipped'] = len(known)
    limit = max(1, min(366, int(collection.settings.get('max_range_days', 3660))))
    requests = list(_calendar_requests(start, end, known, limit))
    for i, (first, last) in enumerate(requests):
        jm.check_cancelled(job_id)
        scope = {'start_date': first, 'end_date': last}
        error = None
        if not collection.client.configured:
            error = _source_error(collection)
        else:
            jm.set_progress(job_id, i, total=len(requests), current_item=last, message=f'补齐交易日历 {first} 至 {last}')
            stage['attempted'] += 1
            response = collection.sync('trade_cal', {'exchange': 'SSE', **scope})
            if response['status'] == 'success':
                saved = _cached_calendar(collection, first, last)
                known.update(saved)
                stage['rows'] += len(saved)
                if len(saved) != (_date(last) - _date(first)).days + 1:
                    error = '采集完成后的交易日历仍有缺日'
            else:
                error = _error(response, '交易日历尚未返回')
        if error:
            _fail(stage, scope, error)
            for later_start, later_end in requests[i + 1:]:
                _fail(stage, {'start_date': later_start, 'end_date': later_end}, '前一段日历读取失败，此段尚未采集')
            break
    if stage['failed_items']:
        stage['status'] = 'partial' if stage['rows'] or stage['skipped'] else 'failed'
        stage['message'] = '交易日历缺日，行情同步等待补齐日历'
    else:
        stage.update(status='success', message=f"日历写入 {stage['rows']} 天，复用 {stage['skipped']} 天")


def _sync_daily(collection, jm, job_id, stage, start, end, open_days, *, recheck=None, priority=None):
    dataset = stage['stage']
    label = STAGE_LABELS[dataset]
    stage.update(days=[], downloaded_days=0, failed_days=0, empty_days=0, pending_days=len(open_days), skipped_days=0)
    verified = collection.repo.verified_stock_days(dataset, start, end)
    missing = []
    for day in open_days:
        if day in verified and day != recheck:
            stage['days'].append({'trade_date': day, 'status': 'skipped', 'rows': verified[day]})
        else:
            missing.append(day)
    skipped = stage['skipped_days'] = stage['skipped'] = len(open_days) - len(missing)
    stage['pending_days'] = len(missing)
    stage['pending_dates'] = list(missing)
    jm.set_progress(job_id, skipped, total=len(open_days), skipped_count=skipped, message=f'已核对实际入库的{label}')
    if missing and not collection.client.configured:
        stage.update(status='failed', message=f'无法开始{label}下载', error=_source_error(collection))
        return
    previous = collection.repo.partition_records(dataset, start_date=start, end_date=end, full_market_only=True)
    deferred = {row['trade_date'] for row in previous if row['status'] in {'failed', 'empty'}}
    # Give never-attempted dates a turn when several adjacent dates keep failing.
    missing.sort(key=lambda day: (day != priority, day in deferred))
    consecutive_failures = 0
    for position, day in enumerate(missing, 1):
        jm.check_cancelled(job_id)
        jm.set_progress(job_id, skipped + position - 1, total=len(open_days), current_item=day,
                        message=f'正在同步 {day} 全市场{label}')
        params = {'trade_date': day}
        stage['attempted'] += 1
        response = collection.sync(dataset, params)
        item = {'stage': dataset, 'trade_date': day, 'status': response['status'], 'rows': 0}
        if response['status'] == 'success':
            stored = collection.repo.partition_rows(dataset, params)
            if stored == response['rows'] and stored > 0:
                item['rows'] = stored
                stage['rows'] += stored
                stage['downloaded_days'] += 1
            else:
                item.update(status='failed', error='下载记录与实际入库行数不一致')
                collection.repo.record_partition(dataset, params, 'failed', complete=False,
                                                 run_id=response.get('run_id'), error=item['error'])
        elif response.get('empty'):
            item.update(status='empty', error='交易日行情源返回空数据，下次同步会再次查询')
            stage['empty_days'] += 1
        else:
            item.update(status='failed', error=_error(response, '行情源请求失败'))
        if item['status'] == 'failed':
            stage['failed_days'] += 1
        consecutive_failures = 0 if item['status'] == 'success' else consecutive_failures + 1
        if item.get('error'):
            _fail(stage, params, item['error'])
        stage['days'].append(item)
        stage['pending_days'] -= 1
        item_seq = 100 + 2 * position + int(dataset == 'daily_basic')
        jm.record_item(job_id, item_seq, day, item['status'], rows=item['rows'],
                       message=item.get('error') or f"已入库 {item['rows']} 条", detail=item)
        jm.set_progress(job_id, skipped + position, total=len(open_days), current_item=day,
                        success_count=stage['downloaded_days'], failed_count=stage['failed_days'] + stage['empty_days'],
                        skipped_count=skipped, message=f'已核查 {skipped + position}/{len(open_days)} 个交易日')
        stage['message'] = f"{label}已核查 {skipped + position}/{len(open_days)} 天，写入 {stage['rows']} 条"
        _stage_checkpoint(jm, job_id, stage)
        if consecutive_failures >= 3 or (item['status'] == 'failed' and TushareClient.access_error(item['error'])):
            break

    stage['status'] = 'success'
    if stage['failed_items']:
        stage['status'] = 'partial' if skipped or stage['downloaded_days'] else 'failed'
    if stage['pending_days']:
        stage['message'] = f"行情请求已暂停，还有 {stage['pending_days']} 个交易日待处理。再次同步会接着补采。"
    elif stage['status'] == 'success':
        stage['message'] = (f"已入库 {stage['downloaded_days']} 个交易日、{stage['rows']} 条{label}"
                            if stage['downloaded_days'] else f'所选范围内的开市日{label}均已核对')
    else:
        stage['message'] = f"已入库 {stage['downloaded_days']} 天，失败 {stage['failed_days']} 天，空返回 {stage['empty_days']} 天"
    stage['pending_dates'] = missing[stage['attempted']:]
    stage['days'].sort(key=lambda item: item['trade_date'], reverse=True)


def run_stock_sync(collection, jm, job_id: str, payload: dict, *, now: datetime | None = None) -> dict:
    """Persist each stage and date. A server-owned scoped retry runs only its target."""
    with collection._sync_lock:
        return _run(collection, jm, job_id, payload, now)


def _run(collection, jm, job_id, payload, now):
    window = stock_sync_window(collection, now=now)
    selected = payload.get('stage')
    if selected == 'trade_cal':
        selected = 'calendar'
    if selected is not None and selected not in STAGE_LABELS:
        raise ValueError('无效的股票同步步骤')
    if selected:
        start, end = normalize_date(payload['start_date']), normalize_date(payload['end_date'])
    else:
        end = window['end_date']
        start = collection.repo.stock_sync_baseline(window['start_date'], end, persist=True)
    if start > end or end > window['end_date']:
        raise ValueError('无效的股票同步日期范围')
    day = normalize_date(payload['trade_date']) if payload.get('trade_date') else None
    if day and (selected not in ('daily', 'daily_basic') or not start <= day <= end):
        raise ValueError('重试的交易日超出任务范围')
    exchanges = list(dict.fromkeys(payload.get('exchanges', EXCHANGES)))
    if not exchanges or not set(exchanges).issubset(EXCHANGES):
        raise ValueError('无效的股票清单交易所')
    requested = list(STAGE_LABELS)
    if not payload.get('include_daily_basic') and selected != 'daily_basic':
        requested.remove('daily_basic')
    stages = {name: _stage(name) for name in requested}
    result = {**window, 'start_date': start, 'end_date': end, 'status': 'success', 'rows': 0,
              'downloaded_days': 0, 'failed_days': 0, 'empty_days': 0, 'skipped_days': 0,
              'pending_days': None, 'days': [], 'reference_warning': None, 'stages': list(stages.values())}

    if selected in (None, 'stock_basic'):
        basic = stages['stock_basic']
        _begin_stage(jm, job_id, basic)
        _sync_master(collection, jm, job_id, basic, exchanges, refresh=payload.get('refresh_exchanges'))
        _stage_checkpoint(jm, job_id, basic)
        result['reference_warning'] = basic.get('error')

    first, last = (day, day) if day else (start, end)
    # Automatic runs also prepare today's calendar for intraday snapshots.
    # This never makes an unfinished session eligible for historical daily bars.
    calendar_end = max(last, payload.get('calendar_through', last))
    known = _cached_calendar(collection, first, calendar_end)
    if selected in (None, 'calendar'):
        calendar = stages['calendar']
        _begin_stage(jm, job_id, calendar)
        _sync_calendar(collection, jm, job_id, calendar, known, first, calendar_end)
        known = {date: flag for date, flag in known.items() if date <= last}
        _stage_checkpoint(jm, job_id, calendar)

    complete = len(known) == (_date(last) - _date(first)).days + 1
    open_days = sorted((d for d, opened in known.items() if opened), reverse=True)
    result['target_trade_date'] = open_days[0] if complete and open_days else None
    daily = stages['daily']
    for dataset in ('daily', 'daily_basic'):
        if dataset not in stages or selected not in (None, dataset):
            continue
        stage = stages[dataset]
        label = STAGE_LABELS[dataset]
        if dataset in payload.get('held', ()):
            stage.update(status='blocked', message=f'{label}等待权限或额度恢复', error='权限或额度不足，稍后自动检查')
        elif not complete:
            reason = stages['calendar'].get('error') or '所请求范围的交易日历不完整，请先重试交易日历'
            stage.update(status='blocked', message=f'{label}等待交易日历', error=reason)
        elif day and not open_days:
            stage.update(status='failed', message=f'不能对休市日重试{label}', error='该日期在交易日历中为休市')
        else:
            _begin_stage(jm, job_id, stage)
            _sync_daily(collection, jm, job_id, stage, first, last, open_days,
                        recheck=payload.get('recheck', {}).get(dataset),
                        priority=payload.get('priority_date'))
        _stage_checkpoint(jm, job_id, stage)

    for key in ('rows', 'downloaded_days', 'failed_days', 'empty_days', 'skipped_days', 'pending_days', 'days'):
        if key in daily:
            result[key] = daily[key]
    active = [stage for stage in stages.values() if stage['status'] != 'skipped']
    issues = [stage for stage in active if stage['status'] != 'success']
    if selected and issues:
        result['status'] = 'failed' if issues[0]['status'] == 'blocked' else issues[0]['status']
    elif issues:
        result['status'] = 'failed' if daily['status'] in {'blocked', 'failed'} else 'partial'
    if issues:
        # Surface the actual missing prerequisite for a blocked price sync.
        result['error'] = next((s['error'] for s in issues if s.get('error')), None)
        result['message'] = '；'.join(s['message'] for s in issues)
    else:
        result['message'] = stages[selected or 'daily']['message']
    return result
