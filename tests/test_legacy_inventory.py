from __future__ import annotations

from pathlib import Path
import hashlib
import os

import duckdb
import pandas as pd
import pytest

from trade_view.collection.legacy import LegacyInventory
from trade_view.collection.service import CollectionService


def daily_frame(schema2=False, source='tushare'):
    frame = pd.DataFrame([
        dict(trade_date='20260105', symbol='000001', name='Example', open=10.,high=11.,low=9.,close=10.5,
             pre_close=10.,change=.5,pct_chg=5.,volume=100.,amount=1000.,source=source),
        dict(trade_date='20260107', symbol='000001', name='Example', open=10.5,high=11.,low=10.,close=10.7,
             pre_close=10.5,change=.2,pct_chg=2.,volume=200.,amount=2000.,source=source),
    ])
    if schema2:
        frame['ts_code']='000001.SZ'
        frame['provider']='tushare'
        frame['adjustment']='unadjusted'
        frame['volume_unit']='shares'
        frame['amount_unit']='CNY'
        frame['price_unit']='CNY'
        frame['bar_schema_version']='2'
    return frame


def save(root, relative, frame):
    path=root/relative
    path.parent.mkdir(parents=True,exist_ok=True)
    frame.to_parquet(path,index=False)
    return path


@pytest.fixture
def collection(tmp_path):
    svc=CollectionService(tmp_path,settings={'request_interval':0})
    yield svc
    svc.close()


def test_inventory_observed_dates_not_fabricated_completeness(tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame())
    before=path.read_bytes()
    scan=LegacyInventory(tmp_path).scan()
    row=next(item for item in scan['datasets'] if item['name']=='daily')
    assert row['files']==1 and row['rows']==2 and row['symbols_count']==1
    assert (row['min_date'],row['max_date'])==('20260105','20260107')
    assert row['coverage_complete'] is False
    assert row['collection_started_at'] is None
    assert row['confirmation_required_files']==1
    assert 'gap' not in row
    assert path.read_bytes()==before
    assert LegacyInventory(tmp_path).last_scan()['scanned_at']==scan['scanned_at']


def test_scan_corrupt_file_and_existing_database_counts(tmp_path):
    bad=tmp_path/'fundamentals/raw/income/broken.parquet'
    bad.parent.mkdir(parents=True);bad.write_bytes(b'bad parquet')
    dbpath=tmp_path/'company_graph/company_graph.duckdb';dbpath.parent.mkdir(parents=True)
    conn=duckdb.connect(str(dbpath))
    conn.execute('create table docs(ts_code varchar,ann_date varchar,status varchar)')
    conn.execute("insert into docs values ('000001.SZ','20260105','failed')")
    conn.close()
    scan=LegacyInventory(tmp_path).scan()
    assert scan['status']=='partial'
    assert scan['issues_total']==1
    ds=next(item for item in scan['datasets'] if item['name']=='fundamentals.income')
    assert ds['failed_files']==1 and ds['status']=='failed'
    table=next(table for db in scan['databases'] for table in db['tables'] if table['name']=='docs')
    assert table['rows']==1 and table['min_date']=='20260105'


def test_default_cannot_infer_v4_units(collection,tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame())
    original=path.read_bytes()
    result=LegacyInventory(tmp_path,collection).adopt(['daily'])
    assert result['files_failed']==1
    assert collection.query('daily')['total']==0
    assert path.read_bytes()==original
    assert LegacyInventory(tmp_path).adoption_for_file('daily/000001.parquet') is None


