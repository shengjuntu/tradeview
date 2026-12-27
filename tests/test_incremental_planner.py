from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd
import pytest

from trade_view.collection.service import CollectionService
from trade_view.collection import incremental


def bars(day, code='000001.SZ'):
    return pd.DataFrame([{'ts_code':code,'trade_date':day,'open':10.,'high':11.,'low':9.,'close':10.5,
                          'pre_close':10.,'vol':12.,'amount':20.}])


class Upstream:
    def __init__(self):
        self.calls=[]
        self.fail=set()
        self.empty=set()

    def query(self, dataset, **params):
        self.calls.append((dataset, params.copy()))
        if dataset=='trade_cal':
            return pd.DataFrame([{'exchange':params.get('exchange','SSE'),'cal_date':d.strftime('%Y%m%d'),
                                  'is_open':int(d.weekday()<5),'pretrade_date':'20261106'}
                                 for d in pd.date_range(params['start_date'],params['end_date'])])
        day=params.get('trade_date')
        if day in self.fail:
            raise RuntimeError('temporary failure')
        if day in self.empty:
            return pd.DataFrame()
        if dataset=='daily':
            return bars(day,params.get('ts_code','000001.SZ'))
        if dataset=='stock_basic':
            return pd.DataFrame([{'ts_code':params.get('ts_code','000001.SZ'),'symbol':'000001','name':'stock',
                                  'list_status':params.get('list_status','L'),'exchange':params.get('exchange','SZSE')}])
        raise AssertionError(dataset)


@pytest.fixture
def svc(tmp_path):
    sdk=Upstream()
    service=CollectionService(tmp_path, {'request_interval':0,'retries':0}, sdk)
    yield service,sdk
    service.close()


def calendar(service,start='20261101',end='20261113'):
    frame=pd.DataFrame([{'exchange':'SSE','cal_date':d.strftime('%Y%m%d'),'is_open':int(d.weekday()<5),'pretrade_date':'20261030'}
                        for d in pd.date_range(start,end)])
    service.repo.merge_rows('trade_cal',frame,'fixture-calendar')


def test_plan_is_network_free_and_returns_calendar_dependency(svc):
    service,sdk=svc
    plan=service.plan_incremental('daily', {'ts_code':'000001','start_date':'20261109','end_date':'20261110'})
    assert plan['status']=='blocked'
    assert plan['dependencies']==[{'dataset':'trade_cal','params':{'exchange':'SSE','start_date':'20261109','end_date':'20261110'}}]
    assert sdk.calls==[]
    assert service.manifests()==[]


def test_incremental_executes_dependency_and_skips_verified(svc):
    service,sdk=svc
    params={'ts_code':'000001','start_date':'20261109','end_date':'20261110'}
    result=service.sync_incremental('daily',params,overlap_days=0)
    assert result['status']=='success',result
    assert result['download_partitions']==2
    assert [name for name,_ in sdk.calls]==['trade_cal','daily','daily']
    records=service.repo.partition_records('daily')
    assert len(records)==2 and all(r['status']=='success' and r['complete'] for r in records)
    sdk.calls.clear()
    second=service.sync_incremental('daily',params,overlap_days=0)
    assert second['status']=='success'
    assert second['skipped_verified']==2
    assert sdk.calls==[]


def test_checkpoint_survives_service_restart(tmp_path):
    sdk=Upstream()
    params={'trade_date':'20261109','ts_code':'000001.SZ'}
    first=CollectionService(tmp_path, {'request_interval':0,'retries':0},sdk)
    assert first.sync('daily',params)['status']=='success'
    first.close()
    second=CollectionService(tmp_path, {'request_interval':0,'retries':0},sdk)
    try:
        sdk.calls.clear()
        result=second.sync_incremental('daily',params,overlap_days=0)
        assert result['skipped_verified']==1 and sdk.calls==[]
    finally:second.close()


def test_failed_partition_retries_without_redownloading_success(svc):
    service,sdk=svc
    calendar(service)
    params={'ts_code':'000001.SZ','start_date':'20261109','end_date':'20261110'}
    sdk.fail.add('20261110')
    first=service.sync_incremental('daily',params,overlap_days=0)
    assert first['status']=='partial'
    sdk.calls.clear();sdk.fail.clear()
    second=service.sync_incremental('daily',params,overlap_days=0)
    assert second['status']=='success'
    assert second['retry_partitions']==1 and second['skipped_verified']==1
    assert [(name,p.get('trade_date')) for name,p in sdk.calls]==[('daily','20261110')]


