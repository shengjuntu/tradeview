from pathlib import Path
import json

import pandas as pd
import pytest

from trade_view.collection.specialized import SpecializedIncremental
from trade_view.fundamentals.services import FundamentalsEngine
from trade_view.company_graph.services import CompanyGraphEngine
from trade_view.knowledge.services import KnowledgeEngine
from trade_view.fundamentals.storage import normalize_financial_df


class FinancialFixture:
    def __init__(self, rows=None, failure=None):
        self.rows = rows if rows is not None else pd.DataFrame()
        self.failure = failure
        self.calls = []

    def fetch_income(self, symbol, start_date=None, end_date=None):
        self.calls.append((symbol, start_date, end_date))
        if symbol == self.failure:
            raise RuntimeError('fixture upstream failed')
        return self.rows.copy()

    fetch_indicator = fetch_income
    fetch_dividend = fetch_income


@pytest.fixture
def engines(tmp_path):
    fin = FundamentalsEngine(tmp_path, adapter=FinancialFixture())
    graph = CompanyGraphEngine(tmp_path)
    knowledge = KnowledgeEngine(tmp_path)
    yield tmp_path, fin, graph, knowledge
    fin.repo.conn.close()
    graph.repo.conn.close()
    knowledge.repo.conn.close()


def wrapper(engines):
    root, fin, graph, knowledge = engines
    return SpecializedIncremental(root, fin, graph, knowledge)


def save_fin(fin, table, symbol, rows):
    fin.store.save_table(table, symbol, normalize_financial_df(pd.DataFrame(rows), symbol, table))


def test_plan_is_per_symbol_read_only_and_dates_not_completeness(engines):
    root, fin, _, _ = engines
    save_fin(fin, 'income', '000001', [{'ann_date': '20260120', 'end_date': '20251231', 'n_income': 1}])
    save_fin(fin, 'income', '000002', [{'ann_date': '20260520', 'end_date': '20260331', 'n_income': 2}])
    before = {p: p.read_bytes() for p in (root/'fundamentals/raw/income').glob('*.parquet')}
    plan = wrapper(engines).plan('fundamentals.income', ['000001', '000002'], '20260101', '20261110', 10)
    by_symbol = {item['symbol']: item for item in plan['items']}
    assert by_symbol['000001']['start_date'] == '20260110'
    assert by_symbol['000002']['start_date'] == '20260510'
    assert by_symbol['000002']['unknown_prefix']['end_date'] == '20260509'
    assert all(not item['observed']['coverage_complete'] for item in plan['items'])
    assert not (root/'runtime/specialized_incremental.sqlite').exists()
    assert not fin.adapter.calls
    assert all(p.read_bytes() == content for p, content in before.items())


def test_indicator_watermark_uses_report_period(engines):
    _, fin, _, _ = engines
    save_fin(fin, 'indicator', '000001', [{'ann_date': '20260420', 'end_date': '20251231', 'roe': 3}])
    plan = wrapper(engines).plan('fundamentals.indicator', ['000001'], '20250101', '20261110', 30)
    assert plan['date_basis'] == 'report_period'
    assert plan['items'][0]['observed']['max_date'] == '20251231'
    assert plan['items'][0]['start_date'] == '20251201'


def test_empty_response_preserves_file_not_manifest_row_success(engines):
    _, fin, _, _ = engines
    save_fin(fin, 'income', '000001', [{'ann_date': '20260120', 'end_date': '20251231', 'n_income': 1}])
    path = fin.store.symbol_path('income', '000001')
    before = path.read_bytes()
    service = wrapper(engines)
    plan = service.plan('fundamentals.income', ['000001'], '20260101', '20261110')
    result = service.sync(plan)
    assert result['status'] == 'partial'
    assert result['rows'] == 0 and result['items'][0]['status'] == 'empty'
    assert path.read_bytes() == before
    assert service.history()[0]['rows'] == 0
    assert service.history()[0]['status'] == 'empty'


def test_bounded_finance_sync_merges_reports_and_retains_original_backup(engines):
    root, fin, _, _ = engines
    save_fin(fin, 'income', '000001', [{'ann_date': '20260120', 'end_date': '20251231', 'n_income': 1}])
    path = fin.store.symbol_path('income', '000001')
    before = path.read_bytes()
    fin._adapter = FinancialFixture(pd.DataFrame([{'ann_date': '20260420', 'end_date': '20260331', 'n_income': 2}]))
    service = wrapper(engines)
    result = service.sync(service.plan('fundamentals.income', ['000001'], '20260101', '20261110'))
    assert result['status'] == 'success' and result['rows'] == 1
    assert len(fin.store.load_table('income', '000001')) == 2
    backup = root/'runtime/backups/fundamentals_before_v51/income/000001.parquet'
    assert backup.read_bytes() == before
    # Rerunning does not duplicate a business key or replace the original backup.
    result = service.sync(service.plan('fundamentals.income', ['000001'], '20260101', '20261110'))
    assert len(fin.store.load_table('income', '000001')) == 2
    assert backup.read_bytes() == before


