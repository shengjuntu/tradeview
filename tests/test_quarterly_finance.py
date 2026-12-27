import time

from fastapi.testclient import TestClient
import pandas as pd
import pytest

from trade_view.server.app import create_app

BASE = '/api/v1/stocks/finance'


class Fixture:
    def __init__(self):
        self.calls = []
        self.mode = 'ok'
        self.value = 10
        self.empty = set()

    def query(self, endpoint, **params):
        self.calls.append((endpoint, params))
        stock = params.get('ts_code')
        if self.mode == 'denied':
            raise RuntimeError('积分不足')
        if (endpoint, stock) in self.empty:
            return pd.DataFrame()
        codes = [stock] if stock else ['000001.SZ', '600519.SH']
        rows = [{'ts_code': code, 'end_date': params['period'], 'ann_date': '20261001',
                 'f_ann_date': '20261005' if code.startswith('6') else None,
                 'report_type': '1', 'revenue': self.value, 'eps': self.value} for code in codes]
        if self.mode == 'wrong':
            rows[-1]['end_date'] = '20260630'
        if stock:
            assert set(params) == {'ts_code', 'period'}
            if self.mode == 'capped':
                return pd.DataFrame([dict(rows[0],eps=n) for n in range(100)])
            if self.mode == 'wrong_code':
                rows[0]['ts_code'] = '600777.SH'
            return pd.DataFrame(rows)
        offset = params['offset'] if self.mode != 'repeat' else 0
        # Deliberately return fewer rows than the requested limit before EOF.
        return pd.DataFrame(rows[offset:offset+1])


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv('TRADE_VIEW_API_KEY',raising=False)
    source = Fixture()
    cfg = tmp_path / 'settings.yaml'
    cfg.write_text(f'paths:\n  data_dir: {tmp_path / "data"}\n  outputs_dir: {tmp_path / "outputs"}\ncollection:\n  request_interval: 0\n  retries: 0\n')
    with TestClient(create_app(str(cfg), collection_client=source)) as client:
        yield client, source


def finish(client, response):
    assert response.status_code == 202, response.text
    job_id = response.json()['data']['job']['job_id']
    for _ in range(200):
        job = client.get('/api/v1/jobs/'+job_id).json()['data']
        if job['terminal']:
            return job
        time.sleep(.02)
    pytest.fail('quarterly sync stuck')


def sync(client, **kwargs):
    return finish(client,client.post(BASE+'/sync',json={'scope':'market','period':'20260930','tables':['income'],**kwargs}))


def test_vip_paginated_coverage_companies_and_revisions(app):
    client, fake = app
    assert sync(client)['status'] == 'success'
    assert [(name,p['offset']) for name,p in fake.calls] == [('income_vip',0),('income_vip',1),('income_vip',2)]
    summary = client.get(BASE+'/coverage',params={'period':'20260930'}).json()['data']
    assert summary['items'][0]['companies'] == 2
    assert summary['items'][0]['latest_disclosure'] == '20261005'
    fake.value = 10.0
    assert sync(client, scope='symbols', symbols=['600519'])['status'] == 'success'
    assert sync(client)['status'] == 'success'
    fake.value = 11
    assert sync(client)['status'] == 'success'
    data = client.get(BASE+'/reports',params={'period':'20260930','symbols':'600519.SH'}).json()['data']
    assert data['total'] == 2 and {r['metric'] for r in data['items']} == {10,11}
    assert client.get(BASE+'/coverage',params={'period':'20260930','symbols':'000001'}).json()['data']['items'][0]['companies'] == 1
    assert client.get(BASE+'/reports',params={'period':'20261231'}).json()['data']['total'] == 0


@pytest.mark.parametrize('mode', ['repeat','wrong','denied'])
def test_failed_or_suspect_pages_cannot_replace_committed_quarter(app, mode):
    client, fake = app
    sync(client)
    fake.value = 0
    fake.mode = mode
    result = sync(client)
    assert result['status'] == 'failed'
    data = client.get(BASE+'/reports',params={'period':'20260930'}).json()['data']
    assert {r['metric'] for r in data['items']} == {10} and data['total'] == 2