def test_v4_confirmed_adoption_proof_and_exact_scopes(collection,tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame())
    original=path.read_bytes()
    inventory=LegacyInventory(tmp_path,collection)
    result=inventory.adopt(['daily'],daily_policy='v4_tushare_native')
    assert result['status']=='success' and result['files_adopted']==1 and result['rows_inserted']==2
    assert path.read_bytes()==original
    data=collection.export_frame('daily').sort_values('trade_date')
    assert data.iloc[0]['vol']==100.
    assert data.iloc[0]['volume_shares']==10000.
    assert data.iloc[0]['amount_cny']==1000000.
    proof=inventory.adoption_for_file('daily/000001.parquet')
    assert proof['sha256']==hashlib.sha256(original).hexdigest()
    assert proof['units']['volume']=='lots' and proof['units']['amount']=='thousand_CNY'
    evidence=collection.repo.partition_records('daily')
    assert len(evidence)==2 and all(item['complete'] for item in evidence)
    assert all(item['params']['ts_code']=='000001.SZ' for item in evidence)
    assert {item['params']['trade_date'] for item in evidence}=={'20260105','20260107'}
    assert all(item['source']=='legacy_verified' for item in evidence)
    assert inventory.adopt(['daily'],daily_policy='v4_tushare_native')['rows_inserted']==0


def test_schema2_units_converted_back_to_native(collection,tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame(schema2=True))
    result=LegacyInventory(tmp_path,collection).adopt(['daily'])
    assert result['status']=='success'
    row=collection.export_frame('daily').sort_values('trade_date').iloc[0]
    assert row['vol']==1. and row['amount']==1.
    assert row['volume_shares']==100. and row['amount_cny']==1000.
    proof=LegacyInventory(tmp_path).adoption_for_file('daily/000001.parquet')
    assert proof['units']['volume']=='shares'


def test_wrong_source_or_mixed_metadata_remains_blocked(collection,tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame(source='akshare'))
    result=LegacyInventory(tmp_path,collection).adopt(['daily'],daily_policy='v4_tushare_native')
    assert result['status']=='failed'
    assert collection.query('daily')['total']==0
    frame=daily_frame(schema2=True);frame.loc[1,'volume_unit']='lots';frame.to_parquet(path,index=False)
    assert LegacyInventory(tmp_path,collection).adopt(['daily'])['status']=='failed'


def test_adoption_never_overwrites_newer_canonical_or_network_failure(collection,tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame())
    os.utime(path,(1600000000,1600000000))
    fresh=pd.DataFrame([dict(ts_code='000001.SZ',trade_date='20260105',open=20.,high=21.,low=19.,close=20.,pre_close=20.,vol=500.,amount=600.)])
    collection.repo.upsert('daily',fresh,{'ts_code':'000001.SZ','trade_date':'20260105'},'network-new')
    collection.repo.record_partition('daily',{'ts_code':'000001.SZ','trade_date':'20260105'},'failed',source='network',error='Retry failed')
    result=LegacyInventory(tmp_path,collection).adopt(['daily'],daily_policy='v4_tushare_native')
    assert result['status']=='success' and result['rows_inserted']==1
    assert collection.query('daily',trade_date='20260105')['items'][0]['close']==20.
    row=next(row for row in collection.repo.partition_records('daily') if row['params']['trade_date']=='20260105')
    assert row['status']=='failed' and row['source']=='network'


def test_shortline_raw_pools_adopted_as_incomplete_observations(collection,tmp_path):
    raw=pd.DataFrame([
        dict(ts_code='000001.SZ',trade_date='20260105',limit_type='涨停池',name='Example'),
        dict(ts_code='300001.SZ',trade_date='20260105',limit_type='炸板池',name='Other'),
    ])
    path=save(tmp_path,'shortline/limit_up/raw/daban/limit_list_ths/20260105.parquet',raw)
    original=path.read_bytes()
    result=LegacyInventory(tmp_path,collection).adopt(['limit_list_ths'])
    assert result['status']=='success'
    rows=collection.query('limit_list_ths')['items']
    assert {row['market'] for row in rows}=={'HS','GEM'}
    assert path.read_bytes()==original
    evidence=collection.repo.partition_records('limit_list_ths')
    assert len(evidence)==2 and not any(row['complete'] for row in evidence)