def test_latest_failure_overrides_previous_success(svc):
    service,sdk=svc
    params={'ts_code':'000001.SZ','trade_date':'20261109'}
    service.sync('daily',params)
    service.repo.record_partition('daily',params,'failed',complete=False,error='refresh failed')
    plan=service.plan_incremental('daily',params,overlap_days=0)
    assert plan['partitions'][0]['reason']=='retry_failed'
    row=service.repo.partition_records('daily')[0]
    assert row['last_success'] and row['rows']==1 and not row['complete']


def test_overlap_counts_trading_days_not_weekends(svc):
    service,sdk=svc
    calendar(service)
    params={'ts_code':'000001.SZ','start_date':'20261105','end_date':'20261111'}
    assert service.sync('daily',params)['status']=='success'
    sdk.calls.clear()
    plan=service.plan_incremental('daily',params,overlap_days=3)
    assert [p['params']['trade_date'] for p in plan['partitions']]==['20261109','20261110','20261111']
    assert all(p['reason']=='repair_overlap' for p in plan['partitions'])
    assert plan['summary']['skipped_verified']==2
    assert plan['summary']['closed_days']==2
    assert sdk.calls==[]


def test_symbol_observation_never_certifies_full_market(svc):
    service,sdk=svc
    day='20261109'
    service.repo.merge_rows('daily',bars(day),'legacy-file')
    service.repo.record_partition('daily',{'ts_code':'000001.SZ','trade_date':day},'success',rows=1,source='legacy_verified',complete=True)
    symbol=service.plan_incremental('daily',{'ts_code':'000001.SZ','trade_date':day},overlap_days=0)
    whole=service.plan_incremental('daily',{'trade_date':day},overlap_days=0)
    assert symbol['summary']['skipped_verified']==1
    assert whole['summary']['download_partitions']==1
    assert whole['partitions'][0]['reason']=='missing'


def test_complete_full_market_evidence_can_cover_single_symbol(svc):
    service,sdk=svc
    service.sync('daily',{'trade_date':'20261109'})
    plan=service.plan_incremental('daily',{'ts_code':'000001.SZ','trade_date':'20261109'},overlap_days=0)
    assert plan['summary']['skipped_verified']==1


def test_empty_response_ttl_and_recent_repair(svc):
    service,sdk=svc
    params={'trade_date':'20261109','ts_code':'000001.SZ'}
    now=datetime(2026,11,10,12,tzinfo=timezone.utc)
    service.repo.record_partition('daily',params,'empty',complete=False,observed_at=(now-timedelta(hours=1)).isoformat())
    with patch.object(incremental,'_now',return_value=now):
        cached=service.plan_incremental('daily',params,overlap_days=0,retry_empty_days=1)
        assert cached['summary']['skipped_empty']==1
        retry=service.plan_incremental('daily',params,overlap_days=0,retry_empty_days=0)
        assert retry['partitions'][0]['reason']=='retry_empty'
        recent=service.plan_incremental('daily',params,overlap_days=1,retry_empty_days=1)
        assert recent['partitions'][0]['reason']=='repair_overlap'


def test_reference_ttl_and_explicit_refresh(svc):
    service,sdk=svc
    params={'ts_code':'000001.SZ'}
    service.sync('stock_basic',params)
    record=service.repo.partition_records('stock_basic')[0]
    attempted=datetime.fromisoformat(record['last_attempt'])
    with patch.object(incremental,'_now',return_value=attempted+timedelta(hours=1)):
        assert service.plan_incremental('stock_basic',params)['summary']['skipped_verified']==1
        forced=service.plan_incremental('stock_basic',params,refresh_reference=True)
        assert forced['partitions'][0]['reason']=='refresh_reference'
    with patch.object(incremental,'_now',return_value=attempted+timedelta(hours=25)):
        assert service.plan_incremental('stock_basic',params)['partitions'][0]['reason']=='reference_expired'


def test_calendar_only_missing_dates_are_planned(svc):
    service,sdk=svc
    calendar(service,'20261109','20261110')
    plan=service.plan_incremental('trade_cal',{'start_date':'20261109','end_date':'20261112'})
    assert [p['params'] for p in plan['partitions']]==[{'start_date':'20261111','end_date':'20261112','exchange':'SSE'}]
    assert plan['summary']['skipped_verified']==1
    assert sdk.calls==[]


def test_incomplete_legacy_evidence_requires_verification(svc):
    service,sdk=svc
    p={'trade_date':'20261109','ts_code':'000001.SZ'}
    service.repo.record_partition('daily',p,'success',rows=1,source='legacy',complete=False)
    plan=service.plan_incremental('daily',p,overlap_days=0)
    assert plan['partitions'][0]['reason']=='observed_incomplete'


