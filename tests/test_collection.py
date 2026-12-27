from dataclasses import replace
import json
from pathlib import Path

import pandas as pd
import pytest

from trade_view.collection.catalog import DATASETS
from trade_view.collection.client import TushareClient, validate_params
from trade_view.collection.service import CollectionService


class FakeTushare:
    def __init__(self):
        self.calls = []
        self.error = None
        self.empty = False
        self.duplicate = False

    def query(self, api_name, **params):
        self.calls.append((api_name, params))
        if self.error:
            raise RuntimeError(self.error)
        if self.empty:
            return pd.DataFrame()
        if api_name == 'trade_cal':
            return pd.DataFrame([{'exchange': params['exchange'], 'cal_date': d.strftime('%Y%m%d'),
                                  'is_open': int(d.weekday() < 5), 'pretrade_date': None}
                                 for d in pd.date_range(params['start_date'], params['end_date'])])
        if api_name == 'stock_basic':
            return pd.DataFrame([{'ts_code': '000001.SZ', 'symbol': '000001', 'name': '测试',
                                  'exchange': params.get('exchange', 'SZSE'), 'list_status': params.get('list_status', 'L')}])
        row = {'ts_code': params.get('ts_code', '000001.SZ'), 'trade_date': params['trade_date'],
               'open': 10.0, 'high': 11.0, 'low': 9.0, 'close': 10.5,
               'pre_close': 10.0, 'vol': 12.0, 'amount': 15.0,
               'unknown_native_field': 'preserved'}
        if api_name == 'limit_list_ths':
            row.update(limit_type=params['limit_type'], market=params['market'])
        return pd.DataFrame([row, row] if self.duplicate else [row])


@pytest.fixture
def service(tmp_path):
    fake = FakeTushare()
    value = CollectionService(tmp_path, {'request_interval': 0, 'retries': 0, 'backoff_seconds': 0}, client=fake)
    yield value, fake
    value.close()


def test_daily_native_units_are_preserved_and_derived_units_explicit(service):
    svc, _ = service
    result = svc.sync('daily', {'trade_date': '2026-01-05', 'ts_code': '000001'})
    assert result['status'] == 'success'
    row = svc.query('daily')['items'][0]
    assert row['ts_code'] == '000001.SZ'
    assert row['vol'] == 12.0 and row['volume_shares'] == 1200.0
    assert row['amount'] == 15.0 and row['amount_cny'] == 15000.0
    assert row['adjustment'] == 'none'
    assert row['unknown_native_field'] == 'preserved'
    assert Path(svc.repo.root / result['items'][0]['raw_path']).is_file()
    native = pd.read_parquet(svc.repo.root / result['items'][0]['raw_path'])
    assert 'volume_shares' not in native


def test_repeated_sync_idempotent_and_empty_does_not_delete(service):
    svc, fake = service
    for _ in range(2):
        assert svc.sync('daily', {'trade_date': '20260105'})['status'] == 'success'
    assert svc.query('daily')['total'] == 1
    fake.empty = True
    result = svc.sync('daily', {'trade_date': '20260105'})
    assert result['status'] == 'partial' and result['empty'] == 1
    assert svc.query('daily')['total'] == 1
    manifests = svc.manifests()
    assert manifests[0]['status'] == 'partial'
    assert manifests[0]['items'][0]['status'] == 'empty'


def test_range_uses_complete_calendar_and_skips_closed_days(service):
    svc, fake = service
    result = svc.sync('daily', {'start_date': '20260102', 'end_date': '20260105'})
    assert result['status'] == 'success'
    assert result['skipped_closed'] == 2
    assert [p['trade_date'] for name, p in fake.calls if name == 'daily'] == ['20260102', '20260105']
    assert svc.query('trade_cal')['total'] == 4


def test_capped_response_fails_closed_preserves_previous_data(service, monkeypatch):
    svc, fake = service
    svc.sync('daily', {'trade_date': '20260105'})
    monkeypatch.setitem(DATASETS, 'daily', replace(DATASETS['daily'], max_rows=1))
    result = svc.sync('daily', {'trade_date': '20260106'})
    assert result['status'] == 'failed'
    assert 'row cap' in result['items'][0]['error']
    assert result['items'][0]['raw_path']
    assert svc.query('daily')['total'] == 1