def test_symlinks_outside_root_not_read_or_written(collection,tmp_path):
    outside=tmp_path.parent/(tmp_path.name+'-outside.parquet')
    daily_frame().to_parquet(outside,index=False)
    link=tmp_path/'daily/000001.parquet';link.parent.mkdir(exist_ok=True);link.symlink_to(outside)
    scan=LegacyInventory(tmp_path).scan()
    assert scan['issues_total']>=1
    result=LegacyInventory(tmp_path,collection).adopt(['daily'],daily_policy='v4_tushare_native')
    assert result['status']=='failed' and result['files_failed']==1
    assert collection.query('daily')['total']==0
    assert LegacyInventory(tmp_path).adoption_for_file('../'+outside.name) is None


def test_corrupt_cache_and_invalid_selections_are_safe(collection,tmp_path):
    inv=LegacyInventory(tmp_path,collection)
    inv.cache_path.parent.mkdir(parents=True,exist_ok=True);inv.cache_path.write_text('broken')
    assert inv.last_scan() is None
    with pytest.raises(ValueError): inv.adopt(['not-registered'])
    with pytest.raises(ValueError): inv.adopt(['daily'],daily_policy='guess_from_prices')


def test_duplicate_daily_key_is_not_adopted(collection,tmp_path):
    frame=daily_frame();frame=pd.concat([frame,frame.iloc[:1]],ignore_index=True)
    save(tmp_path,'daily/000001.parquet',frame)
    result=LegacyInventory(tmp_path,collection).adopt(['daily'],daily_policy='v4_tushare_native')
    assert result['status']=='failed'
    assert collection.query('daily')['total']==0


def test_scan_and_adoption_cancellation_propagate(collection,tmp_path):
    save(tmp_path,'daily/000001.parquet',daily_frame())
    class JobCancelled(Exception):
        pass
    def cancel(_message):
        raise JobCancelled('stop')
    inv=LegacyInventory(tmp_path,collection)
    with pytest.raises(JobCancelled): inv.scan(progress_callback=cancel)
    assert inv.last_scan() is None
    with pytest.raises(JobCancelled):
        inv.adopt(['daily'],daily_policy='v4_tushare_native',progress_callback=cancel)
    assert inv.adoption_for_file('daily/000001.parquet') is None
    assert collection.query('daily')['total']==0


def test_changed_source_never_gets_verified_ledger_or_hash_proof(collection,tmp_path,monkeypatch):
    from trade_view.collection import legacy
    save(tmp_path,'daily/000001.parquet',daily_frame())
    real_hash=legacy._hash_file
    calls=[]
    def changed_hash(path):
        calls.append(path)
        return real_hash(path) if len(calls)==1 else 'changed'
    monkeypatch.setattr(legacy,'_hash_file',changed_hash)
    inv=LegacyInventory(tmp_path,collection)
    result=inv.adopt(['daily'],daily_policy='v4_tushare_native')
    assert result['status']=='failed'
    assert inv.adoption_for_file('daily/000001.parquet') is None
    assert collection.repo.partition_records('daily')==[]


def test_every_inventory_failure_is_paginated_beyond_summary_cap(tmp_path):
    directory=tmp_path/'fundamentals/raw/income';directory.mkdir(parents=True)
    for index in range(205):
        (directory/f'{index:06}.parquet').write_bytes(b'not-parquet')
    inv=LegacyInventory(tmp_path)
    summary=inv.scan()
    assert summary['issues_total']==205 and len(summary['issues'])==200
    assert summary['issues_truncated'] is True
    first=inv.files(dataset='fundamentals.income',status='failed',limit=100,offset=0,operation='scan')
    last=inv.files(dataset='fundamentals.income',status='failed',limit=100,offset=200,operation='scan')
    assert first['total']==205 and len(first['items'])==100
    assert len(last['items'])==5
    assert first['run_id']==summary['scan_id'] and first['snapshot_complete'] is True
    assert set(row['path'] for row in first['items']).isdisjoint(row['path'] for row in last['items'])


