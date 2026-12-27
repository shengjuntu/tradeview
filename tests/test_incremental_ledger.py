from pathlib import Path

import pandas as pd
import pytest

from trade_view.collection.repository import CollectionRepository, normalize_partition_params, partition_key


@pytest.fixture
def repo(tmp_path):
    r = CollectionRepository(tmp_path)
    yield r
    r.close()


def daily(day='20260105', code='000001.SZ', close=10):
    return {'ts_code': code, 'trade_date': day, 'open': 10, 'high': max(11, close),
            'low': min(9, close), 'close': close, 'pre_close': 10, 'vol': 10, 'amount': 5}


def test_partition_identity_canonicalizes_but_never_broadens():
    assert partition_key('daily', {'trade_date': '2026-01-05', 'ts_code': '000001'}) == partition_key('daily', {'ts_code': '000001.SZ', 'trade_date': '20260105'})
    assert partition_key('daily', {'trade_date': '20260105'}) != partition_key('daily', {'trade_date': '20260105', 'ts_code': '000001'})
    assert normalize_partition_params('limit_list_ths', {'trade_date': '20260105', 'limit_type': '连板池', 'market': 'HS'})['limit_type'] == '连扳池'


def test_failed_and_empty_refresh_retain_prior_success_evidence(repo):
    p = {'trade_date': '20260105', 'ts_code': '000001.SZ'}
    repo.record_partition('daily', p, 'success', 2, run_id='good', observed_at='2026-01-06T00:00:00Z')
    before = repo.partition_records('daily')[0]
    assert before['complete'] and before['rows'] == 2
    repo.record_partition('daily', p, 'failed', run_id='bad', error='upstream failed')
    failed = repo.partition_records('daily')[0]
    assert failed['status'] == 'failed' and not failed['complete']
    assert failed['last_success'] == before['last_success']
    assert failed['rows'] == 2 and failed['attempt_rows'] == 0 and failed['last_success_run_id'] == 'good'
    repo.record_partition('daily', p, 'empty', run_id='blank')
    empty = repo.partition_records('daily')[0]
    assert empty['status'] == 'empty' and empty['last_success'] == before['last_success']
    assert empty['rows'] == 2 and not empty['complete']


def test_reopen_retains_ledger_and_marks_running_interrupted(tmp_path):
    repo = CollectionRepository(tmp_path)
    repo.record_partition('daily', {'trade_date': '20260105'}, 'running')
    repo.record_partition('daily', {'trade_date': '20260106'}, 'success', 3)
    repo.close()
    reopened = CollectionRepository(tmp_path)
    try:
        reopened.recover_runs()
        rows = {x['params']['trade_date']: x for x in reopened.partition_records('daily')}
        assert rows['20260105']['status'] == 'interrupted'
        assert rows['20260106']['status'] == 'success' and rows['20260106']['complete']
    finally:
        reopened.close()


def test_legacy_observed_rows_do_not_imply_full_market_completeness(repo):
    p = {'trade_date': '20260105', 'ts_code': '000001'}
    repo.record_partition('daily', p, 'success', 1, source='legacy', complete=False)
    item = repo.partition_records('daily')[0]
    assert not item['complete'] and item['params']['ts_code'] == '000001.SZ'
    repo.record_partition('daily', p, 'success', 1, source='legacy_verified', complete=True)
    assert repo.partition_records('daily')[0]['complete']
    assert all('ts_code' in x['params'] for x in repo.partition_records('daily'))


def test_merge_rows_inserts_missing_without_overwriting_network(repo):
    repo.upsert('daily', pd.DataFrame([daily(close=10)]), {'trade_date': '20260105'}, 'network')
    inserted = repo.merge_rows('daily', pd.DataFrame([daily(close=8), daily('20260106')]), 'legacy')
    assert inserted == 1
    rows = {x['trade_date']: x for x in repo.query('daily')['items']}
    assert rows['20260105']['close'] == 10
    assert rows['20260105']['data_version'] == 'network'
    assert rows['20260106']['data_version'] == 'legacy'
    assert rows['20260106']['volume_shares'] == 1000
    assert repo.partition_records('daily') == []


def test_merge_rows_atomic_validation(repo):
    repo.merge_rows('daily', pd.DataFrame([daily()]), 'first')
    bad = pd.DataFrame([daily('20260106'), {'ts_code': 'broken', 'trade_date': '20260107'}])
    with pytest.raises(ValueError):
        repo.merge_rows('daily', bad, 'bad')
    assert repo.query('daily')['total'] == 1


