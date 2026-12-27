import pandas as pd

from trade_view.fundamentals.services import _available_financial_df, _latest_record
from trade_view.shortline.limit_up.services import LimitUpEngine


def test_report_period_never_substitutes_announcement_date():
    future = pd.DataFrame([{'end_date':'2025-12-31','ann_date':'2026-03-20','net_profit':100}])
    assert _latest_record(future, '2026-01-15') == {}
    assert _latest_record(future, '2026-03-20')['net_profit'] == 100


def test_revision_is_unavailable_before_its_announcement():
    rows = pd.DataFrame([
        {'end_date':'2025-09-30','ann_date':'2025-10-20','f_ann_date':'2025-10-20','profit':10},
        {'end_date':'2025-09-30','ann_date':'2025-10-20','f_ann_date':'2026-04-01','profit':99},
    ])
    assert _latest_record(rows, '2026-01-15')['profit'] == 10
    assert len(_available_financial_df(rows,'2026-01-15')) == 1


def test_unknown_publication_dates_excluded_from_history():
    assert _latest_record(pd.DataFrame([{'end_date':'2025-12-31','profit':1}]), '2026-01-15') == {}


def test_historical_pool_reconstruction_excludes_future_facts_and_marks(tmp_path):
    engine=LimitUpEngine(tmp_path)
    try:
        engine.repo.insert_aligned('fact_limit_stock_day',pd.DataFrame([
            {'trade_date':'2026-01-05','symbol':'000001','is_limit_up':True,'board_count':1,'reason':'past'},
            {'trade_date':'2026-02-05','symbol':'000001','is_limit_up':True,'board_count':5,'reason':'future'},
            {'trade_date':'2026-02-05','symbol':'000002','is_limit_up':True,'board_count':1,'reason':'future member'},
        ]))
        engine.repo.upsert_research_pool(pd.DataFrame([{'symbol':'000001','focus_level':'blocked','last_limit_date':'2026-02-05','latest_board_count':5,'updated_at':pd.Timestamp('2026-02-06')}]))
        pool=engine._research_pool_as_of('2026-01-06')
        assert list(pool['symbol']) == ['000001']
        assert pool.iloc[0]['latest_board_count'] == 1
        assert pool.iloc[0]['focus_level'] == 'normal'
        assert pool.iloc[0]['recent_limit_count_5d'] == 1
        detail=engine.get_research_stock('000001',as_of_date='2026-01-06')
        assert len(detail['facts']) == 1
        assert detail['pool']['latest_reason'] == 'past'
    finally:
        engine.repo.conn.close()


def test_incomplete_hold_horizon_is_not_shortened(tmp_path):
    engine=LimitUpEngine(tmp_path)
    try:
        engine._load_symbol_bars_for_strategy=lambda symbol: pd.DataFrame([
            {'trade_date':pd.Timestamp('2026-01-05'),'open':10,'high':10,'low':10,'close':10,'pre_close':10},
            {'trade_date':pd.Timestamp('2026-01-06'),'open':10,'high':11,'low':10,'close':11,'pre_close':10},
        ])
        assert engine._make_strategy_label_with_horizon('test','20260105','000001',hold_days=5) is None
        label=engine._make_strategy_label_with_horizon('test','20260105','000001',hold_days=1)
        assert label['exit_trade_date'] == pd.Timestamp('2026-01-06')
    finally:
        engine.repo.conn.close()


def test_sample_metrics_do_not_claim_impossible_portfolio_returns(tmp_path):
    engine=LimitUpEngine(tmp_path)
    try:
        engine.resolve_strategy_1to2_config=lambda **kw: {'thresholds':{'candidate':0},'execution':{}}
        engine.list_strategy_signals=lambda **kw: pd.DataFrame([
            {'strategy_name':'test','trade_date':pd.Timestamp('2026-01-05'),'symbol':symbol,'name':symbol,'score_total':80,'signal_level':'watch','reason':'fixture'}
            for symbol in ['000001','000002']
        ])
        engine._make_strategy_label_for_signal=lambda strategy,date,symbol: {
            'strategy_name':strategy,'trade_date':pd.Timestamp(date),'symbol':symbol,
            'next_trade_date':pd.Timestamp('2026-01-06'),'next_open':10,'next_high':11,'next_low':10,'next_close':11,'next_is_limit_up':True,
        }
        result=engine.backtest_strategy_1to2('20260105','20260105',rebuild_signals=False,strategy_name='test')
        assert result['total_trades'] == 2
        assert result['avg_return_pct'] == 10
        assert result['total_return_pct'] is None
        assert result['max_drawdown_pct'] is None
        assert result['metrics_kind'] == 'sample_statistics'
    finally:
        engine.repo.conn.close()


def test_full_financial_snapshot_preserves_cutoff_and_history(tmp_path):
    from trade_view.fundamentals.services import FundamentalsEngine
    class Store:
        def list_symbols(self): return ['000001']
        def load_table(self, table, symbol):
            fixtures={
                'income':[
                    {'end_date':'2025-09-30','ann_date':'2025-10-20','total_revenue':100,'n_income_attr_p':10},
                    {'end_date':'2025-12-31','ann_date':'2026-03-20','total_revenue':200,'n_income_attr_p':20},
                ],
                'fina_audit':[{'end_date':'2025-12-31','ann_date':'2026-03-25','audit_result':'nonstandard future'}],
                'forecast':[{'end_date':'2025-12-31','ann_date':'2026-02-01','net_profit_min':123}],
            }
            return pd.DataFrame(fixtures.get(table,[]))
    engine=FundamentalsEngine(tmp_path)
    engine.store=Store()
    try:
        jan=engine.build_snapshot(['000001'],'2026-01-15')
        assert len(jan) == 1
        assert jan.iloc[0]['revenue'] == 100
        assert jan.iloc[0]['audit_result'] is None
        assert pd.isna(jan.iloc[0]['forecast_netprofit_min'])
        assert str(jan.iloc[0]['trade_date']) == '2026-01-15'
        april=engine.build_snapshot(['000001'],'2026-04-01')
        assert april.iloc[0]['revenue'] == 200
        assert april.iloc[0]['audit_result'] == 'nonstandard future'
        stored=engine.repo.query_df('SELECT trade_date,revenue,audit_result FROM fundamental_snapshot ORDER BY trade_date')
        assert len(stored) == 2
        assert list(stored['revenue']) == [100,200]
        snapshot=engine.get_stock_snapshot('000001','2026-01-20')
        assert snapshot['revenue'] == 100
        assert pd.isna(snapshot['audit_result'])
    finally:
        engine.repo.conn.close()
