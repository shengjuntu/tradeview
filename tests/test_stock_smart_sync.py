from datetime import datetime, timezone

import pandas as pd
import pytest

from trade_view.collection.service import CollectionService
from trade_view.collection.stock_sync import run_stock_sync, stock_sync_window

AFTER_CLOSE = datetime(2026, 5, 8, 10, 30, tzinfo=timezone.utc)


class Source:
    def __init__(self):
        self.open_days = {'20260506', '20260507', '20260508'}
        self.empty, self.failed = set(), set()
        self.calls = []
        self.calendar_partial = False
        self.names_denied = False
        self.denied_exchange = None
        self.denied_metrics = False
        self.transient_day = None

    def query(self, api, **params):
        self.calls.append((api, params))
        if api == 'trade_cal':
            dates = pd.date_range(params['start_date'], params['end_date'])
            if self.calendar_partial:
                dates = dates[:-1]
            return pd.DataFrame([{'exchange': 'SSE', 'cal_date': d.strftime('%Y%m%d'),
                                  'is_open': int(d.strftime('%Y%m%d') in self.open_days)} for d in dates])
        if api == 'stock_basic':
            if self.names_denied or self.denied_exchange == params['exchange']:
                raise RuntimeError('stock_basic permission denied')
            code = {'SSE': '600000.SH', 'SZSE': '000001.SZ', 'BSE': '920001.BJ'}[params['exchange']]
            return pd.DataFrame([{'ts_code': code, 'exchange': params['exchange'], 'name': '测试'}])
        day = params['trade_date']
        if api == 'daily_basic':
            if self.denied_metrics:
                raise RuntimeError('daily_basic permission denied')
            return pd.DataFrame([{'ts_code': '000001.SZ', 'trade_date': day, 'close': 2.5,
                                  'turnover_rate': 1.4, 'pe': 12.5}])
        if day == self.transient_day:
            self.transient_day = None
            raise OSError('network timed out')
        if day in self.failed:
            raise OSError('upstream unavailable')
        if day in self.empty:
            return pd.DataFrame()
        return pd.DataFrame([{'ts_code': code, 'trade_date': day, 'open': 2, 'high': 3, 'low': 1,
                              'close': 2.5, 'pre_close': 2.1, 'vol': 11, 'amount': 1}
                             for code in ([params['ts_code']] if params.get('ts_code') else ['600000.SH', '000001.SZ'])])


class Job:
    def __init__(self):
        self.items = []
        self.events = []

    def record_item(self, *args, **kwargs):
        self.items.append((args, kwargs))

    def set_progress(self, *args, **kwargs):
        self.events.append((args, kwargs))

    def check_cancelled(self, _job_id):
        return None


@pytest.fixture
def source(tmp_path):
    upstream = Source()
    service = CollectionService(tmp_path, {'request_interval': 0, 'retries': 1, 'backoff_seconds': 0}, client=upstream)
    yield service, upstream
    service.close()


def run(service, now=AFTER_CLOSE):
    return run_stock_sync(service, Job(), 'smart', {}, now=now)


def fetched(upstream):
    return [p['trade_date'] for api, p in upstream.calls if api == 'daily']


def test_china_cutoff_verified_calendar_and_idempotency(source):
    service, upstream = source
    preview = stock_sync_window(service, now=AFTER_CLOSE)
    assert preview['target_trade_date'] is None and preview['end_date'] == '20260508'
    assert not upstream.calls
    result = run(service)
    assert result['status'] == 'success' and result['rows'] == 6
    assert result['target_trade_date'] == '20260508'
    assert result['downloaded_days'] == 3 and not result['reference_warning']
    assert fetched(upstream) == ['20260508', '20260507', '20260506']
    assert service.query('stock_basic')['total'] == 3
    # 06:59 UTC is 14:59 in Shanghai. At 07:00 UTC the same day becomes eligible.
    before = stock_sync_window(service, now=AFTER_CLOSE.replace(hour=6, minute=59))
    at_close = stock_sync_window(service, now=AFTER_CLOSE.replace(hour=7, minute=0))
    assert at_close['end_date'] == '20260508' and at_close['publication_hour'] == 15
    assert before['end_date'] == '20260507' and before['target_trade_date'] == '20260507'
    upstream.calls.clear()
    second = run(service)
    assert second['skipped_days'] == 3 and second['rows'] == 0
    assert not upstream.calls
    assert service.query('daily')['total'] == 6


def test_single_stock_evidence_and_lost_physical_rows_get_repaired(source):
    service, upstream = source
    service.sync('daily', {'trade_date': '20260508', 'ts_code': '600000.SH'})
    assert run(service)['downloaded_days'] == 3
    service.repo.conn.execute("DELETE FROM collection_daily WHERE trade_date='20260507' AND ts_code='000001.SZ'")
    upstream.calls.clear()
    result = run(service)
    assert fetched(upstream) == ['20260507']
    assert result['skipped_days'] == 2 and result['rows'] == 2


