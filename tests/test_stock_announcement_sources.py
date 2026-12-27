from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

from trade_view.company_graph.adapters import CninfoAnnouncementAdapter, TushareCompanyGraphAdapter
from trade_view.company_graph.services import CompanyGraphEngine
from trade_view.company_graph.storage import CompanyGraphPaths, download_announcement_pdf
from trade_view.server.routes.company_graph import _runner_anns


DAY = '20261127'


def cn_row(code='000001', title='示例公告'):
    return {'secCode': code, 'announcementTitle': title, 'annDate': DAY, 'adjunctUrl': 'test/example.pdf'}


def cn_pages(*pages, max_pages=3):
    calls = []
    results = iter(pages)
    adapter = CninfoAnnouncementAdapter(max_pages=max_pages, request_interval=0)
    adapter._stock_meta = {}

    def post(url, data, timeout):
        calls.append(dict(data))
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: result)

    adapter.session.post = post
    return adapter, calls


def test_cninfo_fallback_keeps_only_verified_stock_within_scope():
    adapter, calls = cn_pages(
        {'announcements': [], 'hasMore': False},
        {'announcements': [cn_row('000002', '无关公司'), cn_row(None, '无代码结果'), cn_row()], 'hasMore': True},
        {'announcements': [cn_row(), cn_row(title='第二则公告')], 'hasMore': False},
    )
    frame = adapter.fetch_announcements(symbols=['000001.SZ'], ann_date=DAY)
    assert [(c['stock'], c['searchkey'], c['pageNum']) for c in calls] == [
        ('000001', '', '1'), ('', '000001', '1'), ('', '000001', '2')]
    assert all(c['seDate'] == '2026-11-27~2026-11-27' for c in calls)
    assert list(frame.title) == ['示例公告', '第二则公告']
    assert set(frame.ts_code) == {'000001.SZ'}
    assert set(pd.to_datetime(frame.ann_date).dt.strftime('%Y%m%d')) == {DAY}


@pytest.mark.parametrize('pages,reason', [
    ([{'announcements': [cn_row()], 'hasMore': True}], '后续'),
    ([{'announcements': [], 'hasMore': True}], '后续'),
    ([{'error': 'service unavailable'}], '公告页'),
    ([{'announcements': 'bad payload', 'hasMore': False}], '格式'),
    ([requests.HTTPError('503 transport failure')], '503'),
])
def test_cninfo_incomplete_or_invalid_pages_raise(pages, reason):
    adapter, _ = cn_pages(*pages, max_pages=1)
    with pytest.raises((ValueError, requests.HTTPError), match=reason):
        adapter.fetch_announcements(ann_date=DAY)


def test_cninfo_second_page_network_failure_never_returns_first_page_as_complete():
    adapter, calls = cn_pages({'announcements': [cn_row()], 'hasMore': True},
                              requests.Timeout('page two timed out'))
    with pytest.raises(requests.Timeout):
        adapter.fetch_announcements(ann_date=DAY)
    assert [call['pageNum'] for call in calls] == ['1', '2']


def ts_adapter(fetch):
    adapter = TushareCompanyGraphAdapter.__new__(TushareCompanyGraphAdapter)
    adapter.pro = SimpleNamespace(anns_d=fetch)
    return adapter


def test_tushare_requests_each_stock_within_requested_range():
    calls = []

    def fetch(**params):
        calls.append(params)
        return pd.DataFrame([{**params, 'ann_date': DAY, 'title': '公告'}])

    result = ts_adapter(fetch).fetch_anns_d(['000001', '600000'], start_date='20261126', end_date=DAY)
    assert list(result.ts_code) == ['000001.SZ', '600000.SH']
    assert calls == [{'ts_code': code, 'start_date': '20261126', 'end_date': DAY} for code in result.ts_code]
    calls.clear()
    empty = ts_adapter(lambda **p: calls.append(p) or pd.DataFrame())
    assert empty.fetch_anns_d(start_date='20261126', end_date=DAY).empty
    assert calls == [{'ann_date': '20261126'}, {'ann_date': DAY}]


@pytest.mark.parametrize('frame, reason', [
    (pd.DataFrame([{'ts_code': '000001.SZ', 'ann_date': DAY}] * 2000), '2000'),
    (pd.DataFrame([{'ts_code': '600000.SH', 'ann_date': DAY}]), '股票'),
    (pd.DataFrame([{'ts_code': '000001.SZ', 'ann_date': '20261126'}]), '日期'),
    (pd.DataFrame([{'ts_code': '000001.SZ'}]), '日期'),
    (None, '响应'),
])
def test_tushare_cap_malformed_and_scope_mismatch_fail(frame, reason):
    with pytest.raises(ValueError, match=reason):
        ts_adapter(lambda **_: frame).fetch_anns_d(['000001.SZ'], ann_date=DAY)


@pytest.fixture
def engine(tmp_path):
    graph = CompanyGraphEngine(tmp_path)
    try:
        yield graph
    finally:
        graph.repo.conn.close()


def test_failed_source_never_returns_success_in_graph_or_job(engine):
    failure = requests.HTTPError('503 unavailable')
    adapter, _ = cn_pages(failure, failure)
    engine._cninfo_adapter = adapter
    observed = engine.sync_announcements(ann_date=DAY)
    assert observed.empty and observed.attrs['collection_outcome']['status'] == 'failed'
    assert '503' in observed.attrs['collection_outcome']['message']
    statuses = []
    manager = SimpleNamespace(set_progress=lambda *a, **kw: None,
                              record_item=lambda job, idx, name, status, **kwargs: statuses.append(status))
    result = _runner_anns(engine)(manager, 'job', {'ann_date': DAY, 'provider': 'cninfo'})
    assert result['status'] == 'failed' and result['rows'] == 0 and statuses == ['failed']
    assert engine.repo.conn.execute('SELECT count(*) FROM company_doc_manifest').fetchone()[0] == 0