def test_invalid_ledger_inputs_do_not_create_records(repo):
    for kwargs in [{'status': 'unknown'}, {'status': 'success', 'rows': -1}, {'status': 'success', 'source': 'unsafe'}, {'status': 'success', 'observed_at': 'bad'}]:
        with pytest.raises(ValueError):
            repo.record_partition('daily', {'trade_date': '20260105'}, **kwargs)
    assert repo.partition_records('daily') == []


def test_backfill_v5_manifest_uses_latest_attempt_once(repo):
    p = {'trade_date': '20260105', 'ts_code': '000001'}
    repo.start_run('old_good', 'daily', p)
    repo.finish_run('old_good', 'success', 1, [{'params': p, 'status': 'success', 'rows': 1}])
    repo.start_run('old_bad', 'daily', p)
    repo.finish_run('old_bad', 'failed', 0, [{'params': p, 'status': 'failed', 'rows': 0, 'error': 'retry needed'}])
    with repo._manifest() as db:
        db.execute("UPDATE collection_run SET created_at='2026-01-01T00:00:00Z',finished_at='2026-01-01T00:00:01Z' WHERE run_id='old_good'")
        db.execute("UPDATE collection_run SET created_at='2026-01-02T00:00:00Z',finished_at='2026-01-02T00:00:01Z' WHERE run_id='old_bad'")
    repo.recover_runs()
    item = repo.partition_records('daily')[0]
    assert item['status'] == 'failed' and not item['complete']
    assert item['rows'] == 1 and item['last_success'].startswith('2026-01-01')
    assert item['last_attempt'].startswith('2026-01-02')
    repo.record_partition('daily', p, 'success', 2, run_id='new')
    repo.recover_runs()
    assert repo.partition_records('daily')[0]['run_id'] == 'new'


def test_old_adoption_does_not_overwrite_newer_failure_or_success(repo):
    p = {'trade_date': '20260105', 'ts_code': '000001'}
    repo.record_partition('daily', p, 'success', 1, observed_at='2026-01-07T00:00:00Z', run_id='new')
    repo.record_partition('daily', p, 'failed', observed_at='2026-01-08T00:00:00Z', run_id='failed')
    repo.record_partition('daily', p, 'success', 1, source='legacy_verified', observed_at='2026-01-06T00:00:00Z', run_id='old')
    row = repo.partition_records('daily')[0]
    assert row['status'] == 'failed' and row['run_id'] == 'failed'
    assert row['last_success_run_id'] == 'new'


def test_filtered_ledger_includes_covering_fullmarket_and_only_requested_symbol(repo):
    repo.record_partitions('daily', [
        {'params': {'trade_date': '20260105'}, 'status': 'success', 'rows': 2},
        {'params': {'trade_date': '20260106', 'ts_code': '000001'}, 'status': 'success', 'rows': 1},
        {'params': {'trade_date': '20260106', 'ts_code': '600000'}, 'status': 'success', 'rows': 1},
        {'params': {'trade_date': '20260102', 'ts_code': '000001'}, 'status': 'success', 'rows': 1},
    ])
    result = repo.partition_records('daily', ts_code='000001', start_date='2026-01-05', end_date='20260106')
    assert len(result) == 2
    assert {r['params'].get('ts_code') for r in result} == {None, '000001.SZ'}
    assert len(repo.partition_records('daily')) == 4


def test_filtered_calendar_ranges_intersect(repo):
    repo.record_partitions('trade_cal', [
        {'params': {'start_date': '20260101', 'end_date': '20260131'}, 'status': 'success', 'rows': 31},
        {'params': {'start_date': '20260301', 'end_date': '20260331'}, 'status': 'success', 'rows': 31},
    ])
    result = repo.partition_records('trade_cal', start_date='20260115', end_date='20260215')
    assert len(result) == 1 and result[0]['params']['start_date'] == '20260101'


def test_batch_invalid_entry_rolls_back_entire_batch(repo):
    with pytest.raises(ValueError):
        repo.record_partitions('daily', [
            {'params': {'trade_date': '20260105'}, 'status': 'success', 'rows': 2},
            {'params': {'trade_date': 'broken'}, 'status': 'success', 'rows': 1},
        ])
    assert repo.partition_records('daily') == []