def test_latest_scan_excludes_removed_files_but_history_remains_queryable(tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame())
    inv=LegacyInventory(tmp_path)
    old=inv.scan()
    assert inv.files(dataset='daily',operation='scan')['total']==1
    path.unlink()
    new=inv.scan()
    assert old['scan_id']!=new['scan_id']
    assert inv.files(dataset='daily',operation='scan')['total']==0
    assert inv.files(dataset='daily',run_id=old['scan_id'])['total']==1


def test_all_adoption_errors_persist_beyond_summary_cap(collection,tmp_path):
    directory=tmp_path/'daily';directory.mkdir()
    for index in range(1005):
        (directory/f'{index:06}.parquet').write_bytes(b'not-parquet')
    inv=LegacyInventory(tmp_path,collection)
    result=inv.adopt(['daily'])
    assert result['files_failed']==1005 and len(result['items'])==1000
    assert result['items_total']==1005 and result['items_truncated'] is True
    failures=inv.files(dataset='daily',status='failed',limit=100,offset=1000,operation='adopt')
    assert failures['total']==1005 and len(failures['items'])==5
    assert failures['operation']=='adopt' and failures['snapshot_status']=='failed'
    assert inv.files(dataset='daily',operation='scan')['total']==0


def test_file_ledger_empty_and_filters_safe(tmp_path):
    inv=LegacyInventory(tmp_path)
    assert inv.files()['total']==0
    with pytest.raises(ValueError): inv.files(operation='unsafe')
    save(tmp_path,'daily/000001.parquet',daily_frame())
    inv.scan()
    assert inv.files(dataset="daily' OR 1=1 --")['total']==0
    assert inv.files(status="failed' OR 1=1 --")['total']==0


def test_revised_legacy_daily_is_rejected_before_rows_or_proof_change(collection,tmp_path):
    path=save(tmp_path,'daily/000001.parquet',daily_frame())
    inv=LegacyInventory(tmp_path,collection)
    initial=inv.adopt(['daily'],daily_policy='v4_tushare_native')
    assert initial['status']=='success'
    old_proof=inv.adoption_for_file('daily/000001.parquet')
    old_states=collection.repo.partition_records('daily')
    old_rows=collection.export_frame('daily').sort_values('trade_date').to_dict(orient='records')
    revised=daily_frame();revised.loc[0,'close']=10.8;revised.loc[0,'change']=.8;revised.loc[0,'pct_chg']=8.
    revised.to_parquet(path,index=False)
    revised_bytes=path.read_bytes()
    assert hashlib.sha256(revised_bytes).hexdigest()!=old_proof['sha256']
    result=inv.adopt(['daily'],daily_policy='v4_tushare_native')
    assert result['status']=='failed' and result['files_adopted']==0
    assert result['rows_inserted']==0
    assert path.read_bytes()==revised_bytes
    assert inv.adoption_for_file('daily/000001.parquet')==old_proof
    assert collection.repo.partition_records('daily')==old_states
    assert collection.export_frame('daily').sort_values('trade_date').to_dict(orient='records')==old_rows
    failure=inv.files(dataset='daily',status='failed',operation='adopt')['items'][0]
    assert failure['path']=='daily/000001.parquet'


def test_actionable_validation_errors_are_redacted(collection,tmp_path,monkeypatch):
    from trade_view.collection.legacy import _safe_error
    monkeypatch.setenv('TUSHARE_TOKEN','private-provider-value')
    monkeypatch.setenv('TRADE_VIEW_API_KEY','private-api-value')
    message=_safe_error(ValueError('Confirm units token="other-value" private-provider-value api_key=private-api-value'))
    assert 'Confirm units' in message
    assert 'private-provider-value' not in message and 'private-api-value' not in message and 'other-value' not in message
    save(tmp_path,'daily/000001.parquet',daily_frame())
    inv=LegacyInventory(tmp_path,collection)
    result=inv.adopt(['daily'])
    assert 'explicit compatible policy' in result['items'][0]['error']
    assert 'explicit compatible policy' in inv.files(status='failed',operation='adopt')['items'][0]['error']