def test_duplicate_keys_fail_atomic_partition(service):
    svc, fake = service
    svc.sync('daily', {'trade_date': '20260105'})
    fake.duplicate = True
    result = svc.sync('daily', {'trade_date': '20260106'})
    assert result['status'] == 'failed'
    assert 'duplicate' in result['items'][0]['error']
    assert svc.query('daily')['total'] == 1


def test_unknown_api_and_params_rejected_before_network(service):
    svc, fake = service
    for dataset, params in [('DROP TABLE x', {}), ('daily', {'trade_date': '20260105', 'token': 'secret'}),
                            ('daily', {}), ('daily', {'trade_date': '20260230'}),
                            ('daily', {'start_date': '20260105'}),
                            ('daily', {'trade_date': '20260105', 'ts_code': '000001.SZ,600000.SH'})]:
        with pytest.raises(ValueError):
            svc.sync(dataset, params)
    assert fake.calls == []


def test_limit_pools_preserve_overlapping_members(service):
    svc, fake = service
    result = svc.sync('limit_list_ths', {'trade_date': '20260105'})
    assert result['status'] == 'success'
    assert svc.query('limit_list_ths')['total'] == 15
    assert {x['limit_type'] for x in svc.query('limit_list_ths')['items']} == {'涨停池', '连扳池', '炸板池', '跌停池', '冲刺涨停'}
    assert {x['market'] for x in svc.query('limit_list_ths')['items']} == {'HS', 'GEM', 'STAR'}
    alias = validate_params('limit_list_ths', {'trade_date': '20260105', 'limit_type': '连板池'})
    assert alias['limit_type'] == '连扳池'


def test_concept_identifier_is_not_forced_into_a_share_exchange():
    assert validate_params('limit_cpt_list', {'trade_date': '20260105', 'ts_code': '885728.TI'})['ts_code'] == '885728.TI'


def test_upstream_credentials_redacted_in_persistent_errors(tmp_path, monkeypatch):
    monkeypatch.setenv('TUSHARE_TOKEN', 'unit-test-private-token')
    fake = FakeTushare()
    fake.error = 'token=unit-test-private-token 权限不足'
    svc = CollectionService(tmp_path, {'request_interval': 0, 'retries': 0}, client=fake)
    try:
        result = svc.sync('daily', {'trade_date': '20260105'})
        assert result['status'] == 'failed'
        assert 'unit-test-private-token' not in json.dumps(result)
        assert 'unit-test-private-token' not in json.dumps(svc.manifests())
    finally:
        svc.close()


def test_failed_calendar_dependency_never_guesses_weekdays(service):
    svc, fake = service
    fake.empty = True
    result = svc.sync('daily', {'start_date': '20260102', 'end_date': '20260105'})
    assert result['status'] == 'failed'
    assert not [name for name, _ in fake.calls if name == 'daily']


def test_interrupted_manifest_marked_on_reopen(tmp_path):
    first = CollectionService(tmp_path, client=FakeTushare())
    first.repo.start_run('interrupted-test', 'daily', {'trade_date': '20260105'})
    first.close()
    second = CollectionService(tmp_path, client=FakeTushare())
    try:
        assert second.manifests()[0]['status'] == 'interrupted'
    finally:
        second.close()


def test_cancellation_callback_is_not_swallowed(service):
    svc, fake = service
    class JobCancelled(Exception):
        pass
    def cancel(_message):
        raise JobCancelled('stop')
    with pytest.raises(JobCancelled):
        svc.sync('daily', {'trade_date': '20260105'}, progress_callback=cancel)
    assert fake.calls == []
    assert svc.manifests()[0]['status'] == 'cancelled'


def test_malformed_daily_response_is_recorded_but_not_committed(service):
    svc, fake = service
    fake.query = lambda api_name, **params: pd.DataFrame([{'ts_code': '000001.SZ', 'trade_date': '20260105'}])
    result = svc.sync('daily', {'trade_date': '20260105'})
    assert result['status'] == 'failed'
    assert 'numeric field open' in result['items'][0]['error']
    assert result['items'][0]['raw_path']
    assert svc.query('daily')['total'] == 0


def test_status_exposes_real_date_coverage_and_schema(service):
    svc, _ = service
    svc.sync('daily', {'trade_date': '20260105'})
    state = next(x for x in svc.status()['datasets'] if x['name'] == 'daily')
    assert state['rows'] == 1
    assert state['date_field'] == 'trade_date'
    assert state['min_date'] == state['max_date'] == '20260105'
    assert state['schema_version'] == 1


