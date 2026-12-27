from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from trade_view.shortline.limit_up.db import LimitUpRepository
from trade_view.shortline.limit_up.services import LimitUpEngine
from trade_view.fundamentals.db import FundamentalsRepository


def fact(date='2026-01-05', symbol='000001', **extra):
    return {'trade_date': date, 'symbol': symbol, 'name': symbol, **extra}


@pytest.fixture
def repo(tmp_path):
    item = LimitUpRepository(tmp_path / 'limit.duckdb')
    yield item
    item.conn.close()


def test_empty_scope_never_clears_history(repo):
    repo.insert_aligned('fact_limit_event_daily', pd.DataFrame([fact()]))
    repo.replace_trade_dates('fact_limit_event_daily', pd.DataFrame(), [])
    repo.replace_trade_dates('fact_limit_event_daily', pd.DataFrame(), scope_pairs=[])
    assert len(repo.query_df('SELECT * FROM fact_limit_event_daily')) == 1


def test_scoped_rebuild_only_changes_observed_symbol_date(repo):
    repo.insert_aligned('fact_limit_event_daily', pd.DataFrame([fact(), fact(symbol='000002'), fact('2026-01-06')]))
    repo.replace_trade_dates('fact_limit_event_daily', pd.DataFrame(), scope_pairs=[('2026-01-05', '000001')])
    rows = repo.query_df('SELECT trade_date, symbol FROM fact_limit_event_daily ORDER BY trade_date,symbol')
    assert list(rows['symbol']) == ['000002', '000001']


def test_failed_replacement_rolls_back_delete(repo):
    repo.insert_aligned('fact_limit_event_daily', pd.DataFrame([fact(board_count=1)]))
    with pytest.raises(duckdb.Error):
        repo.replace_trade_dates('fact_limit_event_daily', pd.DataFrame([fact(board_count='bad integer')]), ['2026-01-05'])
    assert repo.query_df('SELECT board_count FROM fact_limit_event_daily').iloc[0, 0] == 1


def test_parallel_registered_inserts_are_isolated(repo):
    def write(n):
        repo.upsert_research_pool(pd.DataFrame([{'symbol': str(n).zfill(6), 'name': f'company{n}'}]))
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(30)))
    assert len(repo.query_df('SELECT * FROM shortline_research_pool')) == 30


def test_repositories_share_same_path_operation_lock(tmp_path):
    a = LimitUpRepository(tmp_path/'test.duckdb')
    b = LimitUpRepository(tmp_path/'test.duckdb')
    try:
        assert a._operation_lock is b._operation_lock
    finally:
        a.conn.close(); b.conn.close()


def test_fundamentals_snapshot_upsert_keeps_history(tmp_path):
    r = FundamentalsRepository(tmp_path/'funda.duckdb')
    try:
        r.replace_symbols('fundamental_snapshot', pd.DataFrame([fact('2026-01-05', revenue=1)]).drop(columns='name'), ['000001'])
        r.replace_symbols('fundamental_snapshot', pd.DataFrame([fact('2026-01-06', revenue=2)]).drop(columns='name'), ['000001'])
        assert len(r.query_df('SELECT * FROM fundamental_snapshot')) == 2
        with pytest.raises(duckdb.Error):
            r.replace_symbols('fundamental_snapshot', pd.DataFrame([fact('2026-01-06', revenue='bad')]).drop(columns='name'), ['000001'])
        assert r.query_df("SELECT revenue FROM fundamental_snapshot WHERE trade_date='2026-01-06'").iloc[0,0] == 2
    finally:
        r.conn.close()


class FakeBars:
    def __init__(self, bars): self.bars = bars
    def list_symbols(self): return list(self.bars)
    def load_bars(self, symbol):
        if symbol not in self.bars: raise FileNotFoundError(symbol)
        return self.bars[symbol].copy()


def test_non_limit_day_rebuild_clears_only_that_stock(tmp_path):
    engine = LimitUpEngine(tmp_path)
    try:
        engine.repo.insert_aligned('fact_limit_event_daily', pd.DataFrame([fact(),fact(symbol='000002'),fact('2026-01-06')]))
        engine.store = FakeBars({'000001':pd.DataFrame([{'trade_date':'2026-01-05','symbol':'000001','name':'ordinary','pre_close':10,'open':10,'high':10.2,'low':9.9,'close':10}])})
        result = engine.build_limit_pool(symbols=['000001'],start_date='20260105',end_date='20260105')
        assert result.empty
        rows = engine.repo.query_df('SELECT * FROM fact_limit_event_daily ORDER BY trade_date, symbol')
        assert list(rows['symbol']) == ['000002','000001']
        engine.build_limit_pool(symbols=['missing'],start_date='20260105',end_date='20260105')
        assert len(engine.repo.query_df('SELECT * FROM fact_limit_event_daily')) == 2
    finally:
        engine.repo.conn.close()


def test_replacement_cannot_insert_outside_requested_scope(repo):
    repo.insert_aligned('fact_limit_event_daily', pd.DataFrame([fact()]))
    with pytest.raises(ValueError, match='outside'):
        repo.replace_trade_dates('fact_limit_event_daily', pd.DataFrame([fact(symbol='000002')]), scope_pairs=[('2026-01-05','000001')])
    assert list(repo.query_df('SELECT symbol FROM fact_limit_event_daily')['symbol']) == ['000001']