def test_recheck_failure_leaves_existing_announcement_snapshot(engine):
    adapter, _ = cn_pages({'announcements': [cn_row()], 'hasMore': False}, requests.Timeout('offline'))
    engine._cninfo_adapter = adapter
    ok = engine.sync_announcements(ann_date=DAY)
    assert ok.attrs['collection_outcome']['status'] == 'success'
    raw = next(engine.paths.raw_dir.rglob('*.parquet'))
    before = raw.read_bytes()
    failed = engine.sync_announcements(ann_date=DAY)
    assert failed.attrs['collection_outcome']['status'] == 'failed'
    assert raw.read_bytes() == before
    assert engine.repo.conn.execute('SELECT count(*) FROM company_doc_manifest').fetchone()[0] == 1


def test_genuine_empty_announcement_response_distinguished_from_failure(engine):
    engine._cninfo_adapter = cn_pages({'announcements': [], 'hasMore': False})[0]
    result = engine.sync_announcements(ann_date=DAY)
    assert result.empty and result.attrs['collection_outcome']['status'] == 'empty'


def sample_pdf():
    """Generate a minimal one-page PDF with valid cross-reference offsets."""
    body = bytearray(b'%PDF-1.4\n')
    offsets = []
    for n, obj in enumerate([
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 10 10] >>',
    ], 1):
        offsets.append(len(body))
        body.extend(f'{n} 0 obj\n'.encode() + obj + b'\nendobj\n')
    xref = len(body)
    body.extend(b'xref\n0 4\n0000000000 65535 f \n')
    for pos in offsets:
        body.extend(f'{pos:010} 00000 n \n'.encode())
    body.extend(f'trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(body)


@pytest.fixture
def pdf_http(monkeypatch):
    # Exercise requests' real HTTP/stream behavior, including a broken Content-Length.
    monkeypatch.setenv('NO_PROXY', '127.0.0.1')
    monkeypatch.setenv('no_proxy', '127.0.0.1')
    pdf = sample_pdf()
    counts = {}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            counts[self.path] = counts.get(self.path, 0) + 1
            status, contents = {
                '/ok': (200, pdf), '/forbidden': (403, b'permission denied'),
                '/html': (200, b'<html>login</html>'), '/short': (200, pdf[:-15]),
                '/broken': (200, pdf[:80]),
            }[self.path]
            self.send_response(status)
            self.send_header('Content-Type', 'application/pdf')
            self.send_header('Content-Length', str(len(contents) + (1000 if self.path == '/broken' else 0)))
            self.end_headers()
            self.wfile.write(contents)
        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', pdf, counts
        finally:
            server.shutdown()
            worker.join()


def test_pdf_optional_download_reuses_only_valid_bytes_and_preserves_prior_copy(tmp_path, pdf_http):
    base, pdf, counts = pdf_http
    paths = CompanyGraphPaths(tmp_path)
    def fetch(endpoint, overwrite=False):
        data = {'url': base + endpoint, 'symbol': '000001', 'source_type': 'cninfo'}
        return download_announcement_pdf(paths, data, doc_id='doc', overwrite=overwrite, timeout=3)

    good = fetch('/ok')
    dest = Path(good['pdf_path'])
    assert good['pdf_status'] == 'downloaded' and dest.read_bytes() == pdf
    assert fetch('/ok')['pdf_status'] == 'exists' and counts['/ok'] == 1
    for url in ['/forbidden', '/html', '/short', '/broken']:
        failed = fetch(url, overwrite=True)
        assert failed['pdf_status'] == 'failed' and failed['pdf_error']
        assert Path(failed['pdf_path']).read_bytes() == pdf
        assert failed['pdf_size'] == len(pdf) and list(dest.parent.glob('*.tmp')) == []
    dest.write_bytes(b'<html>old invalid cached copy</html>')
    invalid = fetch('/html')
    assert invalid['pdf_status'] == 'failed' and not invalid['pdf_path']
    assert fetch('/ok')['pdf_status'] == 'downloaded' and dest.read_bytes() == pdf


def test_index_written_but_pdf_failure_is_partial_not_downloaded(engine, pdf_http):
    base, _, counts = pdf_http
    rows = [dict(symbol='000001', ann_date=DAY, title='标题', url=base + '/html', source_type='cninfo')]
    engine._cninfo_adapter = SimpleNamespace(fetch_announcements=lambda **_: pd.DataFrame(rows))
    first = engine.sync_announcements(ann_date=DAY)
    assert first.attrs['collection_outcome']['status'] == 'success' and counts == {}
    result = engine.sync_announcements(ann_date=DAY, download_pdf=True)
    assert result.attrs['collection_outcome']['status'] == 'partial'
    assert result.attrs['collection_outcome']['pdf_status_counts'] == {'failed': 1}
    assert result.iloc[0]['pdf_status'] == 'failed'
    assert engine.repo.conn.execute('SELECT count(*) FROM company_doc_manifest').fetchone()[0] == 1
    assert not list(engine.paths.docs_dir.rglob('*.pdf'))