def test_partial_empty_failure_transient_retry_and_resume(source):
    service, upstream = source
    upstream.empty.add('20260507')
    upstream.failed.add('20260508')
    upstream.transient_day = '20260506'
    result = run(service)
    assert result['status'] == 'partial' and result['failed_days'] == result['empty_days'] == 1
    assert result['rows'] == 2 and result['pending_days'] == 0
    assert fetched(upstream).count('20260508') == 2
    assert fetched(upstream).count('20260506') == 2
    upstream.empty.clear()
    upstream.failed.clear()
    upstream.calls.clear()
    second = run(service)
    assert second['status'] == 'success' and second['skipped_days'] == 1
    assert fetched(upstream) == ['20260508', '20260507']


def test_partial_calendar_wont_guess_weekdays_or_report_success(source):
    service, upstream = source
    upstream.calendar_partial = True
    result = run(service)
    assert result['status'] == 'failed' and result['pending_days'] is None
    assert 'incomplete' in result['error']
    assert not fetched(upstream)


def test_managed_history_and_storage_gap_survive_long_offline_period(source):
    service, upstream = source
    first = run(service)
    service.repo.conn.execute("DELETE FROM collection_daily WHERE trade_date='20260506'")
    upstream.open_days.update({'20260511', '20260810', '20261110'})
    upstream.calls.clear()
    resumed = run(service, datetime(2026, 11, 10, 12, tzinfo=timezone.utc))
    assert resumed['start_date'] == first['start_date']
    assert fetched(upstream) == ['20261110', '20260810', '20260511', '20260506']
    assert resumed['downloaded_days'] == 4 and resumed['skipped_days'] == 2


def test_consecutive_failures_pause_then_new_click_can_reach_unattempted_dates(source):
    service, upstream = source
    upstream.open_days.add('20260505')
    upstream.failed = {'20260508', '20260507', '20260506'}
    first = run(service)
    assert first['status'] == 'failed' and first['pending_days'] == 1
    upstream.calls.clear()
    second = run(service)
    assert second['status'] == 'partial' and fetched(upstream)[0] == '20260505'
    assert second['downloaded_days'] == 1


def test_missing_access_and_stock_name_failure_have_distinct_outcomes(source, tmp_path, monkeypatch):
    monkeypatch.delenv('TUSHARE_TOKEN', raising=False)
    no_access = CollectionService(tmp_path / 'offline')
    try:
        blocked = run(no_access)
        assert blocked['status'] == 'failed' and 'TUSHARE_TOKEN' in blocked['error']
    finally:
        no_access.close()
    service, upstream = source
    upstream.names_denied = True
    result = run(service)
    assert result['status'] == 'partial' and result['rows'] == 6
    assert 'permission' in result['reference_warning']



def test_all_source_responses_empty_is_failed_and_retryable(source):
    service, upstream = source
    upstream.empty = upstream.open_days.copy()
    result = run(service)
    assert result['status'] == 'failed' and result['empty_days'] == 3
    assert result['rows'] == 0 and result['error']
    upstream.empty.clear()
    assert run(service)['downloaded_days'] == 3


def get_stage(result, name):
    return next(stage for stage in result['stages'] if stage['stage'] == name)


def retry(service, result, stage, **scope):
    return run_stock_sync(service, Job(), 'retry', {'stage': stage, 'start_date': result['start_date'],
                                                    'end_date': result['end_date'], **scope}, now=AFTER_CLOSE)


def test_failed_exchange_only_and_stock_list_ttl(source):
    service, upstream = source
    upstream.denied_exchange = 'BSE'
    first = run(service)
    basic = get_stage(first, 'stock_basic')
    assert first['status'] == 'partial' and basic['status'] == 'partial'
    assert basic['failed_items'][0]['exchange'] == 'BSE' and basic['rows'] == 2
    upstream.denied_exchange = None
    upstream.calls.clear()
    recovered = retry(service, first, 'stock_basic', exchanges=['BSE'])
    assert recovered['status'] == 'success'
    assert [(api, p['exchange']) for api,p in upstream.calls] == [('stock_basic', 'BSE')]
    upstream.calls.clear()
    assert run(service)['status'] == 'success' and not upstream.calls
    service.settings['reference_ttl_hours'] = 0
    run(service)
    assert [api for api,p in upstream.calls] == ['stock_basic'] * 3


