"""Truthful local inventory, scoped coverage, adoption and real worker incrementals."""
from pathlib import Path
import hashlib

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from trade_view.server.app import create_app
from trade_view.shortline.limit_up.daban import normalize_for_table
from test_server_integration import FixtureTushare, wait_job


class TrackedTushare(FixtureTushare):
    def __init__(self):
        self.calls=[]
        self.failure=None
        self.empty=False

    def query(self, api_name, **params):
        self.calls.append((api_name,dict(params)))
        if api_name=='daily' and self.failure:
            raise RuntimeError(self.failure)
        if api_name=='daily' and self.empty:
            return pd.DataFrame()
        return super().query(api_name,**params)


@pytest.fixture
def v51(tmp_path, monkeypatch):
    monkeypatch.delenv('TRADE_VIEW_API_KEY', raising=False)
    cfg=tmp_path/'settings.yaml'
    cfg.write_text(f'paths:\n  data_dir: {tmp_path / "stock_data"}\n  outputs_dir: {tmp_path / "outputs"}\ncollection:\n  request_interval: 0\n  retries: 0\n',encoding='utf-8')
    upstream=TrackedTushare()
    return create_app(str(cfg),collection_client=upstream),upstream


def old_daily(app):
    path=app.state.cfg.data_dir/'daily/000001.parquet'
    records=[]
    for day in ['20261106','20261109']:
        records.append(dict(trade_date=pd.Timestamp(day),symbol='000001',name='旧股票',
                            open=9.,high=11.,low=8.,close=10.,pre_close=9.,change=1.,pct_chg=11.,
                            volume=20.,amount=30.,turnover_rate=1.,source='tushare',updated_at=pd.Timestamp('2026-11-09')))
    path.parent.mkdir(parents=True,exist_ok=True)
    pd.DataFrame(records).to_parquet(path,index=False)
    return path


def post_job(client,path,body):
    response=client.post('/api/v1/collection/'+path,json=body)
    assert response.status_code==202,response.text
    return wait_job(client,response.json()['data']['job']['job_id'])


def adopt_daily(client,policy='v4_tushare_native'):
    return post_job(client,'legacy/adopt',{'datasets':['daily'],'daily_policy':policy})


def calendar(app):
    return app.state.collection_service.sync('trade_cal',{'start_date':'20261106','end_date':'20261110','exchange':'SSE'})


def test_inventory_true_dates_and_unknown_initial_collection_time(v51):
    app,upstream=v51
    path=old_daily(app);original=path.read_bytes()
    with TestClient(app) as client:
        cached=client.get('/api/v1/collection/legacy/inventory').json()['data']
        assert cached['status']=='not_scanned'
        job=post_job(client,'legacy/scan',{})
        assert job['status']=='success',job
        data=client.get('/api/v1/collection/legacy/inventory').json()['data']
        daily=next(row for row in data['datasets'] if row['name']=='daily')
        assert daily['rows']==2
        assert daily['min_date']=='20261106' and daily['max_date']=='20261109'
        assert daily['coverage_complete'] is False
        assert daily['collection_started_at'] is None
        assert upstream.calls==[]
        assert path.read_bytes()==original
        files=client.get('/api/v1/collection/legacy/files?dataset=daily&operation=scan').json()['data']
        assert files['total']==1 and files['items'][0]['path']=='daily/000001.parquet'


def test_explicit_adoption_reuses_history_then_converts_with_backup(v51):
    app,upstream=v51
    path=old_daily(app);original=path.read_bytes()
    with TestClient(app) as client:
        blocked=adopt_daily(client,'verified_only')
        assert blocked['status']=='failed'
        assert path.read_bytes()==original
        job=adopt_daily(client)
        assert job['status']=='success',job
        assert path.read_bytes()==original
        assert calendar(app)['status']=='success'
        before=len(upstream.calls)
        body={'dataset':'daily','params':{'start_date':'20261106','end_date':'20261110','ts_code':'000001'},'overlap_days':0}
        plan=client.post('/api/v1/collection/incremental/plan',json=body).json()['data']
        assert len(upstream.calls)==before
        assert plan['summary']['skipped_verified']==2
        assert [p['params']['trade_date'] for p in plan['partitions']]==['20261110']
        job=post_job(client,'incremental/sync',body)
        assert job['status']=='success',job
        frame=pd.read_parquet(path)
        assert len(frame)==3
        assert set(frame['volume_unit'])=={'shares'}
        assert frame.loc[frame.trade_date==pd.Timestamp('20261106'),'volume'].iloc[0]==2000.
        assert frame.loc[frame.trade_date==pd.Timestamp('20261106'),'amount'].iloc[0]==30000.
        backups=list((app.state.cfg.data_dir/'runtime/legacy_backups/daily').glob('*.parquet'))
        assert len(backups)==1 and backups[0].read_bytes()==original
        again=client.post('/api/v1/collection/incremental/plan',json=body).json()['data']
        assert again['partitions']==[] and again['summary']['skipped_verified']==3
        assert [params['trade_date'] for name,params in upstream.calls if name=='daily']==['20261110']


