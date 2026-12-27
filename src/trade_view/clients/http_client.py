from __future__ import annotations
import json
from pathlib import Path
from typing import Any
import requests
import pandas as pd

class TradeViewHttpClient:
    def __init__(self, base_url: str = 'http://127.0.0.1:8718', timeout: int = 120):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout

    def _unwrap(self, data: Any):
        # The unified server contract is {'ok': true, 'data': ...}.  Keep a
        # compatibility fallback so older local routes still work during upgrades.
        if isinstance(data, dict) and 'ok' in data:
            if not data.get('ok', False):
                raise RuntimeError(data)
            return data.get('data')
        return data

    def _get(self, path: str, params: dict | None = None):
        r = requests.get(f'{self.base_url}{path}', params=params, timeout=self.timeout)
        r.raise_for_status()
        return self._unwrap(r.json())

    def _post(self, path: str, payload: dict | None = None):
        r = requests.post(f'{self.base_url}{path}', json=payload or {}, timeout=self.timeout)
        r.raise_for_status()
        return self._unwrap(r.json())

    def health(self): return self._get('/api/system/health')
    def config_summary(self): return self._get('/api/system/config-summary')

    def get_job(self, job_id): return self._get(f'/api/jobs/{job_id}')
    def list_jobs(self, **params): return self._get('/api/jobs/query', params)
    def get_job_items(self, job_id, limit=1000): return self._get(f'/api/jobs/{job_id}/items', {'limit': limit})
    def sync_list(self, **payload): return self._post('/api/market/sync-list', payload)
    def sync_daily(self, **payload): return self._post('/api/market/sync-daily', payload)
    def validate_daily(self): return self._get('/api/market/validate-daily')
    def market_profile(self, **payload): return self._post('/api/market/market-profile', payload)
    def observe_init(self, sync_stock_master=False): return self._post('/api/observe/init', {'sync_stock_master': sync_stock_master})
    def create_topic(self, name, description=None, status='active'): return self._post('/api/observe/topics', {'name': name, 'description': description, 'status': status})
    def list_topics(self): return self._get('/api/observe/topics')
    def import_batch(self, file, batch_name=None, topic_id=None): return self._post('/api/observe/import-batches', {'file': str(file), 'batch_name': batch_name, 'topic_id': topic_id})
    def list_import_batches(self): return self._get('/api/observe/import-batches')
    def list_batch_items(self, batch_id): return self._get(f'/api/observe/import-batches/{batch_id}/items')
    def get_batch_item_detail(self, batch_item_id): return self._get(f'/api/observe/batch-items/{batch_item_id}')
    def save_analysis_decision(self, **payload): return self._post('/api/observe/analysis-decisions', payload)
    def list_watch_items(self, include_archived=False, refresh_metrics=False): return self._get('/api/observe/watch-items', {'include_archived': include_archived, 'refresh_metrics': refresh_metrics})
    def get_watch_detail(self, watch_item_id): return self._get(f'/api/observe/watch-items/{watch_item_id}')
    def archive_watch_item(self, watch_item_id, archive_reason=None): return self._post(f'/api/observe/watch-items/{watch_item_id}/archive', {'archive_reason': archive_reason})
    def restore_watch_item(self, watch_item_id, reason=None): return self._post(f'/api/observe/watch-items/{watch_item_id}/restore', {'reason': reason})
    def delete_watch_item(self, watch_item_id, remove_files=True): return self._post(f'/api/observe/watch-items/{watch_item_id}/delete', {'remove_files': remove_files})
    def get_watch_pool_stats(self, include_archived=False, refresh_metrics=False): return self._get('/api/observe/watch-pool/stats', {'include_archived': include_archived, 'refresh_metrics': refresh_metrics})
    def build_watch_pool_report(self, include_archived=False, refresh_metrics=False): return self._get('/api/observe/watch-pool/report', {'include_archived': include_archived, 'refresh_metrics': refresh_metrics})
    def list_trades(self, watch_item_id): return self._get(f'/api/observe/watch-items/{watch_item_id}/trades')
    def record_trade(self, watch_item_id, **payload): return self._post(f'/api/observe/watch-items/{watch_item_id}/trades', payload)
    def list_notes(self, watch_item_id): return self._get(f'/api/observe/watch-items/{watch_item_id}/notes')
    def add_note(self, watch_item_id, **payload): return self._post(f'/api/observe/watch-items/{watch_item_id}/notes', payload)
    def list_attachments(self, watch_item_id): return self._get(f'/api/observe/watch-items/{watch_item_id}/attachments')
    def add_attachment(self, watch_item_id, source_path, description=None): return self._post(f'/api/observe/watch-items/{watch_item_id}/attachments', {'source_path': source_path, 'description': description})
    def get_watch_item_timeline(self, watch_item_id): return self._get(f'/api/observe/watch-items/{watch_item_id}/timeline')
    def list_global_timeline(self, limit=100): return self._get('/api/observe/timeline', {'limit': limit})
    def list_daily_bars(self, symbol, limit=240): return self._get(f'/api/observe/daily-bars/{symbol}', {'limit': limit})
    def scan_events(self, **payload): return self._post('/api/observe/events/scan', payload)
    def query_events(self, **params): return self._get('/api/observe/events/query', params)
    def event_snapshot(self, symbol, start=None, end=None): return self._get(f'/api/observe/events/snapshot/{symbol}', {'start': start, 'end': end})
    def scan_narrative_candidates(self, **payload): return self._post('/api/observe/narrative/candidates/scan', payload)
    def query_narrative_candidates(self, symbol, limit=20, start=None, end=None): return self._get('/api/observe/narrative/candidates/query', {'symbol': symbol, 'limit': limit, 'start': start, 'end': end})
    def narrative_candidate_snapshot(self, symbol, start=None, end=None): return self._get(f'/api/observe/narrative/candidates/snapshot/{symbol}', {'start': start, 'end': end})
    def analyze_narrative(self, **payload): return self._post('/api/observe/narrative/analyze', payload)
    def query_narrative(self, symbol, limit=10, start=None, end=None): return self._get('/api/observe/narrative/query', {'symbol': symbol, 'limit': limit, 'start': start, 'end': end})
    def narrative_snapshot(self, symbol, start=None, end=None): return self._get(f'/api/observe/narrative/snapshot/{symbol}', {'start': start, 'end': end})
    def analyze_action(self, **payload): return self._post('/api/observe/actions/analyze', payload)
    def query_actions(self, **params): return self._get('/api/observe/actions/query', params)
    def action_snapshot(self, symbol, start=None, end=None): return self._get(f'/api/observe/actions/snapshot/{symbol}', {'start': start, 'end': end})
    def create_plan(self, file): return self._post('/api/observe/plans/create', {'file': str(file)})
    def list_plans(self, **params): return self._get('/api/observe/plans', params)
    def show_plan(self, plan_id=None, symbol=None): return self._get('/api/observe/plans/show', {'plan_id': plan_id, 'symbol': symbol})
    def scan_plans(self, **payload): return self._post('/api/observe/plans/scan', payload)
    def query_alerts(self, **params): return self._get('/api/observe/plans/alerts', params)

    # stocklang
    def stocklang_init(self): return self._post('/api/stocklang/init', {})
    def stocklang_build_features(self, **payload): return self._post('/api/stocklang/build/features', payload)
    def stocklang_build_segments(self, **payload): return self._post('/api/stocklang/build/segments', payload)
    def stocklang_build_signals(self, **payload): return self._post('/api/stocklang/build/signals', payload)
    def stocklang_build_profiles(self, **payload): return self._post('/api/stocklang/build/profiles', payload)
    def stocklang_stock_profile(self, symbol, **params): return self._get(f'/api/stocklang/stocks/{symbol}/profile', params)
    def stocklang_stock_segments(self, symbol, **params): return self._get(f'/api/stocklang/stocks/{symbol}/segments', params)
    def stocklang_explain_stock(self, **payload): return self._post('/api/stocklang/stocks/explain', payload)
    def stocklang_ask(self, **payload): return self.stocklang_explain_stock(**payload)
    def stocklang_compare(self, **payload): return self._post('/api/stocklang/stocks/compare', payload)
    def stocklang_query(self, **payload): return self._post('/api/stocklang/query/language', payload)
    def stocklang_eval_strategy(self, **payload): return self._post('/api/stocklang/strategies/evaluate', payload)
    def stocklang_screen_strategy(self, **payload): return self._post('/api/stocklang/strategies/screen', payload)
    def stocklang_backtest_strategy(self, **payload): return self._post('/api/stocklang/strategies/backtest', payload)
    def stocklang_catalog(self): return self._get('/api/stocklang/catalog')
    def stocklang_schema(self, table_name): return self._get(f'/api/stocklang/schema/{table_name}')
    def stocklang_export_schema(self): return self._post('/api/stocklang/schema/export', {})
    def stocklang_sql(self, sql): return self._post('/api/stocklang/sql/readonly', {'sql': sql})
    def stocklang_workspace_read(self, path): return self._post('/api/stocklang/workspace/read', {'path': path})
    def stocklang_workspace_write(self, path, content): return self._post('/api/stocklang/workspace/write', {'path': path, 'content': content})

    # knowledge
    def knowledge_init(self, **payload): return self._post('/api/knowledge/init', payload)
    def knowledge_status(self): return self._get('/api/knowledge/status')
    def knowledge_sync(self, source_type, **payload): return self._post(f'/api/knowledge/sync/{source_type}', payload)
    def knowledge_sync_submit(self, source_type, **payload): return self._post(f'/api/knowledge/sync/{source_type}/submit', payload)
    def knowledge_search(self, **payload): return self._post('/api/knowledge/search', payload)
    def knowledge_stock_docs(self, symbol, **params): return self._get(f'/api/knowledge/stocks/{symbol}/docs', params)
    def knowledge_manifests(self, **params): return self._get('/api/knowledge/manifests', params)
    def knowledge_export_schema(self, **payload): return self._post('/api/knowledge/schema/export', payload)

    # fundamentals
    def fundamentals_init(self, **payload): return self._post('/api/fundamentals/init', payload)
    def fundamentals_status(self): return self._get('/api/fundamentals/status')
    def fundamentals_sync(self, table_name, **payload): return self._post(f'/api/fundamentals/sync/{table_name}', payload)
    def fundamentals_sync_submit(self, table_name, **payload): return self._post(f'/api/fundamentals/sync/{table_name}/submit', payload)
    def fundamentals_sync_all(self, **payload): return self._post('/api/fundamentals/sync-all', payload)
    def fundamentals_sync_all_submit(self, **payload): return self._post('/api/fundamentals/sync-all/submit', payload)
    def fundamentals_build_snapshot(self, **payload): return self._post('/api/fundamentals/build/snapshot', payload)
    def fundamentals_build_snapshot_submit(self, **payload): return self._post('/api/fundamentals/build/snapshot/submit', payload)
    def fundamentals_stock_snapshot(self, symbol, **params): return self._get(f'/api/fundamentals/stocks/{symbol}/snapshot', params)
    def fundamentals_explain_stock(self, **payload): return self._post('/api/fundamentals/stocks/explain', payload)
    def fundamentals_export_schema(self, **payload): return self._post('/api/fundamentals/schema/export', payload)

    # limit-up
    def limit_up_init(self, **payload): return self._post('/api/shortline/limit-up/init', payload)
    def limit_up_status(self): return self._get('/api/shortline/limit-up/status')
    def limit_up_build_pool(self, **payload): return self._post('/api/shortline/limit-up/build/pool', payload)
    def limit_up_build_pool_submit(self, **payload): return self._post('/api/shortline/limit-up/build/pool/submit', payload)
    def limit_up_build_labels(self, **payload): return self._post('/api/shortline/limit-up/build/next-day-labels', payload)
    def limit_up_build_labels_submit(self, **payload): return self._post('/api/shortline/limit-up/build/next-day-labels/submit', payload)
    def limit_up_daily_run(self, **payload): return self._post('/api/shortline/limit-up/daily-run', payload)
    def limit_up_daily_run_submit(self, **payload): return self._post('/api/shortline/limit-up/daily-run/submit', payload)
    def limit_up_list_pool(self, trade_date, **params): return self._get(f'/api/shortline/limit-up/pool/{trade_date}', params)
    def limit_up_ladder(self, trade_date, **params): return self._get(f'/api/shortline/limit-up/ladder/{trade_date}', params)
    def limit_up_export_schema(self, **payload): return self._post('/api/shortline/limit-up/schema/export', payload)
    def limit_up_decide(self, **payload): return self._post('/api/shortline/limit-up/decision', payload)
    def limit_up_note(self, **payload): return self._post('/api/shortline/limit-up/note', payload)
    def limit_up_eval_day(self, **payload): return self._post('/api/shortline/limit-up/eval/day', payload)
    def limit_up_eval_day_submit(self, **payload): return self._post('/api/shortline/limit-up/eval/day/submit', payload)
    def limit_up_review_summary(self, trade_date, **params): return self._get(f'/api/shortline/limit-up/eval/summary/{trade_date}', params)
    def limit_up_list_missed(self, trade_date, **params): return self._get(f'/api/shortline/limit-up/eval/missed/{trade_date}', params)
    def limit_up_import_theme_csv(self, **payload): return self._post('/api/shortline/limit-up/theme/import-csv', payload)
    def limit_up_list_themes(self, **params): return self._get('/api/shortline/limit-up/theme/list', params)
    def limit_up_daban_sync_day(self, **payload): return self._post('/api/shortline/limit-up/daban/sync/day', payload)
    def limit_up_daban_sync_day_submit(self, **payload): return self._post('/api/shortline/limit-up/daban/sync/day/submit', payload)
    def limit_up_daban_sync_range(self, **payload): return self._post('/api/shortline/limit-up/daban/sync/range', payload)
    def limit_up_daban_sync_range_submit(self, **payload): return self._post('/api/shortline/limit-up/daban/sync/range/submit', payload)
    def limit_up_daban_day(self, trade_date, **params): return self._get(f'/api/shortline/limit-up/daban/day/{trade_date}', params)
    def limit_up_build_canonical_day(self, **payload): return self._post('/api/shortline/limit-up/canonical/build/day', payload)
    def limit_up_build_canonical_day_submit(self, **payload): return self._post('/api/shortline/limit-up/canonical/build/day/submit', payload)
    def limit_up_build_canonical_range(self, **payload): return self._post('/api/shortline/limit-up/canonical/build/range', payload)
    def limit_up_build_canonical_range_submit(self, **payload): return self._post('/api/shortline/limit-up/canonical/build/range/submit', payload)
    def limit_up_update_research_pool_day(self, **payload): return self._post('/api/shortline/limit-up/research-pool/update/day', payload)
    def limit_up_update_research_pool_day_submit(self, **payload): return self._post('/api/shortline/limit-up/research-pool/update/day/submit', payload)
    def limit_up_update_research_pool_range(self, **payload): return self._post('/api/shortline/limit-up/research-pool/update/range', payload)
    def limit_up_update_research_pool_range_submit(self, **payload): return self._post('/api/shortline/limit-up/research-pool/update/range/submit', payload)
    def limit_up_evaluate_research_pool_day(self, **payload): return self._post('/api/shortline/limit-up/research-pool/evaluate/day', payload)
    def limit_up_evaluate_research_pool_day_submit(self, **payload): return self._post('/api/shortline/limit-up/research-pool/evaluate/day/submit', payload)
    def limit_up_research_pool(self, **params): return self._get('/api/shortline/limit-up/research-pool', params)
    def limit_up_research_stock(self, symbol, **params): return self._get(f'/api/shortline/limit-up/research-pool/{symbol}', params)

    def limit_up_strategy_signal_build(self, **payload): return self._post('/api/shortline/limit-up/strategy/signal/build', payload)
    def limit_up_strategy_signal_build_submit(self, **payload): return self._post('/api/shortline/limit-up/strategy/signal/build/submit', payload)
    def limit_up_strategy_signals(self, **params): return self._get('/api/shortline/limit-up/strategy/signals', params)
    def limit_up_strategy_backtest(self, **payload): return self._post('/api/shortline/limit-up/strategy/backtest', payload)
    def limit_up_strategy_backtest_submit(self, **payload): return self._post('/api/shortline/limit-up/strategy/backtest/submit', payload)
    def limit_up_strategy_backtest_runs(self, **params): return self._get('/api/shortline/limit-up/strategy/backtest/runs', params)
    def limit_up_strategy_backtest_show(self, run_id, **params): return self._get(f'/api/shortline/limit-up/strategy/backtest/{run_id}', params)
    def limit_up_strategy_optimize(self, **payload): return self._post('/api/shortline/limit-up/strategy/optimize', payload)
    def limit_up_strategy_optimize_submit(self, **payload): return self._post('/api/shortline/limit-up/strategy/optimize/submit', payload)

    def limit_up_mark_research(self, **payload): return self._post('/api/shortline/limit-up/research-pool/mark', payload)
    def limit_up_promote_observe(self, **payload): return self._post('/api/shortline/limit-up/research-pool/promote-observe', payload)

    # company graph
    def company_graph_init(self, **payload): return self._post('/api/company-graph/init', payload)
    def company_graph_status(self): return self._get('/api/company-graph/status')
    def company_graph_sync_company_basics(self, **payload): return self._post('/api/company-graph/sync/company-basics', payload)
    def company_graph_sync_company_basics_submit(self, **payload): return self._post('/api/company-graph/sync/company-basics/submit', payload)
    def company_graph_sync_products(self, **payload): return self._post('/api/company-graph/sync/products', payload)
    def company_graph_sync_products_submit(self, **payload): return self._post('/api/company-graph/sync/products/submit', payload)
    def company_graph_sync_industries(self, **payload): return self._post('/api/company-graph/sync/industries', payload)
    def company_graph_sync_industries_submit(self, **payload): return self._post('/api/company-graph/sync/industries/submit', payload)
    def company_graph_sync_themes(self, **payload): return self._post('/api/company-graph/sync/themes', payload)
    def company_graph_sync_themes_submit(self, **payload): return self._post('/api/company-graph/sync/themes/submit', payload)
    def company_graph_sync_anns(self, **payload): return self._post('/api/company-graph/sync/anns', payload)
    def company_graph_sync_anns_submit(self, **payload): return self._post('/api/company-graph/sync/anns/submit', payload)
    def company_graph_company(self, symbol, **params): return self._get(f'/api/company-graph/companies/{symbol}', params)
    def company_graph_theme_search(self, **params): return self._get('/api/company-graph/themes/search', params)
    def company_graph_export_schema(self, **payload): return self._post('/api/company-graph/schema/export', payload)

    # multibagger
    def multibagger_init(self): return self._post('/api/research/multibagger/init', {})
    def multibagger_scan(self, **payload): return self._post('/api/research/multibagger/scan', payload)
    def multibagger_runs(self): return self._get('/api/research/multibagger/runs')
    def multibagger_results(self, run_id, **params): return self._get(f'/api/research/multibagger/results/{run_id}', params)
    def multibagger_events(self, run_id, **params): return self._get(f'/api/research/multibagger/events/{run_id}', params)
    def multibagger_export_schema(self): return self._post('/api/research/multibagger/schema/export', {})