def test_financial_revisions_keep_announcement_versions(engines):
    _, fin, _, _ = engines
    save_fin(fin, 'income', '000001', [{'ann_date': '20260120', 'end_date': '20251231', 'n_income': 1}])
    fin._adapter = FinancialFixture(pd.DataFrame([{'ann_date': '20260125', 'end_date': '20251231', 'n_income': 3}]))
    fin.sync_table('income', ['000001'], '20260101', '20261110')
    frame = fin.store.load_table('income', '000001')
    assert len(frame) == 2 and set(frame['n_income']) == {1, 3}


def test_partial_failure_persists_individual_symbol_history(engines):
    _, fin, _, _ = engines
    fin._adapter = FinancialFixture(pd.DataFrame([{'ann_date': '20260125', 'end_date': '20251231', 'n_income': 3}]), failure='000002')
    service = wrapper(engines)
    result = service.sync(service.plan('fundamentals.income', ['000001', '000002'], '20260101', '20261110'))
    assert result['status'] == 'partial' and result['failed'] == 1
    history = {row['symbol']: row for row in service.history()}
    assert history['000001']['status'] == 'success'
    assert history['000002']['status'] == 'failed'
    assert 'upstream failed' in history['000002']['error']
    again = service.plan('fundamentals.income', ['000002'], '20260101', '20261110')
    assert again['items'][0]['reason'] == 'retry_failed_scope_with_overlap'


def test_historical_scope_before_observed_max_not_falsely_skipped(engines):
    _, fin, _, _ = engines
    save_fin(fin, 'income', '000001', [{'ann_date': '20261020', 'end_date': '20260930', 'n_income': 1}])
    plan = wrapper(engines).plan('fundamentals.income', ['000001'], '20260101', '20260301')
    assert plan['items'][0]['start_date'] == '20260101'
    assert plan['items'][0]['reason'] == 'historical_scope_unverified_refetch_requested_range'


def test_snapshot_relationships_cannot_claim_historical_incremental(engines):
    service = wrapper(engines)
    with pytest.raises(ValueError, match='snapshot'):
        service.plan('company_graph.themes', ['000001'], '20260101', '20261110')
    with pytest.raises(ValueError, match='normalizer'):
        service.plan('knowledge.research_report', ['000001'], '20260101', '20261110')


def test_announcement_swallowed_upstream_failure_is_visible(engines):
    _, _, graph, _ = engines
    class Failing:
        def fetch_announcements(self, **kwargs):
            raise RuntimeError('cninfo fixture failed')
    graph._cninfo_adapter = Failing()
    service = wrapper(engines)
    result = service.sync(service.plan('company_graph.announcements', ['000001'], '20260101', '20261110'))
    assert result['status'] == 'failed'
    assert result['items'][0]['status'] == 'failed'
    assert service.history()[0]['status'] == 'failed'


def test_announcement_index_refresh_preserves_pdf_metadata(engines):
    root, _, graph, _ = engines
    class Announcements:
        def fetch_announcements(self, **kwargs):
            return pd.DataFrame([dict(symbol='000001', ann_date='20260125', title='公告', url='https://example.test/file.pdf', source_type='cninfo')])
    graph._cninfo_adapter = Announcements()
    frame = graph.sync_announcements(['000001'], '20260101', '20261110')
    doc_id = frame.iloc[0]['doc_id']
    pdf = root/'company_graph/docs/cninfo/000001'/f'{doc_id}.pdf'
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b'%PDF-fixture-existing')
    frame['pdf_path'] = str(pdf)
    frame['pdf_status'] = 'downloaded'
    frame['pdf_size'] = pdf.stat().st_size
    graph.repo.upsert_doc_manifests(frame)
    result = graph.sync_announcements(['000001'], '20260101', '20261110', download_pdf=False)
    assert result.iloc[0]['pdf_path'] == str(pdf)
    assert result.iloc[0]['pdf_status'] == 'downloaded'
    assert pdf.read_bytes() == b'%PDF-fixture-existing'
    pdf.unlink()
    result = graph.sync_announcements(['000001'], '20260101', '20261110', download_pdf=False)
    assert result.iloc[0]['pdf_status'] == 'missing_file'