def test_partial_stock_evidence_never_certifies_whole_market(v51):
    app,_=v51
    old_daily(app)
    with TestClient(app) as client:
        adopt_daily(client);calendar(app)
        base='/api/v1/collection/coverage/daily?start_date=20261106&end_date=20261110'
        exact=client.get(base+'&ts_code=000001').json()['data']
        assert exact['summary']['verified']==2
        assert exact['summary']['closed']==2
        assert exact['summary']['pending']==1
        assert exact['items'][0]['source']=='legacy_verified'
        whole=client.get(base).json()['data']
        assert whole['observed']['rows']==2
        assert whole['summary']['verified']==0
        assert whole['summary']['pending']==1 and whole['summary']['unknown']==2
        assert not whole['observed']['coverage_complete']
        status=client.get('/api/v1/collection/status').json()['data']
        daily=next(item for item in status['datasets'] if item['name']=='daily')
        assert daily['first_recorded_attempt'] is None


def test_failed_refresh_keeps_old_rows_and_appears_in_coverage(v51):
    app,upstream=v51
    with TestClient(app) as client:
        body={'dataset':'daily','params':{'trade_date':'20261109','ts_code':'000001'}}
        assert post_job(client,'incremental/sync',body)['status']=='success'
        upstream.failure='permission denied'
        failed=post_job(client,'incremental/sync',body)
        assert failed['status']=='failed',failed
        coverage=client.get('/api/v1/collection/coverage/daily?start_date=20261109&end_date=20261109&ts_code=000001').json()['data']
        assert coverage['summary']['failed']==1
        assert coverage['items'][0]['rows']==1
        assert coverage['items'][0]['last_success']
        assert 'permission' in coverage['items'][0]['error']
        assert not coverage['items'][0]['coverage_complete']
        body['overlap_days']=0
        plan=client.post('/api/v1/collection/incremental/plan',json=body).json()['data']
        assert plan['summary']['failed']==1 and len(plan['partitions'])==1


def test_empty_result_not_suspension_or_verified(v51):
    app,upstream=v51
    upstream.empty=True
    with TestClient(app) as client:
        body={'dataset':'daily','params':{'trade_date':'20261109','ts_code':'000001'},'overlap_days':0}
        job=post_job(client,'incremental/sync',body)
        assert job['status']=='partial'
        data=client.get('/api/v1/collection/coverage/daily?start_date=20261109&end_date=20261109&ts_code=000001').json()['data']
        assert data['summary']['empty']==1 and data['summary']['verified']==0
        assert data['items'][0]['rows']==0
        assert '不能直接判定为停牌' in data['items'][0]['reason']


def test_unknown_calendar_not_guessed_closed(v51):
    app,_=v51
    with TestClient(app) as client:
        data=client.get('/api/v1/collection/coverage/daily?start_date=20261107&end_date=20261108').json()['data']
        assert data['summary']['closed']==0 and data['summary']['unknown']==2
        assert data['calendar_complete'] is False


def test_existing_symbols_mode_is_based_on_adopted_evidence(v51):
    app,upstream=v51
    old_daily(app)
    with TestClient(app) as client:
        body={'dataset':'daily','params':{'start_date':'20261106','end_date':'20261110'},'universe':'existing_symbols','overlap_days':0}
        assert client.post('/api/v1/collection/incremental/plan',json=body).status_code==400
        assert adopt_daily(client)['status']=='success';calendar(app)
        plan=client.post('/api/v1/collection/incremental/plan',json=body).json()['data']
        assert plan['summary']['existing_symbols']==1
        assert plan['summary']['skipped_verified']==2
        assert len(plan['partitions'])==1
        assert post_job(client,'incremental/sync',body)['status']=='success'
        assert len(pd.read_parquet(app.state.cfg.data_dir/'daily/000001.parquet'))==3