def _daily_rows(codes, day='20260105'):
    return pd.DataFrame([{'ts_code': code, 'trade_date': day, 'open': 10, 'high': 11,
                          'low': 9, 'close': 10.5, 'pre_close': 10, 'vol': 12, 'amount': 15}
                         for code in codes])


def test_nonempty_full_day_replaces_removed_upstream_keys(service):
    svc, fake = service
    fake.query = lambda *_args, **_kwargs: _daily_rows(['000001.SZ', '000002.SZ'])
    assert svc.sync('daily', {'trade_date': '20260105'})['status'] == 'success'
    fake.query = lambda *_args, **_kwargs: _daily_rows(['000001.SZ'])
    assert svc.sync('daily', {'trade_date': '20260105'})['status'] == 'success'
    assert [r['ts_code'] for r in svc.query('daily')['items']] == ['000001.SZ']


def test_single_symbol_replacement_preserves_other_symbols_and_dates(service):
    svc, fake = service
    fake.query = lambda _api, **p: _daily_rows(['000001.SZ', '000002.SZ'], p['trade_date'])
    svc.sync('daily', {'trade_date': '20260105'})
    svc.sync('daily', {'trade_date': '20260106'})
    fake.query = lambda _api, **p: _daily_rows([p['ts_code']], p['trade_date'])
    assert svc.sync('daily', {'trade_date': '20260105', 'ts_code': '000001.SZ'})['status'] == 'success'
    assert svc.query('daily')['total'] == 4


def test_ths_partition_replacement_preserves_overlapping_other_pool(service):
    svc, fake = service
    fake.query = lambda _api, **p: _daily_rows(['000001.SZ', '000002.SZ'], p['trade_date'])
    svc.sync('limit_list_ths', {'trade_date': '20260105', 'limit_type': '涨停池', 'market': 'HS'})
    svc.sync('limit_list_ths', {'trade_date': '20260105', 'limit_type': '连扳池', 'market': 'HS'})
    fake.query = lambda _api, **p: _daily_rows(['000001.SZ'], p['trade_date'])
    assert svc.sync('limit_list_ths', {'trade_date': '20260105', 'limit_type': '涨停池', 'market': 'HS'})['status'] == 'success'
    assert svc.query('limit_list_ths', limit_type='涨停池')['total'] == 1
    assert svc.query('limit_list_ths', limit_type='连扳池')['total'] == 2


def test_stock_basic_replacement_preserves_other_status_and_exchange(service):
    svc, fake = service
    def stocks(codes, exchange, status):
        return pd.DataFrame([{'ts_code': code, 'symbol': code.split('.')[0], 'name': code,
                              'exchange': exchange, 'list_status': status} for code in codes])
    fake.query = lambda _api, **p: stocks(['000001.SZ', '000002.SZ'], p['exchange'], p['list_status'])
    svc.sync('stock_basic', {'exchange': 'SZSE', 'list_status': 'L'})
    fake.query = lambda _api, **p: stocks(['000003.SZ'], p['exchange'], p['list_status'])
    svc.sync('stock_basic', {'exchange': 'SZSE', 'list_status': 'D'})
    fake.query = lambda _api, **p: stocks(['600000.SH'], p['exchange'], p['list_status'])
    svc.sync('stock_basic', {'exchange': 'SSE', 'list_status': 'L'})
    fake.query = lambda _api, **p: stocks(['000001.SZ'], p['exchange'], p['list_status'])
    assert svc.sync('stock_basic', {'exchange': 'SZSE', 'list_status': 'L'})['status'] == 'success'
    assert {r['ts_code'] for r in svc.query('stock_basic')['items']} == {'000001.SZ', '000003.SZ', '600000.SH'}