class RemoteObserveService:
    def __init__(self, cfg):
        server_cfg = cfg.raw.get('server', {}) if cfg is not None else {}
        base_url = server_cfg.get('base_url') or f"http://{server_cfg.get('host', '127.0.0.1')}:{server_cfg.get('port', 8718)}"
        self.client = TradeViewHttpClient(base_url=base_url, timeout=int(server_cfg.get('timeout', 120)))

    def initialize(self):
        return None

    def create_topic(self, name, description=None, status='active'):
        return self.client.create_topic(name, description=description, status=status)['topic_id']
    def list_topics(self):
        return pd.DataFrame(self.client.list_topics().get('items') or [])
    def import_batch_from_file(self, file_path, batch_name=None, topic_id=None):
        return self.client.import_batch(file=file_path, batch_name=batch_name, topic_id=topic_id)['batch_id']
    def list_import_batches(self):
        return pd.DataFrame(self.client.list_import_batches().get('items') or [])
    def list_batch_items(self, batch_id):
        return pd.DataFrame(self.client.list_batch_items(batch_id).get('items') or [])
    def get_batch_item_detail(self, batch_item_id):
        return self.client.get_batch_item_detail(batch_item_id)
    def save_analysis_decision(self, batch_item_id, decision_status, reason=None, topic_id=None, confidence=None, priority_score=None):
        return self.client.save_analysis_decision(batch_item_id=batch_item_id, decision_status=decision_status, reason=reason, topic_id=topic_id, confidence=confidence, priority_score=priority_score)['decision_id']
    def list_watch_items(self, include_archived=False, refresh_metrics=False):
        return pd.DataFrame(self.client.list_watch_items(include_archived=include_archived, refresh_metrics=refresh_metrics).get('items') or [])
    def get_watch_detail(self, watch_item_id):
        return self.client.get_watch_detail(watch_item_id)
    def list_daily_bars(self, symbol, limit=240):
        return pd.DataFrame(self.client.list_daily_bars(symbol, limit=limit).get('items') or [])
    def list_trades(self, watch_item_id):
        return pd.DataFrame(self.client.list_trades(watch_item_id).get('items') or [])
    def list_notes(self, watch_item_id):
        return pd.DataFrame(self.client.list_notes(watch_item_id).get('items') or [])
    def list_attachments(self, watch_item_id):
        return pd.DataFrame(self.client.list_attachments(watch_item_id).get('items') or [])
    def get_watch_item_timeline(self, watch_item_id):
        return pd.DataFrame(self.client.get_watch_item_timeline(watch_item_id).get('items') or [])
    def list_global_timeline(self, limit=100):
        return pd.DataFrame(self.client.list_global_timeline(limit=limit).get('items') or [])
    def archive_watch_item(self, watch_item_id, archive_reason=None):
        return self.client.archive_watch_item(watch_item_id, archive_reason=archive_reason)
    def restore_watch_item(self, watch_item_id, reason=None):
        return self.client.restore_watch_item(watch_item_id, reason=reason)
    def delete_watch_item(self, watch_item_id, remove_files=True):
        return self.client.delete_watch_item(watch_item_id, remove_files=remove_files)
    def get_watch_pool_stats(self, include_archived=False, refresh_metrics=False):
        stats = self.client.get_watch_pool_stats(include_archived=include_archived, refresh_metrics=refresh_metrics) or {}
        df_raw = stats.get('df')
        if isinstance(df_raw, list):
            stats['df'] = pd.DataFrame(df_raw)
        elif df_raw is None:
            stats['df'] = pd.DataFrame()
        return stats
    def build_watch_pool_report(self, include_archived=False, refresh_metrics=False):
        return self.client.build_watch_pool_report(include_archived=include_archived, refresh_metrics=refresh_metrics)['report']
    def record_trade(self, watch_item_id, **kwargs):
        return self.client.record_trade(watch_item_id, **kwargs).get('trade_id')
    def add_note(self, watch_item_id, note_type, title, content):
        return self.client.add_note(watch_item_id, note_type=note_type, title=title, content=content).get('note_id')
    def add_attachment(self, watch_item_id, source_path, description=None):
        return self.client.add_attachment(watch_item_id, source_path, description=description).get('attachment_id')
    def get_watch_plan(self, plan_id=None, symbol=None):
        return self.client.show_plan(plan_id=plan_id, symbol=symbol)
    def list_watch_plans(self, symbol=None, status=None, plan_type=None, active_only=False, limit=500):
        return pd.DataFrame(self.client.list_plans(symbol=symbol, status=status, plan_type=plan_type, active_only=active_only, limit=limit).get('items') or [])
    def query_watch_plan_alerts(self, symbol=None, all_active=False, latest=False, limit=100):
        return pd.DataFrame(self.client.query_alerts(symbol=symbol, all_active=all_active, latest=latest, limit=limit).get('items') or [])