def test_shortline_narrow_projection_keeps_other_old_symbols_and_repeated_dates(v51):
    app,_=v51
    engine=app.state.limit_up_engine
    def record(code):
        return dict(ts_code=code,trade_date='20261109',name=code,limit='U',close=10.)
    engine.repo.upsert_daban_table('daban_limit_list_d',normalize_for_table('limit_list_d',pd.DataFrame([record('000001.SZ'),record('000002.SZ')])),'20261109')
    # Repeated YYYYMMDD input must normalize before deleting the old day.
    engine.repo.upsert_daban_table('daban_limit_list_d',normalize_for_table('limit_list_d',pd.DataFrame([record('000001.SZ'),record('000002.SZ')])),'20261109')
    app.state.collection_service.repo.merge_rows('limit_list_d',pd.DataFrame([record('000001.SZ')]),'test')
    with TestClient(app):
        app.state.collection_operations.materialize('limit_list_d',{'trade_date':'20261109','ts_code':'000001.SZ','limit_type':'U'})
        actual=engine.repo.query_df('SELECT ts_code FROM daban_limit_list_d ORDER BY ts_code')
        assert list(actual.ts_code)==['000001.SZ','000002.SZ']


def test_shortline_replacement_rejects_invalid_keys_and_cross_market_overwrites(v51):
    app, _ = v51
    repo = app.state.limit_up_engine.repo
    table = 'daban_limit_list_ths'
    day = '20261109'
    rows = pd.DataFrame([
        {'trade_date': day, 'ts_code': '000001.SZ', 'limit_type': '涨停池', 'market_type': 'HS'},
        {'trade_date': day, 'ts_code': '000002.SZ', 'limit_type': '涨停池', 'market_type': 'GEM'},
    ])
    repo.upsert_daban_table(table, rows, day)
    with pytest.raises(ValueError, match='outside the replacement scope'):
        repo.upsert_daban_scope(table, rows.assign(market_type='HS'), day, market='HS')
    with pytest.raises(duckdb.ConstraintException, match='NOT NULL'):
        repo.upsert_daban_table(table, rows.iloc[:1].assign(ts_code=None), day)
    assert repo.query_df(f'SELECT ts_code, market_type FROM {table} ORDER BY ts_code').values.tolist() == [
        ['000001.SZ', 'HS'], ['000002.SZ', 'GEM'],
    ]
    updated = rows.iloc[:1].assign(price=18.)
    repo.upsert_daban_scope(table, updated, day, market='HS')
    actual = repo.query_df(f'SELECT ts_code, price FROM {table} ORDER BY ts_code')
    assert list(actual.ts_code) == ['000001.SZ', '000002.SZ']
    assert actual.price.iloc[0] == 18. and pd.isna(actual.price.iloc[1])


def test_exact_pool_coverage_does_not_claim_all_pools(v51):
    app,_=v51
    repo=app.state.collection_service.repo
    params={'trade_date':'20261109','ts_code':'000001.SZ','limit_type':'涨停池','market':'HS'}
    repo.merge_rows('limit_list_ths',pd.DataFrame([params]),'test_fixture')
    repo.record_partition('limit_list_ths',params,'success',rows=1,complete=True)
    with TestClient(app) as client:
        base='/api/v1/collection/coverage/limit_list_ths?start_date=20261109&end_date=20261109&ts_code=000001'
        assert client.get(base).json()['data']['summary']['verified']==0
        exact=client.get(base+'&limit_type=涨停池&market=HS').json()['data']
        assert exact['summary']['verified']==1 and exact['items'][0]['params']==params


