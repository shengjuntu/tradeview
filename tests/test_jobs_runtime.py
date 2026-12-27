import json
import threading
import time

import pytest

from trade_view.server.jobs import JobManager, SQLiteJobDatabase


def wait_terminal(jm, job_id):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        row = jm.get_job(job_id)
        if row['terminal']:
            return row
        time.sleep(0.01)
    raise AssertionError('worker did not reach a terminal state')


def test_restart_marks_legacy_unfinished_tasks_interrupted(tmp_path):
    db = SQLiteJobDatabase(tmp_path / 'jobs.sqlite')
    for status in ('queued', 'running'):
        db.execute('INSERT INTO system_job(job_id, job_type, status, created_at) VALUES (?,?,?,?)', [status, 'test', status, '2026-01-01'])
    jm = JobManager(db)
    try:
        for job_id in ('queued', 'running'):
            assert jm.get_job(job_id)['status'] == 'interrupted'
            assert jm.get_job(job_id)['terminal'] is True
        assert jm.health()['interrupted_jobs'] == 2
    finally:
        jm.shutdown()


def test_idempotency_is_atomic_and_payload_bound(tmp_path):
    jm = JobManager(SQLiteJobDatabase(tmp_path / 'jobs.sqlite'))
    try:
        first = jm.submit('test', {'x': 1}, lambda *_: {}, idempotency_key='one')
        second = jm.submit('test', {'x': 1}, lambda *_: {}, idempotency_key='one')
        assert first == second
        with pytest.raises(ValueError, match='different parameters'):
            jm.submit('test', {'x': 2}, lambda *_: {}, idempotency_key='one')
        assert wait_terminal(jm, first)['status'] == 'success'
        assert len(jm.list_jobs()) == 1
    finally:
        jm.shutdown()


def test_secrets_are_not_persisted_or_returned(tmp_path):
    jm = JobManager(SQLiteJobDatabase(tmp_path / 'jobs.sqlite'))
    secret = 'synthetic-credential-123456'
    observed = []
    def runner(_jm, _job_id, payload):
        observed.append(payload['nested']['token'])
        raise RuntimeError('remote API rejected ' + payload['nested']['token'])
    try:
        job_id = jm.submit('test', {'nested': {'token': secret}, 'symbol': '000001'}, runner)
        row = wait_terminal(jm, job_id)
        assert observed == [secret]
        assert row['status'] == 'failed'
        assert secret not in json.dumps(row)
        stored = jm.db.fetch_one('SELECT * FROM system_job WHERE job_id=?', [job_id])
        assert secret not in json.dumps(stored)
        assert row['payload']['nested']['token'] == '[REDACTED]'
    finally:
        jm.shutdown()


def test_partial_failed_normalized_and_result_parsed(tmp_path):
    jm = JobManager(SQLiteJobDatabase(tmp_path / 'jobs.sqlite'))
    try:
        job_id = jm.submit('test', {}, lambda *_: {'status': 'partial_failed', 'rows': 2})
        row = wait_terminal(jm, job_id)
        assert row['status'] == 'partial'
        assert row['result']['rows'] == 2
    finally:
        jm.shutdown()


def test_queued_cancel_does_not_run_and_running_cancel_waits_for_ack(tmp_path):
    jm = JobManager(SQLiteJobDatabase(tmp_path / 'jobs.sqlite'))
    entered, released, acknowledged = threading.Event(), threading.Event(), threading.Event()
    ran = []
    def blocking(_jm, job_id, payload):
        entered.set()
        assert released.wait(2)
        _jm.check_cancelled(job_id)
        acknowledged.set()
        return {}
    try:
        first = jm.submit('block', {}, blocking)
        assert entered.wait(2)
        second = jm.submit('queued', {}, lambda *_: ran.append(True))
        assert jm.cancel(second)['status'] == 'cancelled'
        assert jm.cancel(first)['status'] == 'running'
        released.set()
        assert wait_terminal(jm, first)['status'] == 'cancelled'
        assert acknowledged.is_set() is False
        assert ran == []
    finally:
        released.set()
        jm.shutdown()


def test_progress_and_item_serialization(tmp_path):
    jm = JobManager(SQLiteJobDatabase(tmp_path / 'jobs.sqlite'))
    def runner(_jm, job_id, payload):
        _jm.set_progress(job_id, 1, total=2, current_item='000001', success_count=1)
        _jm.record_item(job_id, 1, '000001', 'success', rows=3)
        return {'rows': 3}
    try:
        job_id = jm.submit('test', {}, runner)
        row = wait_terminal(jm, job_id)
        assert row['progress_current'] == 1
        assert jm.get_job_items(job_id)[0]['rows'] == 3
        assert jm.health()['worker_alive']
    finally:
        jm.shutdown()


def test_legacy_persisted_credentials_scrubbed_from_messages_and_items(tmp_path):
    jm = JobManager(SQLiteJobDatabase(tmp_path / 'jobs.sqlite'))
    legacy_secret = 'old-synthetic-credential-456'
    try:
        jm.db.execute('INSERT INTO system_job(job_id, job_type, status, created_at, payload_json, message) VALUES (?,?,?,?,?,?)',
                      ['old', 'test', 'failed', '2026-01-01', json.dumps({'token': legacy_secret}), 'Rejected ' + legacy_secret])
        jm.db.execute('INSERT INTO system_job_item(job_id, seq_no, item_key, status, detail_json, message) VALUES (?,?,?,?,?,?)',
                      ['old', 1, 'stock', 'failed', json.dumps({'error': 'Rejected ' + legacy_secret}), 'Rejected ' + legacy_secret])
        assert legacy_secret not in json.dumps(jm.get_job('old'))
        assert legacy_secret not in json.dumps(jm.get_job_items('old'))
    finally:
        jm.shutdown()


def test_shutdown_reports_blocking_worker_still_alive(tmp_path, monkeypatch):
    jm = JobManager(SQLiteJobDatabase(tmp_path / 'jobs.sqlite'))
    entered, released = threading.Event(), threading.Event()
    def blocking(*_):
        entered.set()
        released.wait(3)
        return {}
    job_id = jm.submit('block', {}, blocking)
    assert entered.wait(2)
    original_join = jm._worker.join
    monkeypatch.setattr(jm._worker, 'join', lambda timeout=None: None)
    try:
        jm.shutdown()
        health = jm.health()
        assert health['worker_alive'] is True
        assert health['accepting_jobs'] is False
        assert jm.get_job(job_id)['status'] == 'interrupted'
    finally:
        released.set()
        original_join(timeout=3)
