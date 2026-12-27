import pandas as pd
import pytest

from trade_view.company_graph.services import CompanyGraphEngine


class IndustryAdapter:
    def __init__(self, fail): self.fail=fail
    def fetch_index_classify(self, src):
        return pd.DataFrame([
            {'index_code':'GOOD.SI','industry_name':'good','level':'L3','parent_code':None},
            {'index_code':'FAIL.SI','industry_name':'failure partition','level':'L3','parent_code':None},
        ])
    def fetch_index_member_all(self, ts_code=None,index_code=None,is_new=None):
        if index_code == 'FAIL.SI':
            if self.fail: raise RuntimeError('injected member failure')
            return pd.DataFrame()
        return pd.DataFrame([{'con_code':'000001.SZ','index_code':'GOOD.SI','in_date':'2020-01-01','out_date':None,'is_new':'Y'}])


class ThemeAdapter:
    def __init__(self, fail): self.fail=fail
    def fetch_ths_index(self):
        return pd.DataFrame([{'ts_code':'GOOD.TI','name':'good theme'},{'ts_code':'FAIL.TI','name':'failure theme'}])
    def fetch_ths_member(self,ts_code=None,con_code=None):
        if ts_code == 'FAIL.TI':
            if self.fail: raise RuntimeError('injected theme failure')
            return pd.DataFrame()
        return pd.DataFrame([{'ts_code':'GOOD.TI','code':'000001','in_date':'2020-01-01','out_date':None,'is_new':'Y'}])


@pytest.mark.parametrize('failed',[True,False])
def test_industry_partial_partition_never_deletes_failed_relations(tmp_path,failed):
    engine=CompanyGraphEngine(tmp_path,adapter=IndustryAdapter(failed))
    try:
        engine.repo.replace_company_industry_edges(None,pd.DataFrame([{'edge_id':'old-failed-relation','symbol':'000001','industry_code':'FAIL.SI','industry_name':'old'}]))
        result=engine.sync_industries()
        rows=engine.repo.conn.execute('SELECT industry_code FROM company_industry_edge').fetchall()
        assert ('GOOD.SI',) in rows
        assert (('FAIL.SI',) in rows) is failed
        assert result['status'] == ('partial' if failed else 'success')
        assert result['write_mode'] == ('merge' if failed else 'replace')
        manifest=engine.repo.conn.execute("SELECT status FROM sync_manifest WHERE source_type='industries' ORDER BY synced_at DESC LIMIT 1").fetchone()
        assert manifest[0] == ('partial' if failed else 'ok')
    finally:
        engine.repo.conn.close()


@pytest.mark.parametrize('failed',[True,False])
def test_theme_partial_partition_never_deletes_failed_relations(tmp_path,failed):
    engine=CompanyGraphEngine(tmp_path,adapter=ThemeAdapter(failed))
    try:
        engine.repo.replace_company_theme_edges(None,'ths',pd.DataFrame([{'edge_id':'old-failed-theme','symbol':'000001','theme_code':'FAIL.TI','theme_name':'old','src':'ths'}]))
        result=engine.sync_themes()
        rows=engine.repo.conn.execute('SELECT theme_code FROM company_theme_edge').fetchall()
        assert ('GOOD.TI',) in rows
        assert (('FAIL.TI',) in rows) is failed
        assert result['status'] == ('partial' if failed else 'success')
        assert result['write_mode'] == ('merge' if failed else 'replace')
    finally:
        engine.repo.conn.close()


def test_doc_manifest_refresh_and_insert_are_atomic(tmp_path):
    from trade_view.company_graph.db import CompanyGraphRepository

    repo = CompanyGraphRepository(tmp_path / 'graph.duckdb')
    try:
        repo.upsert_doc_manifests(pd.DataFrame([
            {'doc_id': 'existing', 'title': 'old', 'pdf_status': 'not_requested'},
            {'doc_id': 'untouched', 'title': 'other', 'pdf_status': 'missing_file'},
        ]))
        refresh = pd.DataFrame([
            {'doc_id': 'existing', 'title': 'updated', 'pdf_status': 'downloaded', 'pdf_path': 'old.pdf'},
            {'doc_id': 'new', 'title': 'new title', 'pdf_status': 'not_requested'},
        ])
        repo.upsert_doc_manifests(refresh)
        repo.upsert_doc_manifests(refresh)
        conflicting = refresh.copy()
        conflicting.loc[0, 'title'] = 'uncommitted'
        conflicting.loc[1, 'doc_id'] = 'existing'
        with pytest.raises(ValueError, match='doc_id'):
            repo.upsert_doc_manifests(conflicting)
        assert repo.conn.execute(
            'SELECT doc_id, title, pdf_status, pdf_path FROM company_doc_manifest ORDER BY doc_id'
        ).fetchall() == [
            ('existing', 'updated', 'downloaded', 'old.pdf'),
            ('new', 'new title', 'not_requested', None),
            ('untouched', 'other', 'missing_file', None),
        ]
    finally:
        repo.conn.close()