def test_covering_network_failure_beats_future_legacy_symbol_timestamp(svc):
    service,sdk=svc
    service.repo.record_partition('daily',{'trade_date':'20261109'},'failed',source='network',
                                  observed_at='2026-11-10T12:00:00Z',error='market refresh failed')
    service.repo.record_partition('daily',{'trade_date':'20261109','ts_code':'000001.SZ'},'success',
                                  rows=1,source='legacy_verified',complete=True,observed_at='2050-01-01T00:00:00Z')
    plan=service.plan_incremental('daily',{'trade_date':'20261109','ts_code':'000001.SZ'},overlap_days=0)
    assert plan['partitions'][0]['reason']=='retry_failed'
    assert plan['partitions'][0]['source']=='network'


def test_status_retains_quiet_dataset_after_many_unrelated_runs(svc):
    service,sdk=svc
    service.repo.start_run('quiet-daily','daily',{'trade_date':'20261109'})
    service.repo.finish_run('quiet-daily','failed',0,[],error='old dataset needs retry')
    with service.repo._manifest() as db:
        db.executemany('INSERT INTO collection_run(run_id,dataset,status,created_at,finished_at,params_json,rows,raw_paths_json,items_json) VALUES(?,?,?,?,?,?,?,?,?)',[
            (f'other-{i}','stock_basic','success','2026-11-10T12:00:00+00:00','2026-11-10T12:00:01+00:00','{}',0,'[]', '[]' if i==1099 else 'malformed-unused-old-history')
            for i in range(1100)
        ])
    latest=service.repo.latest_manifests()
    assert {r['run_id'] for r in latest}=={'quiet-daily','other-1099'}
    assert len(latest)==2
    status=service.status()
    daily=next(row for row in status['datasets'] if row['name']=='daily')
    assert daily['status']=='failed'
    assert daily['error']=='old dataset needs retry'
    assert sdk.calls==[]


def test_verified_fullmarket_partial_physical_loss_is_replanned(svc):
    service,sdk=svc
    original=sdk.query
    def two_stocks(dataset,**params):
        if dataset=='daily':
            sdk.calls.append((dataset,params.copy()))
            return pd.concat([bars(params['trade_date'],'000001.SZ'),bars(params['trade_date'],'000002.SZ')],ignore_index=True)
        return original(dataset,**params)
    sdk.query=two_stocks
    params={'trade_date':'20261109'}
    assert service.sync('daily',params)['status']=='success'
    assert service.repo.partition_rows('daily',params)==2
    assert service.plan_incremental('daily',params,overlap_days=0)['summary']['skipped_verified']==1
    with service.repo._lock:
        service.repo.conn.execute("DELETE FROM collection_daily WHERE ts_code='000002.SZ'")
    plan=service.plan_incremental('daily',params,overlap_days=0)
    assert plan['summary']['skipped_verified']==0
    assert plan['summary']['storage_gap_partitions']==1
    item=plan['partitions'][0]
    assert item['reason']=='storage_gap' and item['expected_rows']==2 and item['stored_rows']==1
    assert service.repo.partition_records('daily')[0]['status']=='success'


def test_verified_symbol_scope_deleted_from_canonical_is_replanned(svc):
    service,sdk=svc
    params={'ts_code':'000001.SZ','trade_date':'20261109'}
    assert service.sync('daily',params)['status']=='success'
    assert service.plan_incremental('daily',params,overlap_days=0)['partitions']==[]
    with service.repo._lock:
        service.repo.conn.execute('DELETE FROM collection_daily')
    assert service.repo.partition_rows('daily',params)==0
    plan=service.plan_incremental('daily',params,overlap_days=0)
    assert plan['partitions'][0]['reason']=='storage_gap'
    assert plan['partitions'][0]['stored_rows']==0
    sdk.calls.clear()
    assert service.sync_incremental('daily',params,overlap_days=0)['status']=='success'
    assert len(sdk.calls)==1 and service.repo.partition_rows('daily',params)==1


def test_canonical_writes_leave_unconsumed_reader_results_available(svc):
    service, _ = svc
    repo = service.repo
    day = '20261109'
    keep = '000002.SZ'
    assert repo.merge_rows('daily', bars(day, keep), 'baseline') == 1

    # DuckDB 2 keeps even a one-row fetch active until exhausted. Make the
    # remaining row observable to catch fixes that merely discard read results.
    reader = repo.conn.execute('SELECT i FROM range(2) AS t(i) ORDER BY i')
    assert reader.fetchone() == (0,)
    assert repo.upsert('daily', bars(day), {'trade_date': day, 'ts_code': '000001.SZ'}, 'capture') == 1
    assert repo.merge_rows('daily', bars(day, keep), 'reimport') == 0
    assert reader.fetchall() == [(1,)]
    assert repo.partition_rows('daily', {'trade_date': day}) == 2