def test_selective_retry_only_unfinished_table_stock_cells(app):
    client, fake = app
    fake.empty.add(('fina_indicator','000001.SZ'))
    old = sync(client, scope='symbols',symbols=['600519','000001','000001.SZ'],tables=['income','fina_indicator'])
    assert old['status'] == 'partial'
    assert old['result']['successful'] == 3 and old['result']['empty'] == 1
    fake.empty.clear()
    fake.calls.clear()
    new = finish(client,client.post(BASE+'/retry/'+old['job_id']))
    assert new['status'] == 'success'
    assert {(e,p['ts_code']) for e,p in fake.calls} == {('fina_indicator','000001.SZ')}
    assert client.post(BASE+'/retry/'+new['job_id']).status_code == 409
    assert client.post(BASE+'/sync',json={'scope':'symbols','period':'20260930'}).status_code == 400
    assert client.post(BASE+'/sync',json={'scope':'market','period':'20260925'}).status_code == 400


def test_slow_finance_page_does_not_block_daily_feed_shared_throttle():
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from trade_view.collection.client import TushareClient

    entered, release = threading.Event(), threading.Event()
    starts = {}

    class BlockingFinance:
        def query(self, endpoint, **params):
            starts[endpoint] = time.monotonic()
            if endpoint == 'income_vip':
                entered.set()
                release.wait(3)
            return pd.DataFrame()

    client = TushareClient({'request_interval': .05, 'retries': 0}, client=BlockingFinance())
    with ThreadPoolExecutor(2) as executor:
        finance = executor.submit(client.quarterly, 'income', period='20260930')
        try:
            assert entered.wait(1)
            day = executor.submit(client.query, 'daily', trade_date='20261001')
            assert day.result(1).empty and not finance.done()
            assert starts['daily'] - starts['income_vip'] >= .04
        finally:
            release.set()


def test_previous_jobs_and_attempts_are_filtered_to_quarter_and_requested_universe(app):
    client, fake = app
    market = sync(client, tables=['income'])
    selected = sync(client, scope='symbols',symbols=['600519', '000001'],tables=['income','fina_indicator'])
    q = {'period':'20260930','tables':'income'}
    assert client.get(BASE+'/coverage',params=q).json()['data']['latest_job']['job_id'] == market['job_id']
    q.update(symbols='000001.SZ,600519.SH',tables='income,fina_indicator')
    results = client.get(BASE+'/coverage',params=q).json()['data']
    assert results['latest_job']['job_id'] == selected['job_id']
    assert {a['job_id'] for a in results['attempts']} == {selected['job_id']}
    q.update(symbols='600519.SH')
    results = client.get(BASE+'/coverage',params=q).json()['data']
    assert not results.get('latest_job') and results['attempts'] == []
    q.update(period='20260630')
    assert not client.get(BASE+'/coverage',params=q).json()['data'].get('latest_job')



def test_regular_endpoint_ignoring_offsets_is_called_once_per_stock_and_quarter(app):
    client, fake = app
    fake.mode = 'repeat'
    assert sync(client, scope='symbols', symbols=['000001'], tables=['cashflow'])['status'] == 'success'
    assert fake.calls == [('cashflow', {'period':'20260930','ts_code':'000001.SZ'})]
    fake.mode = 'wrong_code'
    assert sync(client, scope='symbols', symbols=['000001'], tables=['cashflow'])['status'] == 'failed'
    reports = client.get(BASE+'/reports', params={'period':'20260930','table':'cashflow'}).json()['data']
    assert {row['ts_code'] for row in reports['items']} == {'000001.SZ'}


def test_regular_fina_indicator_at_documented_cap_keeps_prior_versions(app):
    client, fake = app
    assert sync(client, scope='symbols', symbols=['000001'], tables=['fina_indicator'])['status'] == 'success'
    fake.mode = 'capped'
    result = sync(client, scope='symbols', symbols=['000001'], tables=['fina_indicator'])
    assert result['status'] == 'failed' and '100' in result['result']['message']
    reports = client.get(BASE+'/reports', params={'period':'20260930','table':'fina_indicator'}).json()['data']
    assert reports['total'] == 1 and reports['items'][0]['metric'] == 10