def test_scope_columns_migrate_old_ledger_without_json_extension(tmp_path):
    import sqlite3
    repo = CollectionRepository(tmp_path)
    repo.record_partition('daily', {'trade_date': '20260105', 'ts_code': '000001'}, 'success', rows=1)
    repo.close()
    # Simulate the pre-index ledger by dropping new index columns via a table rebuild.
    path = tmp_path / 'collection/manifests.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE collection_partition RENAME TO old_ledger')
        db.execute('''CREATE TABLE collection_partition (partition_id TEXT PRIMARY KEY,dataset TEXT NOT NULL,params_json TEXT NOT NULL,status TEXT NOT NULL,last_attempt TEXT NOT NULL,last_success TEXT,rows INTEGER NOT NULL DEFAULT 0,attempt_rows INTEGER NOT NULL DEFAULT 0,source TEXT NOT NULL,complete INTEGER NOT NULL DEFAULT 0,run_id TEXT,last_success_run_id TEXT,error TEXT)''')
        db.execute('''INSERT INTO collection_partition SELECT partition_id,dataset,params_json,status,last_attempt,last_success,rows,attempt_rows,source,complete,run_id,last_success_run_id,error FROM old_ledger''')
        db.execute('DROP TABLE old_ledger')
        db.execute("DELETE FROM collection_migration WHERE name='partition_scope_columns_v2'")
    migrated = CollectionRepository(tmp_path)
    try:
        result = migrated.partition_records('daily', ts_code='000001', start_date='20260105', end_date='20260105')
        assert len(result) == 1
        assert result[0]['ts_code'] == '000001.SZ' and result[0]['trade_date'] == '20260105'
    finally:
        migrated.close()


def test_fullmarket_lookup_does_not_load_symbol_ledger(repo):
    repo.record_partitions('daily', [
        {'params': {'trade_date': '20260105'}, 'status': 'success', 'rows': 2},
        {'params': {'trade_date': '20260105', 'ts_code': '000001'}, 'status': 'success', 'rows': 1},
    ])
    rows = repo.partition_records('daily', full_market_only=True)
    assert len(rows) == 1 and 'ts_code' not in rows[0]['params']


def test_future_legacy_mtime_cannot_overwrite_network_failure(repo):
    p={'trade_date':'20260105','ts_code':'000001.SZ'}
    repo.record_partition('daily',p,'success',rows=1,source='network',observed_at='2026-01-07T00:00:00Z')
    repo.record_partition('daily',p,'failed',source='network',observed_at='2026-01-08T00:00:00Z',error='retry needed')
    repo.record_partition('daily',p,'success',rows=1,source='legacy_verified',complete=True,observed_at='2050-01-01T00:00:00Z')
    row=repo.partition_records('daily')[0]
    assert row['status']=='failed' and row['source']=='network' and not row['complete']
    assert row['error']=='retry needed'


def test_network_attempt_supersedes_future_dated_legacy_evidence(repo):
    p={'trade_date':'20260105','ts_code':'000001.SZ'}
    repo.record_partition('daily',p,'success',rows=1,source='legacy_verified',observed_at='2050-01-01T00:00:00Z')
    repo.record_partition('daily',p,'failed',source='network',observed_at='2026-01-08T00:00:00Z',error='retry needed')
    row=repo.partition_records('daily')[0]
    assert row['status']=='failed' and row['source']=='network' and not row['complete']


def test_legacy_revision_conflict_is_read_only_and_rejected(repo):
    repo.merge_rows('daily',pd.DataFrame([daily(close=10)]),'legacy_adopt_first')
    original=repo.query('daily')['items'][0]
    with pytest.raises(ValueError,match='旧数据修订冲突'):
        repo.assert_legacy_compatible('daily',pd.DataFrame([daily(close=10.8)]))
    assert repo.query('daily')['items'][0]==original
    assert repo.partition_records('daily')==[]


def test_equivalent_legacy_values_allow_native_numeric_and_date_types(repo):
    repo.merge_rows('daily',pd.DataFrame([daily(close=10)]),'legacy_adopt_first')
    revised=daily(close=10)
    revised['close']='10.0'
    revised['trade_date']='2026-01-05'
    revised['pre_close']=None
    repo.assert_legacy_compatible('daily',pd.DataFrame([revised]))


def test_network_values_remain_authoritative_on_legacy_adoption(repo):
    repo.upsert('daily',pd.DataFrame([daily(close=10.8)]),{'trade_date':'20260105'},'collect_network_latest')
    repo.assert_legacy_compatible('daily',pd.DataFrame([daily(close=10)]))
    assert repo.merge_rows('daily',pd.DataFrame([daily(close=10)]),'legacy_adopt_old')==0
    assert repo.query('daily')['items'][0]['close']==10.8


def test_partition_rows_is_scoped_and_refuses_missing_scope(repo):
    repo.upsert('daily',pd.DataFrame([daily('20260105'),daily('20260105',code='000002.SZ')]),{'trade_date':'20260105'},'collect_one')
    repo.upsert('daily',pd.DataFrame([daily('20260106')]),{'trade_date':'20260106'},'collect_two')
    assert repo.partition_rows('daily',{'trade_date':'20260105'})==2
    assert repo.partition_rows('daily',{'trade_date':'20260105','ts_code':'000001'})==1
    assert repo.partition_rows('daily',{'trade_date':'20260104'})==0
    with pytest.raises(ValueError):repo.partition_rows('daily',{})