def test_company_graph_edge_replace_is_atomic(tmp_path):
    from trade_view.company_graph.db import CompanyGraphRepository
    r=CompanyGraphRepository(tmp_path/'graph.duckdb')
    try:
        r.replace_company_product_edges('000001',pd.DataFrame([{'edge_id':'edge1','symbol':'000001','product_key':'p1','bz_sales':12.0}]))
        with pytest.raises(duckdb.Error):
            r.replace_company_product_edges('000001',pd.DataFrame([{'edge_id':'edge2','symbol':'000001','product_key':'p2','bz_sales':'invalid'}]))
        assert r.conn.execute('SELECT edge_id,bz_sales FROM company_product_edge').fetchall() == [('edge1',12.0)]
    finally:
        r.conn.close()


def test_stocklang_symbol_replace_rolls_back_all_nested_writes(tmp_path):
    from trade_view.stocklang.db import DuckDBRepository
    r=DuckDBRepository(tmp_path/'stocklang.duckdb')
    try:
        empty=r.query_df('SELECT * FROM language_profile_history')
        row={col:None for col in empty.columns}
        row.update(symbol='000001',trade_date='2026-01-05',profile_version='v1',summary_text='old')
        r.replace_symbols('language_profile_history',pd.DataFrame([row]),['000001'])
        bad={**row,'summary_text':'new','trade_date':'invalid date'}
        with pytest.raises(duckdb.Error):
            r.replace_symbols('language_profile_history',pd.DataFrame([bad]),['000001'])
        assert r.query_df('SELECT summary_text FROM language_profile_history').iloc[0,0] == 'old'
    finally:
        r.conn.close()


def test_knowledge_document_upsert_rolls_back_delete(tmp_path):
    from trade_view.knowledge.db import KnowledgeRepository
    r=KnowledgeRepository(path=tmp_path/'knowledge.duckdb')
    try:
        columns=[row[0] for row in r.conn.execute('DESCRIBE knowledge_document').fetchall()]
        row={column:None for column in columns}
        row.update(doc_id='doc1',symbol='000001',title='old',pub_time='2026-01-05')
        r.upsert_documents(pd.DataFrame([row]))
        with pytest.raises(duckdb.Error):
            r.upsert_documents(pd.DataFrame([{**row,'pub_time':'bad timestamp','title':'new'}]))
        assert r.search().iloc[0]['title'] == 'old'
    finally:
        r.conn.close()


def test_observe_executemany_is_atomic_and_path_locked(tmp_path):
    from trade_view.observe.db import ObserveDatabase
    a=ObserveDatabase(tmp_path/'observe.duckdb'); b=ObserveDatabase(tmp_path/'observe.duckdb')
    a.initialize()
    assert a._operation_lock is b._operation_lock
    with pytest.raises(duckdb.Error):
        a.execute_many('INSERT INTO stock_master(symbol) VALUES (?)',[['000001'],['000001']])
    assert a.fetch_df('SELECT * FROM stock_master').empty
    with pytest.raises(ValueError):
        with a.connect() as conn:
            conn.execute("INSERT INTO stock_master(symbol) VALUES ('000002')")
            raise ValueError('injected failure')
    assert a.fetch_df('SELECT * FROM stock_master').empty


def test_multibagger_replace_rolls_back_delete(tmp_path):
    from trade_view.research.multibagger.db import MultibaggerRepository
    r=MultibaggerRepository(tmp_path/'multi.duckdb')
    try:
        columns=list(r.query_df('SELECT * FROM scan_result').columns)
        row={column:None for column in columns}; row.update(run_id='run1',code='000001',bars=2,gain=1.1)
        r.replace_scan_result('run1',pd.DataFrame([row]))
        with pytest.raises(duckdb.Error):
            r.replace_scan_result('run1',pd.DataFrame([{**row,'bars':'bad integer'}]))
        assert r.get_results('run1').iloc[0]['bars'] == 2
    finally:
        r.conn.close()


def test_company_graph_empty_upstream_results_preserve_previous_relations(tmp_path):
    from trade_view.company_graph.db import CompanyGraphRepository
    r=CompanyGraphRepository(tmp_path/'graph.duckdb')
    try:
        r.replace_company_industry_edges(['000001'],pd.DataFrame([{'edge_id':'industry1','symbol':'000001','industry_code':'i1'}]))
        r.replace_company_theme_edges(['000001'],'ths',pd.DataFrame([{'edge_id':'theme1','symbol':'000001','theme_code':'t1','src':'ths'}]))
        r.replace_company_industry_edges(None,pd.DataFrame())
        r.replace_company_theme_edges(None,'ths',pd.DataFrame())
        assert r.conn.execute('SELECT count(*) FROM company_industry_edge').fetchone()[0] == 1
        assert r.conn.execute('SELECT count(*) FROM company_theme_edge').fetchone()[0] == 1
    finally:
        r.conn.close()
