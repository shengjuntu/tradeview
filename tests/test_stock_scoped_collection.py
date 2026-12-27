import json
import threading
import time

from fastapi.testclient import TestClient

from trade_view.collection.specialized import SpecializedIncremental
from trade_view.server.app import create_app


DATASET = 'company_graph.announcements'
RANGE = {'start_date': '20260101', 'end_date': '20260331'}


def test_scoped_history_respects_range_source_and_pdf_policy(tmp_path):
    service = SpecializedIncremental(tmp_path, None, None)
    def write(status, provider='tushare', pdf=True, **dates):
        item = {'symbol': '000001', **RANGE, **dates, 'provider': provider, 'download_pdf': pdf,
                'date_basis': 'announcement_date'}
        attempt = service._start('run', DATASET, item)
        service._finish(attempt, status, 0)
        return attempt

    original = write('failed')
    write('success', provider='cninfo')
    write('success', pdf=False)
    write('success', end_date='20260201')
    assert service.history_page(status='failed')['items'][0]['retryable']
    req = service.failed_scope(original)
    assert req['provider'] == 'tushare' and req['download_pdf'] and req['end_date'] == RANGE['end_date']
    second = write('interrupted')
    rows = {r['attempt_id']: r for r in service.history()}
    assert rows[second]['retryable'] and not rows[original]['retryable']
    write('success', start_date='20251230', end_date='20260415')
    assert not any(r['retryable'] for r in service.history_page(status='interrupted')['items'])


def test_resume_after_restart_skips_durable_completed_attempts(tmp_path, monkeypatch):
    monkeypatch.delenv('TRADE_VIEW_API_KEY', raising=False)
    cfg = tmp_path / 'settings.yaml'
    cfg.write_text(f"paths:\n  data_dir: {tmp_path / 'data'}\n  outputs_dir: {tmp_path / 'out'}\n", encoding='utf-8')
    app = create_app(str(cfg))
    batch = 'scoped-interrupted'
    payload = {'dataset': DATASET, 'symbols': ['000001', '000002', '000003', '000004'], **RANGE,
               'provider': 'tushare', 'download_pdf': True}

    with TestClient(app):
        app.state.job_db.execute('INSERT INTO system_job(job_id,job_type,status,created_at,payload_json) VALUES(?,?,?,?,?)',
                                 [batch, 'stock_scoped_collection', 'running', '2026-05-15', json.dumps(payload)])
        service = app.state.specialized_incremental
        items = service.exact_scope(**payload)['items']
        for i, state in enumerate(['success', 'empty', 'running']):
            attempt = service._start(batch, DATASET, items[i])
            if state != 'running':
                # Simulate the power loss after durable per-stock commit, before the job-item callback.
                service._finish(attempt, state, int(state == 'success'))
        interrupted_attempt = attempt

    new = create_app(str(cfg))
    calls = []
    def collect(symbol, start, end, provider, download_pdf):
        calls.append((symbol, start, end, provider, download_pdf))
        return 1, {'status': 'success'}
    new.state.specialized_incremental._announcement_result = collect
    prefix = '/api/v1/collection/specialized'
    with TestClient(new) as client:
        status = client.get(f'{prefix}/resume/{batch}').json()['data']
        assert status['status'] == 'interrupted' and status['can_resume']
        assert status['completed_count'] == 2
        assert status['unattempted_symbols'] == ['000004'] and status['incomplete_symbols'] == ['000003']
        response = client.post(f'{prefix}/resume/{batch}')
        assert response.status_code == 202, response.text
        child = response.json()['data']['job']['job_id']
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = client.get('/api/v1/jobs/' + child).json()['data']
            if job['terminal']:
                break
            time.sleep(.02)
        assert job['status'] == 'success', job
        assert calls == [(symbol, '20260101', '20260331', 'tushare', True) for symbol in ['000003', '000004']]
        assert not client.get(f'{prefix}/resume/{batch}').json()['data']['can_resume']
        assert client.post(f'{prefix}/resume/{batch}').status_code == 409
        assert client.post(f'{prefix}/retry/{interrupted_attempt}').status_code == 409
        history = client.get(f'{prefix}/history', params={'status': 'interrupted'}).json()['data']
        assert history['items'][0]['retryable'] is False


def test_same_scoped_job_reattaches_but_another_pdf_policy_conflicts(tmp_path, monkeypatch):
    monkeypatch.delenv('TRADE_VIEW_API_KEY', raising=False)
    cfg = tmp_path / 'settings.yaml'
    cfg.write_text(f"paths:\n  data_dir: {tmp_path / 'data'}\n  outputs_dir: {tmp_path / 'out'}\n", encoding='utf-8')
    app = create_app(str(cfg))
    entered, released = threading.Event(), threading.Event()
    calls = []
    def collect(symbol, start, end, provider, download_pdf):
        calls.append(symbol)
        entered.set()
        assert released.wait(5)
        return 1, {'status': 'success'}
    app.state.specialized_incremental._announcement_result = collect
    endpoint = '/api/v1/collection/specialized/scoped'
    payload = {'dataset': DATASET, 'symbols': ['000002', '000001'], **RANGE,
               'provider': 'cninfo', 'download_pdf': False}
    with TestClient(app) as client:
        try:
            one = client.post(endpoint, json=payload)
            assert one.status_code == 202, one.text
            assert entered.wait(3)
            again = client.post(endpoint, json={**payload, 'symbols': ['000001.SZ', '000002', '000002']})
            assert again.status_code == 202
            assert again.json()['data']['job']['job_id'] == one.json()['data']['job']['job_id']
            assert client.post(endpoint, json={**payload, 'download_pdf': True}).status_code == 409
        finally:
            released.set()
        app.state.job_manager.q.join()
        assert calls == ['000001', '000002']