def test_recreated_wrapper_exposes_orphan_attempt_as_interrupted(engines):
    service = wrapper(engines)
    plan = service.plan('fundamentals.income', ['000001'], '20260101', '20261110')
    attempt = service._start('orphan-run', plan['dataset'], plan['items'][0])
    assert service.history()[0]['status'] == 'running'
    reopened = wrapper(engines)
    row = reopened.history()[0]
    assert row['attempt_id'] == attempt and row['status'] == 'interrupted'
    assert row['original_status'] == 'running'


def test_local_filter_endpoint_limit_is_explicit_in_plan(engines):
    plan = wrapper(engines).plan('fundamentals.dividend', ['000001.SZ'], '20260101', '20261110')
    assert plan['symbols'] == ['000001']
    assert any('locally' in warning for warning in plan['warnings'])


def test_successful_empty_probe_advances_requested_checkpoint_not_observed_data(engines):
    _, fin, _, _ = engines
    save_fin(fin, 'income', '000001', [{'ann_date': '20260120', 'end_date': '20251231', 'n_income': 1}])
    service = wrapper(engines)
    first = service.sync(service.plan('fundamentals.income', ['000001'], '20260101', '20261110', 30))
    assert first['items'][0]['status'] == 'empty'
    next_plan = service.plan('fundamentals.income', ['000001'], '20260101', '20261111', 30)
    item = next_plan['items'][0]
    assert item['start_date'] == '20261011'
    assert item['observed']['max_date'] == '20260120'
    assert item['checkpoint']['end_date'] == '20261110'
    assert item['checkpoint']['status'] == 'empty'
    assert not item['observed']['coverage_complete']


def test_corrupt_existing_file_is_blocked_and_failure_is_durable(engines):
    root, fin, _, _ = engines
    path = fin.store.symbol_path('income', '000001')
    path.write_bytes(b'corrupt-before-incremental')
    service = wrapper(engines)
    plan = service.plan('fundamentals.income', ['000001'], '20260101', '20261110')
    assert plan['items'][0]['status'] == 'blocked'
    result = service.sync(plan)
    assert result['status'] == 'failed'
    assert service.history()[0]['status'] == 'failed'
    assert path.read_bytes() == b'corrupt-before-incremental'


def test_history_pagination_filters_and_checkpoint_not_limited_by_visible_page(engines):
    _, fin, _, _ = engines
    save_fin(fin, 'income', '000001', [{'ann_date': '20260120', 'end_date': '20251231', 'n_income': 1}])
    service = wrapper(engines)
    rows = [['old-checkpoint', 'run-old', 'fundamentals.income', '000001', '20260101', '20261110',
             'announcement_date', 'empty', 0, '2025-01-01T00:00:00+00:00', '2026-11-10T00:00:00+00:00', None, '{}']]
    rows += [[f'newer-{i}', 'run-new', 'fundamentals.income', '000002', '20260101', '20261110',
              'announcement_date', 'failed' if i % 2 else 'success', i, '2026-11-10T01:00:00+00:00',
              '2026-11-10T01:00:00+00:00', 'fixture failure' if i % 2 else None, '{}'] for i in range(1001)]
    with service._db() as conn:
        conn.executemany('INSERT INTO specialized_attempt VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
    first = service.history_page(limit=100, offset=0, dataset='fundamentals.income', status='failed')
    second = service.history_page(limit=100, offset=100, dataset='fundamentals.income', status='failed')
    assert first['total'] == second['total'] == 500
    assert not ({r['attempt_id'] for r in first['items']} & {r['attempt_id'] for r in second['items']})
    all_ids = set()
    for offset in range(0, 500, 100):
        page = service.history_page(100, offset, 'fundamentals.income', 'failed')
        all_ids.update(row['attempt_id'] for row in page['items'])
    assert len(all_ids) == 500
    assert service.history_page(10, 0, status='empty')['total'] == 1
    assert service.status()['total_attempts'] == 1002
    assert len(service.history(1000)) == 1000
    plan = service.plan('fundamentals.income', ['000001'], '20260101', '20261111', 30)
    assert plan['items'][0]['checkpoint']['end_date'] == '20261110'
    assert plan['items'][0]['start_date'] == '20261011'


def test_interrupted_history_filter_includes_orphan_running_attempt(engines):
    service = wrapper(engines)
    plan = service.plan('fundamentals.income', ['000001'], '20260101', '20261110')
    service._start('orphan-run', plan['dataset'], plan['items'][0])
    reopened = wrapper(engines)
    page = reopened.history_page(status='interrupted')
    assert page['total'] == 1 and page['items'][0]['original_status'] == 'running'
    assert reopened.history_page(status='running')['total'] == 0