def test_optional_metrics_independent_and_scoped_retries(source):
    service, upstream = source
    first = run(service)
    assert all(api != 'daily_basic' for api, _ in upstream.calls)
    assert all(stage['stage'] != 'daily_basic' for stage in first['stages'])
    upstream.calls.clear()
    upstream.denied_metrics = True
    extended = run_stock_sync(service, Job(), 'extended', {'include_daily_basic': True}, now=AFTER_CLOSE)
    assert extended['status'] == 'partial' and get_stage(extended, 'daily')['status'] == 'success'
    metrics = get_stage(extended, 'daily_basic')
    assert metrics['status'] == 'failed' and metrics['attempted'] == 1 and len(metrics['pending_dates']) == 2
    assert len(upstream.calls) == 1 and upstream.calls[0][0] == 'daily_basic'
    day = metrics['failed_items'][0]['trade_date']
    upstream.calls.clear()
    upstream.denied_metrics = False
    retried = retry(service, extended, 'daily_basic', trade_date=day)
    assert retrieved_metrics(retried) == 1
    assert upstream.calls == [('daily_basic', {'trade_date': day})]
    upstream.calls.clear()
    assert retrieved_metrics(retry(service, extended, 'daily_basic', trade_date=day)) == 0 and not upstream.calls
    service.repo.conn.execute("DELETE FROM collection_daily_basic WHERE trade_date=?", [day])
    assert retrieved_metrics(retry(service, extended, 'daily_basic', trade_date=day)) == 1


def retrieved_metrics(result):
    assert result['status'] == 'success'
    return get_stage(result, 'daily_basic')['rows']


def test_calendar_and_daily_retry_scopes_and_upgrade_bridge(source):
    service, upstream = source
    upstream.open_days.add('20251110')
    service.sync('daily', {'trade_date': '20251110'})
    upstream.calls.clear()
    window = stock_sync_window(service, now=AFTER_CLOSE)
    assert window['start_date'] == '20251110'
    upstream.calendar_partial = True
    first = run(service)
    assert get_stage(first, 'daily')['status'] == 'blocked'
    upstream.calendar_partial = False
    upstream.calls.clear()
    assert retry(service, first, 'calendar')['status'] == 'success'
    assert {api for api,p in upstream.calls} == {'trade_cal'}
    upstream.calls.clear()
    assert retry(service, first, 'daily', trade_date='20260506')['status'] == 'success'
    assert upstream.calls == [('daily', {'trade_date': '20260506'})]


def test_limit_pool_cap_preserves_existing_data(source):
    from trade_view.collection.catalog import DATASETS
    service, upstream = source
    assert DATASETS['limit_list_d'].max_rows == 2500
    scope = {'trade_date': '20260508', 'limit_type': 'U'}
    row = {'ts_code': '600000.SH', 'trade_date': '20260508', 'limit': 'U'}
    upstream.query = lambda api, **params: pd.DataFrame([row])
    assert service.sync('limit_list_d', scope)['status'] == 'success'
    upstream.query = lambda api, **params: pd.DataFrame([row] * 2500)
    result = service.sync('limit_list_d', scope)
    assert '2500' in result['items'][0]['error'] and result['status'] == 'failed'
    assert service.repo.partition_rows('limit_list_d', scope) == 1


def test_reopened_store_resumes_after_worker_stopped_between_dates(tmp_path):
    from trade_view.server.jobs import JobCancelled

    class StopAfterOne(Job):
        def set_progress(self, *args, **kwargs):
            if kwargs.get('success_count') == 1:
                raise JobCancelled('stop')

    feed = Source()
    settings = {'request_interval': 0, 'retries': 0}
    original = CollectionService(tmp_path, settings, client=feed)
    try:
        with pytest.raises(JobCancelled):
            run_stock_sync(original, StopAfterOne(), 'interrupted', {}, now=AFTER_CLOSE)
    finally:
        original.close()
    feed.calls.clear()
    reopened = CollectionService(tmp_path, settings, client=feed)
    try:
        result = run(reopened)
        assert result['status'] == 'success' and result['skipped_days'] == 1
        assert fetched(feed) == ['20260507', '20260506']
    finally:
        reopened.close()


def test_invalid_name_refresh_preserves_usable_stock_list(source):
    service, upstream = source
    first = run(service)
    service.settings['reference_ttl_hours'] = 0
    upstream.query = lambda api, **params: pd.DataFrame([{'ts_code': '000001.SZ', 'exchange': 'SZSE', 'name': ' '}])
    result = retry(service, first, 'stock_basic', exchanges=['SZSE'])
    assert result['status'] == 'failed'
    assert 'missing stock name' in result['error']
    master = service.query('stock_basic', ts_code='000001.SZ')
    assert master['items'][0]['name'] == '测试'


def test_long_preupgrade_gap_fetches_calendar_in_configured_batches(source):
    service, upstream = source
    historical = '20150105'
    upstream.open_days.add(historical)
    service.sync('daily', {'trade_date': historical})
    service.settings['max_range_days'] = 180
    upstream.calls.clear()
    result = run(service)
    assert result['status'] == 'success'
    assert result['start_date'] == historical
    chunks = [scope for api,scope in upstream.calls if api == 'trade_cal']
    assert len(chunks) > 10
    assert all((pd.Timestamp(scope['end_date']) - pd.Timestamp(scope['start_date'])).days < 180 for scope in chunks)
    assert fetched(upstream) == ['20260508', '20260507', '20260506']