def test_trade_calendar_replacement_only_covers_requested_range(service):
    svc, fake = service
    svc.sync('trade_cal', {'start_date': '20260101', 'end_date': '20260105', 'exchange': 'SSE'})
    params = {'start_date': '20260102', 'end_date': '20260104', 'exchange': 'SSE'}
    old = svc.query('trade_cal')['items']
    days = ['20260102', '20260104']
    fake.query = lambda _api, **p: pd.DataFrame([{'exchange': 'SSE', 'cal_date': day, 'is_open': 1}
                                                for day in days])
    assert svc.sync('trade_cal', params)['status'] == 'failed'
    assert svc.query('trade_cal')['items'] == old
    # is_open=1 is an explicitly filtered snapshot; closed dates can be absent.
    assert svc.sync('trade_cal', {**params, 'is_open': '1'})['status'] == 'success'
    assert {r['cal_date'] for r in svc.query('trade_cal')['items']} == {r['cal_date'] for r in old}
    days.append('20260103')
    assert svc.sync('trade_cal', params)['status'] == 'success'
    rows = svc.query('trade_cal')['items']
    assert all(row['is_open'] == 1 for row in rows if row['cal_date'] in days)
    assert [row for row in rows if row['cal_date'] not in days] == [row for row in old if row['cal_date'] not in days]


def test_out_of_scope_pool_response_is_rejected_before_delete(service):
    svc, fake = service
    svc.sync('limit_list_ths', {'trade_date': '20260105', 'limit_type': '涨停池'})
    fake.query = lambda _api, **p: _daily_rows(['000002.SZ']).assign(limit_type='跌停池')
    result = svc.sync('limit_list_ths', {'trade_date': '20260105', 'limit_type': '涨停池'})
    assert result['status'] == 'failed'
    assert 'outside replacement scope' in result['items'][0]['error']
    assert {r['ts_code'] for r in svc.query('limit_list_ths')['items']} == {'000001.SZ'}


def test_insert_error_rolls_back_partition_deletion(service):
    svc, fake = service
    params = {'trade_date': '20260105'}
    fake.query = lambda *_args, **_kwargs: _daily_rows(['000001.SZ']).assign(pct_chg=2.0)
    assert svc.sync('daily', params)['status'] == 'success'
    before = svc.query('daily')['items']
    # Keep a legitimate original row, but make the next insert violate an
    # actual storage constraint after the missing old key has been deleted.
    svc.repo.conn.execute('ALTER TABLE collection_daily ALTER COLUMN pct_chg SET NOT NULL')
    fake.query = lambda *_args, **_kwargs: _daily_rows(['000002.SZ'])
    result = svc.sync('daily', params)
    assert result['status'] == 'failed', result
    assert 'NOT NULL' in result['items'][0]['error']
    assert svc.query('daily')['items'] == before


def test_stk_limit_requests_optional_pre_close_explicitly(service):
    svc, fake = service
    def limit_response(api_name, **params):
        assert api_name == 'stk_limit'
        assert 'pre_close' in params['fields'].split(',')
        return pd.DataFrame([{'ts_code': '000001.SZ', 'trade_date': params['trade_date'],
                              'pre_close': 10, 'up_limit': 11, 'down_limit': 9}])
    fake.query = limit_response
    assert svc.sync('stk_limit', {'trade_date': '20260105'})['status'] == 'success'
    assert svc.query('stk_limit')['items'][0]['pre_close'] == 10.0


@pytest.mark.parametrize('message, fatal', [
    ('抱歉，您每分钟最多访问该接口200次，权限的具体详情访问帮助页', False),
    ('daily: HTTP 429 Too Many Requests, see permission details', False),
    ('抱歉，您每天最多访问该接口10次，详情请查看帮助', True),
    ('429 daily quota exceeded', True),
    ('invalid token, see permissions', True),
])
def test_access_denials_and_day_quota_are_distinct_from_temporary_throttling(message, fatal):
    assert TushareClient.access_error(message) is fatal


def test_minute_limit_waits_for_window_and_recovers_but_day_budget_does_not_retry(monkeypatch):
    from trade_view.collection.client import CollectionError

    class Throttled:
        def __init__(self, error):
            self.error = error
            self.calls = 0

        def query(self, api, **params):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError(self.error)
            return pd.DataFrame()

    sleeps = []
    monkeypatch.setattr('trade_view.collection.client.time.sleep', sleeps.append)
    source = Throttled('每分钟最多访问100次，请参考权限文档')
    settings = {'request_interval': 0, 'backoff_seconds': 1, 'retries': 2}
    assert TushareClient(settings, client=source).query('daily', trade_date='20260508').empty
    assert sleeps == [60.] and source.calls == 2
    day = Throttled('每日访问次数已用完')
    with pytest.raises(CollectionError, match='每日访问次数已用完'):
        TushareClient(settings, client=day).query('daily', trade_date='20260508')
    assert day.calls == 1 and sleeps == [60.]