def test_coverage_observed_rows_follow_pool_market_and_exchange_selectors(v51):
    app,_=v51
    repo=app.state.collection_service.repo
    repo.merge_rows('limit_list_ths',pd.DataFrame([dict(ts_code='000001.SZ',trade_date='20261109',limit_type='涨停池',market='HS')]),'legacy_test')
    repo.merge_rows('stock_basic',pd.DataFrame([dict(ts_code='000001.SZ',name='A',exchange='SZSE',list_status='L')]),'legacy_test')
    repo.record_partition('stock_basic',{'exchange':'SZSE','list_status':'L'},'success',rows=1)
    with TestClient(app) as client:
        base='/api/v1/collection/coverage/limit_list_ths?start_date=20261109&end_date=20261109'
        gem=client.get(base+'&limit_type=涨停池&market=GEM').json()['data']
        assert gem['observed']['rows']==0
        hs=client.get(base+'&limit_type=涨停池&market=HS').json()['data']
        assert hs['observed']['rows']==1
        stocks=client.get('/api/v1/collection/coverage/stock_basic?exchange=SSE&list_status=L').json()['data']
        assert stocks['observed']['rows']==0 and stocks['items']==[]


def test_existing_symbols_missing_calendar_after_dependency_is_failure(v51,monkeypatch):
    app,_=v51
    old_daily(app)
    with TestClient(app) as client:
        assert adopt_daily(client)['status']=='success'
        ops=app.state.incremental_operations
        blocked={'status':'blocked','dataset':'daily','summary':{},'partitions':[],
                 'dependencies':[{'dataset':'trade_cal','params':{'start_date':'20261109','end_date':'20261110'}}]}
        monkeypatch.setattr(ops,'plan',lambda payload:blocked)
        monkeypatch.setattr(app.state.collection_service,'sync',lambda *a,**kw:{'status':'success'})
        called=[]
        monkeypatch.setattr(app.state.collection_operations,'materialize',lambda *a:called.append(a))
        job=post_job(client,'incremental/sync',{'dataset':'daily','params':{'start_date':'20261109','end_date':'20261110'},'universe':'existing_symbols'})
        assert job['status']=='failed'
        assert not called


def test_inventory_partial_failure_is_not_green_success(v51):
    app,_=v51
    path=app.state.cfg.data_dir/'daily/broken.parquet'
    path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'corrupt parquet')
    with TestClient(app) as client:
        job=post_job(client,'legacy/scan',{})
        assert job['status']=='partial'
        page=client.get('/api/v1/collection/legacy/files?status=failed&operation=scan').json()['data']
        assert page['total']==1
        assert page['items'][0]['error']


def test_coverage_filters_failures_over_whole_scope_before_paging(v51):
    app,_=v51
    app.state.collection_service.repo.record_partition('daily',{'trade_date':'20261110','ts_code':'000001.SZ'},'failed',rows=0,error='late failure')
    with TestClient(app) as client:
        data=client.get('/api/v1/collection/coverage/daily?start_date=20261101&end_date=20261110&ts_code=000001&status=failed&limit=1').json()['data']
        assert data['total']==1 and data['unfiltered_total']==10
        assert data['items'][0]['date']=='20261110' and data['items'][0]['error']=='late failure'


def test_current_storage_gap_not_green_from_old_success_log(v51):
    app,_=v51
    with TestClient(app) as client:
        body={'dataset':'daily','params':{'trade_date':'20261109','ts_code':'000001'}}
        assert post_job(client,'incremental/sync',body)['status']=='success'
        repo=app.state.collection_service.repo
        with repo._lock:
            repo.conn.execute('DELETE FROM collection_daily')
        data=client.get('/api/v1/collection/coverage/daily?start_date=20261109&end_date=20261109&ts_code=000001').json()['data']
        assert data['summary']['verified']==0
        assert data['items'][0]['storage_gap'] is True
        assert data['items'][0]['rows']==0
        body['overlap_days']=0
        plan=client.post('/api/v1/collection/incremental/plan',json=body).json()['data']
        assert plan['partitions'][0]['reason']=='storage_gap'


def test_network_failure_cannot_be_hidden_by_future_legacy_mtime(v51):
    app,_=v51
    repo=app.state.collection_service.repo
    repo.record_partition('daily',{'trade_date':'20261109','ts_code':'000001.SZ'},'success',rows=1,source='legacy_verified',observed_at='2099-01-01T00:00:00+00:00')
    repo.record_partition('daily',{'trade_date':'20261109'},'failed',error='actual network failure',source='network',observed_at='2026-11-09T16:00:00+00:00')
    with TestClient(app) as client:
        data=client.get('/api/v1/collection/coverage/daily?start_date=20261109&end_date=20261109&ts_code=000001').json()['data']
        assert data['summary']['failed']==1
        assert data['items'][0]['source']=='network'
        assert data['items'][0]['error']=='actual network failure'
