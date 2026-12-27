from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Optional

import pandas as pd

from trade_view.common.calendar import format_yyyymmdd, parse_date
from trade_view.common.config import load_config
from trade_view.clients.http_client import TradeViewHttpClient


def _base_url_from_cfg(cfg) -> str:
    server_cfg = cfg.raw.get('server', {})
    return (
        os.environ.get('TRADE_VIEW_API')
        or server_cfg.get('base_url')
        or f"http://{server_cfg.get('host', '127.0.0.1')}:{server_cfg.get('port', 8718)}"
    )


def _client(cfg) -> TradeViewHttpClient:
    server_cfg = cfg.raw.get('server', {})
    return TradeViewHttpClient(base_url=_base_url_from_cfg(cfg), timeout=int(server_cfg.get('timeout', 120)))


def _df(items) -> pd.DataFrame:
    return pd.DataFrame(items or [])


def _parse_symbols(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        raw = value
    else:
        raw = str(value).replace(';', ',').split(',')
    symbols = [str(s).strip().zfill(6) for s in raw if str(s).strip()]
    return symbols or None


def _json_print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, default=str, indent=2))


def _take(items, n=3):
    return list(items or [])[:n]


def _fundamentals_stock_brief(snap: dict) -> dict:
    scores = {
        'growth_score': snap.get('growth_score'),
        'quality_score': snap.get('quality_score'),
        'cashflow_quality_score': snap.get('cashflow_quality_score'),
        'value_score': snap.get('value_score'),
        'financial_risk_score': snap.get('financial_risk_score'),
    }
    risk_score = snap.get('financial_risk_score')
    try:
        scores['financial_safety_score'] = None if risk_score is None else round(1.0 - float(risk_score), 4)
    except Exception:
        scores['financial_safety_score'] = None
    return {
        'symbol': snap.get('symbol'),
        'trade_date': snap.get('trade_date'),
        'end_date': snap.get('end_date'),
        'ann_date': snap.get('ann_date'),
        'summary': snap.get('summary_short'),
        'tags': snap.get('tags', []),
        'strengths': _take(snap.get('strengths'), 3),
        'risks': _take(snap.get('risks'), 3),
        'watch_points': _take(snap.get('watch_points'), 3),
        'warning_flags': snap.get('warning_flags', []),
        'scores': scores,
        'key_metrics': {
            'revenue': snap.get('revenue'),
            'revenue_yoy': snap.get('revenue_yoy'),
            'netprofit': snap.get('netprofit'),
            'netprofit_yoy': snap.get('netprofit_yoy'),
            'ocf_to_profit_ratio': snap.get('ocf_to_profit_ratio'),
            'gross_margin': snap.get('gross_margin'),
            'roe': snap.get('roe'),
            'debt_to_assets': snap.get('debt_to_assets'),
            'quick_ratio': snap.get('quick_ratio'),
            'inventory_yoy': snap.get('inventory_yoy'),
            'accounts_receiv_yoy': snap.get('accounts_receiv_yoy'),
        },
        'snapshot_version': snap.get('snapshot_version'),
    }


def _print_fundamentals_text(data: dict) -> None:
    print(f"{data.get('symbol', '')}  {data.get('summary') or data.get('answer') or ''}")
    if data.get('tags'):
        print('标签：' + '、'.join(data.get('tags') or []))
    if data.get('strengths'):
        print('亮点：')
        for item in _take(data.get('strengths'), 5):
            print(f'  - {item}')
    if data.get('risks'):
        print('风险：')
        for item in _take(data.get('risks'), 5):
            print(f'  - {item}')
    if data.get('watch_points'):
        print('跟踪：')
        for item in _take(data.get('watch_points'), 5):
            print(f'  - {item}')
    if data.get('scores'):
        print('分数：' + json.dumps(data.get('scores'), ensure_ascii=False, default=str))
    if data.get('forecast') and data['forecast'].get('line'):
        print(data['forecast']['line'])
    if data.get('express') and data['express'].get('line'):
        print(data['express']['line'])
    if data.get('dividend'):
        div = data.get('dividend') or {}
        if div.get('latest_div_proc') or div.get('latest_cash_div_tax') is not None:
            print('分红：' + json.dumps(div, ensure_ascii=False, default=str))
    if data.get('audit'):
        audit = data.get('audit') or {}
        if audit.get('audit_result') or audit.get('audit_risk_flag'):
            print('审计：' + json.dumps(audit, ensure_ascii=False, default=str))
    if data.get('disclosure'):
        disc = data.get('disclosure') or {}
        if disc.get('next_report_pre_date') and disc.get('next_report_pre_date') != 'NA':
            print('披露：' + json.dumps(disc, ensure_ascii=False, default=str))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='trade_view CLI')
    parser.add_argument('--config', default=None, help='Path to client settings.yaml')
    parser.add_argument('--base-url', default=None, help='TradeView server URL, e.g. http://127.0.0.1:8718; overrides config and TRADE_VIEW_API')
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('server-health', help='Check local server health')
    p_srv = sub.add_parser('server-run', help='Deprecated: use trade-view-server run')
    p_srv.add_argument('--host', default=None)
    p_srv.add_argument('--port', type=int, default=None)
    p_srv.add_argument('--reload', action='store_true')

    p_list = sub.add_parser('sync-list', help='Refresh stock universe')
    p_list.add_argument('--provider', default=None)
    p_list.add_argument('--token', default=None)

    p_sync = sub.add_parser('sync-daily', help='Sync local daily bars')
    p_sync.add_argument('--provider', default=None)
    p_sync.add_argument('--token', default=None)
    p_sync.add_argument('--mode', choices=['full', 'incremental'], default='incremental')
    p_sync.add_argument('--start', default=None)
    p_sync.add_argument('--end', default=None)
    p_sync.add_argument('--workers', type=int, default=None)
    p_sync.add_argument('--limit', type=int, default=None)
    p_sync.add_argument('--refresh-list', action='store_true')
    p_sync.add_argument('--req-interval', type=float, default=None)
    p_sync.add_argument('--no-wait', action='store_true')

    sub.add_parser('validate-daily', help='Validate local parquet coverage')

    p_market = sub.add_parser('market-profile', help='Build daily snapshot + market profile')
    p_market.add_argument('--date', required=True)
    p_market.add_argument('--limit', type=int, default=None)
    p_market.add_argument('--skip-plots', action='store_true')

    p_observe_init = sub.add_parser('observe-init', help='Initialize observe database')
    p_observe_init.add_argument('--sync-stock-master', action='store_true')

    p_observe_import = sub.add_parser('observe-import', help='Import external symbols into observe batch')
    p_observe_import.add_argument('--file', required=True)
    p_observe_import.add_argument('--batch-name', default=None)
    p_observe_import.add_argument('--topic', default=None)

    p_plan_create = sub.add_parser('observe-plan-create', help='Create or update a watch plan from YAML file')
    p_plan_create.add_argument('--file', required=True)

    p_plan_list = sub.add_parser('observe-plan-list', help='List watch plans')
    p_plan_list.add_argument('--symbol', default=None)
    p_plan_list.add_argument('--status', default=None)
    p_plan_list.add_argument('--plan-type', default=None)
    p_plan_list.add_argument('--active-only', action='store_true')
    p_plan_list.add_argument('--json', action='store_true')

    p_plan_show = sub.add_parser('observe-plan-show', help='Show a single watch plan')
    p_plan_show.add_argument('--plan-id', default=None)
    p_plan_show.add_argument('--symbol', default=None)
    p_plan_show.add_argument('--json', action='store_true')

    p_plan_scan = sub.add_parser('observe-scan-plans', help='Scan active watch plans and generate alerts')
    p_plan_scan.add_argument('--symbol', default=None)
    p_plan_scan.add_argument('--all-active', action='store_true')
    p_plan_scan.add_argument('--date', default=None)
    p_plan_scan.add_argument('--json', action='store_true')
    p_plan_scan.add_argument('--no-wait', action='store_true')

    p_alerts = sub.add_parser('observe-query-alerts', help='Query generated watch plan alerts')
    p_alerts.add_argument('--symbol', default=None)
    p_alerts.add_argument('--all-active', action='store_true')
    p_alerts.add_argument('--latest', action='store_true')
    p_alerts.add_argument('--limit', type=int, default=100)
    p_alerts.add_argument('--json', action='store_true')
    p_alerts.add_argument('--export', default=None)

    p_event = sub.add_parser('observe-scan-events', help='Scan K-line events for a symbol or all watch items')
    p_event.add_argument('--symbol', default=None)
    p_event.add_argument('--all-watch', action='store_true')
    p_event.add_argument('--force', action='store_true')
    p_event.add_argument('--start', default=None)
    p_event.add_argument('--end', default=None)
    p_event.add_argument('--recent-days', type=int, default=None)
    p_event.add_argument('--warmup-days', type=int, default=60)
    p_event.add_argument('--no-wait', action='store_true')

    p_narr = sub.add_parser('observe-scan-narrative', help='Scan narrative candidates')
    p_narr.add_argument('--symbol', default=None)
    p_narr.add_argument('--all-watch', action='store_true')
    p_narr.add_argument('--force', action='store_true')
    p_narr.add_argument('--start', default=None)
    p_narr.add_argument('--end', default=None)
    p_narr.add_argument('--recent-days', type=int, default=None)
    p_narr.add_argument('--warmup-days', type=int, default=60)
    p_narr.add_argument('--no-wait', action='store_true')

    p_narr_eval = sub.add_parser('observe-analyze-narrative', help='Generate formal narrative events')
    p_narr_eval.add_argument('--symbol', default=None)
    p_narr_eval.add_argument('--all-watch', action='store_true')
    p_narr_eval.add_argument('--force', action='store_true')
    p_narr_eval.add_argument('--provider', default=None)
    p_narr_eval.add_argument('--start', default=None)
    p_narr_eval.add_argument('--end', default=None)
    p_narr_eval.add_argument('--recent-days', type=int, default=None)
    p_narr_eval.add_argument('--warmup-days', type=int, default=60)
    p_narr_eval.add_argument('--no-wait', action='store_true')

    p_query_events = sub.add_parser('observe-query-events', help='Query scanned K-line events from observe DB')
    p_query_events.add_argument('--symbol', default=None)
    p_query_events.add_argument('--all-watch', action='store_true')
    p_query_events.add_argument('--include-archived', action='store_true')
    p_query_events.add_argument('--level', action='append', choices=['atomic', 'structural'], default=None)
    p_query_events.add_argument('--type', action='append', dest='event_types', default=None)
    p_query_events.add_argument('--start', default=None)
    p_query_events.add_argument('--end', default=None)
    p_query_events.add_argument('--latest-per-symbol', action='store_true')
    p_query_events.add_argument('--limit', type=int, default=100)
    p_query_events.add_argument('--json', action='store_true')
    p_query_events.add_argument('--export', default=None)

    p_action_eval = sub.add_parser('observe-analyze-action', help='Generate action recommendation')
    p_action_eval.add_argument('--symbol', default=None)
    p_action_eval.add_argument('--all-watch', action='store_true')
    p_action_eval.add_argument('--force', action='store_true')
    p_action_eval.add_argument('--provider', default=None)
    p_action_eval.add_argument('--start', default=None)
    p_action_eval.add_argument('--end', default=None)
    p_action_eval.add_argument('--recent-days', type=int, default=None)
    p_action_eval.add_argument('--warmup-days', type=int, default=60)
    p_action_eval.add_argument('--no-wait', action='store_true')

    p_query_action = sub.add_parser('observe-query-action', help='Query generated action recommendations from observe DB')
    p_query_action.add_argument('--symbol', default=None)
    p_query_action.add_argument('--all-watch', action='store_true')
    p_query_action.add_argument('--include-archived', action='store_true')
    p_query_action.add_argument('--action', action='append', dest='actions', default=None)
    p_query_action.add_argument('--start', default=None)
    p_query_action.add_argument('--end', default=None)
    p_query_action.add_argument('--limit', type=int, default=100)
    p_query_action.add_argument('--json', action='store_true')
    p_query_action.add_argument('--export', default=None)

    p_job = sub.add_parser('job-show', help='Show job status')
    p_job.add_argument('--job-id', required=True)
    p_job_items = sub.add_parser('job-items', help='Show job items')
    p_job_items.add_argument('--job-id', required=True)
    p_job_items.add_argument('--limit', type=int, default=200)


    p_sl_init = sub.add_parser('stocklang-init', help='Initialize stocklang runtime dirs')
    p_sl_init.add_argument('--data-dir', default=None)

    p_sl_feat = sub.add_parser('stocklang-build-features', help='Build stocklang feature snapshot')
    p_sl_feat.add_argument('--data-dir', default=None)
    p_sl_feat.add_argument('--symbols', default=None)
    p_sl_feat.add_argument('--min-history', type=int, default=80)
    p_sl_feat.add_argument('--workers', type=int, default=0)
    p_sl_feat.add_argument('--no-progress', action='store_true')

    p_sl_seg = sub.add_parser('stocklang-build-segments', help='Build stocklang price segments')
    p_sl_seg.add_argument('--data-dir', default=None)
    p_sl_seg.add_argument('--symbols', default=None)
    p_sl_seg.add_argument('--min-history', type=int, default=80)
    p_sl_seg.add_argument('--workers', type=int, default=0)
    p_sl_seg.add_argument('--no-progress', action='store_true')

    p_sl_sig = sub.add_parser('stocklang-build-signals', help='Build stocklang strategy signals')
    p_sl_sig.add_argument('--data-dir', default=None)
    p_sl_sig.add_argument('--symbols', default=None)
    p_sl_sig.add_argument('--as-of-date', default=None)

    p_sl_prof = sub.add_parser('stocklang-build-profiles', help='Build stocklang language profiles')
    p_sl_prof.add_argument('--data-dir', default=None)
    p_sl_prof.add_argument('--symbols', default=None)
    p_sl_prof.add_argument('--as-of-date', default=None)

    p_sl_schema = sub.add_parser('stocklang-export-schema', help='Export stocklang DuckDB schema docs')
    p_sl_schema.add_argument('--data-dir', default=None)

    p_sl_query = sub.add_parser('stocklang-query', help='Language search for stocks')
    p_sl_query.add_argument('--data-dir', default=None)
    p_sl_query.add_argument('--text', required=True)
    p_sl_query.add_argument('--as-of-date', default=None)
    p_sl_query.add_argument('--limit', type=int, default=30)
    p_sl_query.add_argument('--json', action='store_true')

    p_sl_stock = sub.add_parser('stocklang-stock', help='Show single-stock profile')
    p_sl_stock.add_argument('--data-dir', default=None)
    p_sl_stock.add_argument('--symbol', required=True)
    p_sl_stock.add_argument('--as-of-date', default=None)

    p_sl_explain = sub.add_parser('stocklang-explain-stock', help='Explain one stock based on profile, segments and strategy signals')
    p_sl_explain.add_argument('--data-dir', default=None)
    p_sl_explain.add_argument('--symbol', required=True)
    p_sl_explain.add_argument('--question', required=True)
    p_sl_explain.add_argument('--as-of-date', default=None)

    p_sl_ask = sub.add_parser('stocklang-ask', help='[deprecated] Alias for stocklang-explain-stock')
    p_sl_ask.add_argument('--data-dir', default=None)
    p_sl_ask.add_argument('--symbol', required=True)
    p_sl_ask.add_argument('--question', required=True)
    p_sl_ask.add_argument('--as-of-date', default=None)

    p_sl_eval = sub.add_parser('stocklang-eval-strategy', help='Evaluate one strategy on one stock')
    p_sl_eval.add_argument('--data-dir', default=None)
    p_sl_eval.add_argument('--symbol', required=True)
    p_sl_eval.add_argument('--strategy-name', required=True)
    p_sl_eval.add_argument('--as-of-date', default=None)

    p_sl_screen = sub.add_parser('stocklang-screen-strategy', help='Screen stocks by one strategy')
    p_sl_screen.add_argument('--data-dir', default=None)
    p_sl_screen.add_argument('--strategy-name', required=True)
    p_sl_screen.add_argument('--as-of-date', default=None)
    p_sl_screen.add_argument('--limit', type=int, default=30)

    p_sl_sql = sub.add_parser('stocklang-readonly-sql', help='Run readonly SQL against stocklang DuckDB')
    p_sl_sql.add_argument('--data-dir', default=None)
    p_sl_sql.add_argument('--sql', required=True)


    p_fd_init = sub.add_parser('fundamentals-init', help='Initialize fundamentals subsystem')
    p_fd_init.add_argument('--data-dir', default=None)

    p_fd_sync = sub.add_parser('fundamentals-sync', help='Sync one fundamentals table from Tushare')
    p_fd_sync.add_argument('--data-dir', default=None)
    p_fd_sync.add_argument('--table-name', required=True, choices=['income', 'balancesheet', 'cashflow', 'indicator', 'forecast', 'express', 'dividend', 'fina_audit', 'disclosure_date'])
    p_fd_sync.add_argument('--symbols', required=True)
    p_fd_sync.add_argument('--start-date', default=None)
    p_fd_sync.add_argument('--end-date', default=None)
    p_fd_sync.add_argument('--no-wait', action='store_true')

    p_fd_sync_all = sub.add_parser('fundamentals-sync-all', help='Sync all supported fundamentals tables from Tushare')
    p_fd_sync_all.add_argument('--data-dir', default=None)
    p_fd_sync_all.add_argument('--symbols', required=True)
    p_fd_sync_all.add_argument('--start-date', default=None)
    p_fd_sync_all.add_argument('--end-date', default=None)
    p_fd_sync_all.add_argument('--no-wait', action='store_true')

    p_fd_snapshot = sub.add_parser('fundamentals-build-snapshot', help='Build local fundamentals snapshot')
    p_fd_snapshot.add_argument('--data-dir', default=None)
    p_fd_snapshot.add_argument('--symbols', default=None)
    p_fd_snapshot.add_argument('--as-of-date', default=None)
    p_fd_snapshot.add_argument('--no-wait', action='store_true')

    p_fd_stock = sub.add_parser('fundamentals-stock', help='Show one stock fundamentals snapshot')
    p_fd_stock.add_argument('--data-dir', default=None)
    p_fd_stock.add_argument('--symbol', required=True)
    p_fd_stock.add_argument('--as-of-date', default=None)
    p_fd_stock.add_argument('--raw', action='store_true', help='Print the full raw snapshot JSON')
    p_fd_stock.add_argument('--text', action='store_true', help='Print a compact human-readable report instead of JSON')

    p_fd_explain = sub.add_parser('fundamentals-explain-stock', help='Explain one stock from fundamentals snapshot')
    p_fd_explain.add_argument('--data-dir', default=None)
    p_fd_explain.add_argument('--symbol', required=True)
    p_fd_explain.add_argument('--question', required=True)
    p_fd_explain.add_argument('--as-of-date', default=None)
    p_fd_explain.add_argument('--with-snapshot', action='store_true', help='Include the full raw snapshot in the response')
    p_fd_explain.add_argument('--raw-json', action='store_true', help='Print the full JSON response')
    p_fd_explain.add_argument('--text', action='store_true', help='Print a compact human-readable explanation instead of JSON')

    p_fd_schema = sub.add_parser('fundamentals-export-schema', help='Export fundamentals schema docs')
    p_fd_schema.add_argument('--data-dir', default=None)

    p_kn_init = sub.add_parser('knowledge-init', help='Initialize knowledge subsystem')
    p_kn_init.add_argument('--data-dir', default=None)

    p_kn_sync = sub.add_parser('knowledge-sync', help='Sync one knowledge source from Tushare')
    p_kn_sync.add_argument('--data-dir', default=None)
    p_kn_sync.add_argument('--source-type', required=True, choices=['anns_d', 'research_report', 'news', 'irm_qa_sh', 'irm_qa_sz'])
    p_kn_sync.add_argument('--symbols', default=None)
    p_kn_sync.add_argument('--start-date', default=None)
    p_kn_sync.add_argument('--end-date', default=None)
    p_kn_sync.add_argument('--trade-date', default=None)
    p_kn_sync.add_argument('--ann-date', default=None)
    p_kn_sync.add_argument('--src', default=None)
    p_kn_sync.add_argument('--report-type', default=None)
    p_kn_sync.add_argument('--inst-csname', default=None)
    p_kn_sync.add_argument('--ind-name', default=None)
    p_kn_sync.add_argument('--no-wait', action='store_true')

    p_kn_search = sub.add_parser('knowledge-search', help='Search local knowledge documents')
    p_kn_search.add_argument('--data-dir', default=None)
    p_kn_search.add_argument('--keyword', default=None)
    p_kn_search.add_argument('--symbol', default=None)
    p_kn_search.add_argument('--source-type', default=None)
    p_kn_search.add_argument('--limit', type=int, default=100)
    p_kn_search.add_argument('--json', action='store_true')

    p_kn_stock = sub.add_parser('knowledge-stock', help='List local knowledge docs for one stock')
    p_kn_stock.add_argument('--data-dir', default=None)
    p_kn_stock.add_argument('--symbol', required=True)
    p_kn_stock.add_argument('--source-type', default=None)
    p_kn_stock.add_argument('--limit', type=int, default=200)
    p_kn_stock.add_argument('--json', action='store_true')

    p_kn_manifest = sub.add_parser('knowledge-manifests', help='List knowledge sync manifests')
    p_kn_manifest.add_argument('--data-dir', default=None)
    p_kn_manifest.add_argument('--source-type', default=None)
    p_kn_manifest.add_argument('--limit', type=int, default=100)
    p_kn_manifest.add_argument('--json', action='store_true')

    p_kn_schema = sub.add_parser('knowledge-export-schema', help='Export knowledge schema docs')
    p_kn_schema.add_argument('--data-dir', default=None)


    p_lu_init = sub.add_parser('limit-up-init', help='Initialize limit-up research DB')
    p_lu_init.add_argument('--data-dir', default=None)

    p_lu_pool = sub.add_parser('limit-up-build-pool', help='Build limit-up event pool from daily bars')
    p_lu_pool.add_argument('--data-dir', default=None)
    p_lu_pool.add_argument('--symbols', default=None)
    p_lu_pool.add_argument('--start-date', default=None)
    p_lu_pool.add_argument('--end-date', default=None)
    p_lu_pool.add_argument('--include-broken', action='store_true')
    p_lu_pool.add_argument('--no-wait', action='store_true')

    p_lu_label = sub.add_parser('limit-up-build-next-day-labels', help='Build next-day labels for limit-up pool')
    p_lu_label.add_argument('--data-dir', default=None)
    p_lu_label.add_argument('--symbols', default=None)
    p_lu_label.add_argument('--start-date', default=None)
    p_lu_label.add_argument('--end-date', default=None)
    p_lu_label.add_argument('--no-wait', action='store_true')

    p_lu_daily = sub.add_parser('limit-up-daily-run', help='Build pool and next-day labels over a small rolling window')
    p_lu_daily.add_argument('--data-dir', default=None)
    p_lu_daily.add_argument('--trade-date', required=True)
    p_lu_daily.add_argument('--symbols', default=None)
    p_lu_daily.add_argument('--rebuild-window-days', type=int, default=7)
    p_lu_daily.add_argument('--include-broken', action='store_true')
    p_lu_daily.add_argument('--no-wait', action='store_true')

    p_lu_list = sub.add_parser('limit-up-list-pool', help='List one-day limit-up pool')
    p_lu_list.add_argument('--data-dir', default=None)
    p_lu_list.add_argument('--trade-date', required=True)
    p_lu_list.add_argument('--limit', type=int, default=100)
    p_lu_list.add_argument('--json', action='store_true')

    p_lu_ladder = sub.add_parser('limit-up-ladder', help='Show textual ladder grouped by board or theme')
    p_lu_ladder.add_argument('--data-dir', default=None)
    p_lu_ladder.add_argument('--trade-date', required=True)
    p_lu_ladder.add_argument('--group-by', default='board', choices=['board', 'theme'])

    p_lu_status = sub.add_parser('limit-up-status', help='Show limit-up subsystem status')
    p_lu_status.add_argument('--data-dir', default=None)

    p_lu_schema = sub.add_parser('limit-up-export-schema', help='Export limit-up schema docs')
    p_lu_schema.add_argument('--data-dir', default=None)

    p_lu_decide = sub.add_parser('limit-up-decide', help='Save manual screening decision')
    p_lu_decide.add_argument('--data-dir', default=None)
    p_lu_decide.add_argument('--trade-date', required=True)
    p_lu_decide.add_argument('--symbol', required=True)
    p_lu_decide.add_argument('--status', required=True)
    p_lu_decide.add_argument('--reason', default='')
    p_lu_decide.add_argument('--manual-score', type=float, default=None)
    p_lu_decide.add_argument('--action-plan', default='')

    p_lu_note = sub.add_parser('limit-up-note', help='Save manual research note')
    p_lu_note.add_argument('--data-dir', default=None)
    p_lu_note.add_argument('--trade-date', required=True)
    p_lu_note.add_argument('--symbol', required=True)
    p_lu_note.add_argument('--title', default='')
    p_lu_note.add_argument('--thesis', default='')
    p_lu_note.add_argument('--risk-points', default='')
    p_lu_note.add_argument('--conclusion', default='')
    p_lu_note.add_argument('--rating', type=int, default=None)
    p_lu_note.add_argument('--action-plan', default='')

    p_lu_eval = sub.add_parser('limit-up-eval-day', help='Evaluate one trade date against next-day result')
    p_lu_eval.add_argument('--data-dir', default=None)
    p_lu_eval.add_argument('--trade-date', required=True)
    p_lu_eval.add_argument('--positive-rule', default='high_7')
    p_lu_eval.add_argument('--no-wait', action='store_true')

    p_lu_summary = sub.add_parser('limit-up-review-summary', help='Show evaluation summary')
    p_lu_summary.add_argument('--data-dir', default=None)
    p_lu_summary.add_argument('--trade-date', required=True)
    p_lu_summary.add_argument('--positive-rule', default='high_7')

    p_lu_missed = sub.add_parser('limit-up-list-missed', help='List missed positives')
    p_lu_missed.add_argument('--data-dir', default=None)
    p_lu_missed.add_argument('--trade-date', required=True)
    p_lu_missed.add_argument('--positive-rule', default='high_7')
    p_lu_missed.add_argument('--json', action='store_true')

    p_lu_theme_import = sub.add_parser('limit-up-import-theme-csv', help='Import manual theme mapping csv')
    p_lu_theme_import.add_argument('--data-dir', default=None)
    p_lu_theme_import.add_argument('--csv', required=True)

    p_lu_theme_list = sub.add_parser('limit-up-list-themes', help='List theme mapping rows')
    p_lu_theme_list.add_argument('--data-dir', default=None)
    p_lu_theme_list.add_argument('--trade-date', default=None)
    p_lu_theme_list.add_argument('--theme-name', default=None)
    p_lu_theme_list.add_argument('--limit', type=int, default=200)
    p_lu_theme_list.add_argument('--json', action='store_true')

    p_lu_daban_sync = sub.add_parser('limit-up-sync-daban', help='Sync Tushare daban topic data for one trade date')
    p_lu_daban_sync.add_argument('--data-dir', default=None)
    p_lu_daban_sync.add_argument('--trade-date', required=True)
    p_lu_daban_sync.add_argument('--apis', default='core', help='core, all, or comma list: limit_list_d,limit_list_ths,limit_step,limit_cpt_list,top_list,top_inst')
    p_lu_daban_sync.add_argument('--ths-limit-types', default=None, help='Comma list, e.g. 涨停池,连板池,炸板池,跌停池')
    p_lu_daban_sync.add_argument('--sleep-sec', type=float, default=0.0)
    p_lu_daban_sync.add_argument('--no-wait', action='store_true')

    p_lu_daban_range = sub.add_parser('limit-up-sync-daban-range', help='Sync Tushare daban topic data over a date range')
    p_lu_daban_range.add_argument('--data-dir', default=None)
    p_lu_daban_range.add_argument('--start-date', required=True)
    p_lu_daban_range.add_argument('--end-date', required=True)
    p_lu_daban_range.add_argument('--apis', default='core')
    p_lu_daban_range.add_argument('--ths-limit-types', default=None)
    p_lu_daban_range.add_argument('--sleep-sec', type=float, default=0.0)
    p_lu_daban_range.add_argument('--no-wait', action='store_true')

    p_lu_daban_day = sub.add_parser('limit-up-daban-day', help='Query one-day Tushare daban topic data')
    p_lu_daban_day.add_argument('--data-dir', default=None)
    p_lu_daban_day.add_argument('--trade-date', required=True)
    p_lu_daban_day.add_argument('--limit', type=int, default=500)
    p_lu_daban_day.add_argument('--json', action='store_true')

    p_lu_canon = sub.add_parser('limit-up-build-canonical', help='Build canonical shortline fact tables for one trade date')
    p_lu_canon.add_argument('--data-dir', default=None)
    p_lu_canon.add_argument('--trade-date', required=True)
    p_lu_canon.add_argument('--no-wait', action='store_true')

    p_lu_canon_range = sub.add_parser('limit-up-build-canonical-range', help='Build canonical shortline fact tables over a date range')
    p_lu_canon_range.add_argument('--data-dir', default=None)
    p_lu_canon_range.add_argument('--start-date', required=True)
    p_lu_canon_range.add_argument('--end-date', required=True)
    p_lu_canon_range.add_argument('--no-wait', action='store_true')

    p_lu_research_update = sub.add_parser('limit-up-update-research-pool', help='Update shortline lifecycle research pool for one trade date')
    p_lu_research_update.add_argument('--data-dir', default=None)
    p_lu_research_update.add_argument('--trade-date', required=True)
    p_lu_research_update.add_argument('--no-build-canonical', action='store_true')
    p_lu_research_update.add_argument('--no-wait', action='store_true')

    p_lu_research_update_range = sub.add_parser('limit-up-update-research-pool-range', help='Update shortline research-pool membership over a date range')
    p_lu_research_update_range.add_argument('--data-dir', default=None)
    p_lu_research_update_range.add_argument('--start-date', required=True)
    p_lu_research_update_range.add_argument('--end-date', required=True)
    p_lu_research_update_range.add_argument('--no-wait', action='store_true')

    p_lu_research_eval = sub.add_parser('limit-up-evaluate-research-pool', help='Evaluate research-pool stocks with a daily lifecycle/trend model')
    p_lu_research_eval.add_argument('--data-dir', default=None)
    p_lu_research_eval.add_argument('--trade-date', required=True)
    p_lu_research_eval.add_argument('--lookback', type=int, default=120)
    p_lu_research_eval.add_argument('--model-name', default='trend_lifecycle_v1')
    p_lu_research_eval.add_argument('--model-version', default='v4.9.1')
    p_lu_research_eval.add_argument('--no-wait', action='store_true')

    p_lu_research_pool = sub.add_parser('limit-up-research-pool', help='List shortline research pool')
    p_lu_research_pool.add_argument('--stage', default=None)
    p_lu_research_pool.add_argument('--status', default=None)
    p_lu_research_pool.add_argument('--action-bias', default=None)
    p_lu_research_pool.add_argument('--focus-level', default=None, choices=['priority','normal','review','low','excluded','blocked'])
    p_lu_research_pool.add_argument('--trade-date', default=None, help='Join latest model snapshot up to this date')
    p_lu_research_pool.add_argument('--active-only', action='store_true')
    p_lu_research_pool.add_argument('--limit', type=int, default=200)
    p_lu_research_pool.add_argument('--json', action='store_true')

    p_lu_research_stock = sub.add_parser('limit-up-research-stock', help='Show one stock lifecycle research detail')
    p_lu_research_stock.add_argument('--symbol', required=True)
    p_lu_research_stock.add_argument('--event-limit', type=int, default=100)
    p_lu_research_stock.add_argument('--json', action='store_true')

    p_lu_mark_research = sub.add_parser('limit-up-mark-research', help='Manually mark a research pool stock')
    p_lu_mark_research.add_argument('--data-dir', default=None)
    p_lu_mark_research.add_argument('--symbol', required=True)
    p_lu_mark_research.add_argument('--status', default=None)
    p_lu_mark_research.add_argument('--stage', default=None)
    p_lu_mark_research.add_argument('--reason', default='')
    p_lu_mark_research.add_argument('--action-bias', default=None)
    p_lu_mark_research.add_argument('--focus-level', default=None, choices=['priority','normal','review','low','excluded','blocked'])
    p_lu_mark_research.add_argument('--manual-tags', default=None)
    p_lu_mark_research.add_argument('--manual-note', default=None)

    p_lu_promote = sub.add_parser('limit-up-promote-observe', help='Promote a research pool stock into observe watch pool')
    p_lu_promote.add_argument('--data-dir', default=None)
    p_lu_promote.add_argument('--symbol', required=True)
    p_lu_promote.add_argument('--reason', default='')
    p_lu_promote.add_argument('--watch-level', default='shortline')
    p_lu_promote.add_argument('--watch-name', default='短线观察')


    p_lu_strategy_signal = sub.add_parser('limit-up-strategy-signal', help='Build strategy signal, e.g. 1to2_v1')
    p_lu_strategy_signal.add_argument('--data-dir', default=None)
    p_lu_strategy_signal.add_argument('--strategy', '--strategy-name', dest='strategy_name', default='1to2_v1')
    p_lu_strategy_signal.add_argument('--trade-date', required=True)
    p_lu_strategy_signal.add_argument('--min-score', type=float, default=None)
    p_lu_strategy_signal.add_argument('--config', '--config-path', dest='config_path', default=None)
    p_lu_strategy_signal.add_argument('--param', action='append', default=[], help='Override strategy config, e.g. thresholds.candidate=70')
    p_lu_strategy_signal.add_argument('--no-build-canonical', action='store_true')
    p_lu_strategy_signal.add_argument('--no-wait', action='store_true')

    p_lu_strategy_signals = sub.add_parser('limit-up-strategy-signals', help='List strategy signals')
    p_lu_strategy_signals.add_argument('--strategy', '--strategy-name', dest='strategy_name', default='1to2_v1')
    p_lu_strategy_signals.add_argument('--trade-date', default=None)
    p_lu_strategy_signals.add_argument('--min-score', type=float, default=None)
    p_lu_strategy_signals.add_argument('--signal-level', default=None)
    p_lu_strategy_signals.add_argument('--limit', type=int, default=200)
    p_lu_strategy_signals.add_argument('--json', action='store_true')

    p_lu_strategy_bt = sub.add_parser('limit-up-strategy-backtest', help='Backtest a shortline strategy')
    p_lu_strategy_bt.add_argument('--data-dir', default=None)
    p_lu_strategy_bt.add_argument('--strategy', '--strategy-name', dest='strategy_name', default='1to2_v1')
    p_lu_strategy_bt.add_argument('--start-date', required=True)
    p_lu_strategy_bt.add_argument('--end-date', required=True)
    p_lu_strategy_bt.add_argument('--min-score', type=float, default=None)
    p_lu_strategy_bt.add_argument('--config', '--config-path', dest='config_path', default=None)
    p_lu_strategy_bt.add_argument('--param', action='append', default=[], help='Override strategy config, e.g. filters.max_open_times=2')
    p_lu_strategy_bt.add_argument('--no-rebuild-signals', action='store_true')
    p_lu_strategy_bt.add_argument('--no-wait', action='store_true')

    p_lu_strategy_runs = sub.add_parser('limit-up-strategy-backtest-runs', help='List strategy backtest runs')
    p_lu_strategy_runs.add_argument('--strategy', '--strategy-name', dest='strategy_name', default=None)
    p_lu_strategy_runs.add_argument('--limit', type=int, default=20)
    p_lu_strategy_runs.add_argument('--json', action='store_true')

    p_lu_strategy_show = sub.add_parser('limit-up-strategy-backtest-show', help='Show one strategy backtest run')
    p_lu_strategy_show.add_argument('--run-id', required=True)
    p_lu_strategy_show.add_argument('--limit', type=int, default=200)
    p_lu_strategy_show.add_argument('--json', action='store_true')

    p_lu_strategy_opt = sub.add_parser('limit-up-strategy-optimize', help='Scan strategy parameters and rank backtest results')
    p_lu_strategy_opt.add_argument('--data-dir', default=None)
    p_lu_strategy_opt.add_argument('--strategy', '--strategy-name', dest='strategy_name', default='1to2_v1')
    p_lu_strategy_opt.add_argument('--start-date', required=True)
    p_lu_strategy_opt.add_argument('--end-date', required=True)
    p_lu_strategy_opt.add_argument('--config', '--config-path', dest='config_path', default=None)
    p_lu_strategy_opt.add_argument('--param', action='append', default=[], help='Base override, e.g. execution.fee_rate=0.0005')
    p_lu_strategy_opt.add_argument('--grid-param', action='append', default=[], help='Grid override, e.g. thresholds.candidate=60,65,70')
    p_lu_strategy_opt.add_argument('--sort-by', default='total_return_pct')
    p_lu_strategy_opt.add_argument('--top-n', type=int, default=20)
    p_lu_strategy_opt.add_argument('--no-rebuild-signals', action='store_true')
    p_lu_strategy_opt.add_argument('--no-wait', action='store_true')
    p_lu_strategy_opt.add_argument('--json', action='store_true')


    p_mb_init = sub.add_parser('multibagger-init', help='Initialize multibagger research DB')
    p_mb_init.add_argument('--data-dir', default=None)

    p_mb_scan = sub.add_parser('multibagger-scan', help='Run multibagger scan on local parquet universe')
    p_mb_scan.add_argument('--data-dir', default=None)
    p_mb_scan.add_argument('--symbols', default=None)
    p_mb_scan.add_argument('--start-date', default=None)
    p_mb_scan.add_argument('--end-date', default=None)
    p_mb_scan.add_argument('--min-gain', type=float, default=10.0)
    p_mb_scan.add_argument('--min-bars', type=int, default=200)
    p_mb_scan.add_argument('--min-hold-bars', type=int, default=60)
    p_mb_scan.add_argument('--min-avg-amount', type=float, default=0.0)
    p_mb_scan.add_argument('--max-start-price', type=float, default=None)
    p_mb_scan.add_argument('--min-latest-close', type=float, default=None)
    p_mb_scan.add_argument('--max-latest-from-peak-drop-pct', type=float, default=None)
    p_mb_scan.add_argument('--min-gain-to-latest', type=float, default=None)
    p_mb_scan.add_argument('--event-log', default=None)

    p_mb_runs = sub.add_parser('multibagger-runs', help='List research scan runs')
    p_mb_runs.add_argument('--data-dir', default=None)
    p_mb_runs.add_argument('--json', action='store_true')

    p_mb_results = sub.add_parser('multibagger-results', help='Show one scan run results')
    p_mb_results.add_argument('--data-dir', default=None)
    p_mb_results.add_argument('--run-id', required=True)
    p_mb_results.add_argument('--limit', type=int, default=100)
    p_mb_results.add_argument('--json', action='store_true')

    p_mb_events = sub.add_parser('multibagger-events', help='Show one scan run event log')
    p_mb_events.add_argument('--data-dir', default=None)
    p_mb_events.add_argument('--run-id', required=True)
    p_mb_events.add_argument('--limit', type=int, default=200)
    p_mb_events.add_argument('--json', action='store_true')

    p_mb_schema = sub.add_parser('multibagger-export-schema', help='Export multibagger schema docs')
    p_mb_schema.add_argument('--data-dir', default=None)

    p_cg_init = sub.add_parser('company-graph-init', help='Initialize company graph runtime dirs')
    p_cg_init.add_argument('--data-dir', default=None)

    p_cg_basic = sub.add_parser('company-graph-sync-company-basics', help='Sync company basic/company tables')
    p_cg_basic.add_argument('--data-dir', default=None)
    p_cg_basic.add_argument('--no-wait', action='store_true')

    p_cg_prod = sub.add_parser('company-graph-sync-products', help='Sync company-product edges from fina_mainbz')
    p_cg_prod.add_argument('--data-dir', default=None)
    p_cg_prod.add_argument('--symbols', required=True)
    p_cg_prod.add_argument('--start-date', default=None)
    p_cg_prod.add_argument('--end-date', default=None)
    p_cg_prod.add_argument('--period', default=None)
    p_cg_prod.add_argument('--use-vip', action='store_true')
    p_cg_prod.add_argument('--no-wait', action='store_true')

    p_cg_ind = sub.add_parser('company-graph-sync-industries', help='Sync industry nodes and company-industry edges')
    p_cg_ind.add_argument('--data-dir', default=None)
    p_cg_ind.add_argument('--src', default='SW2021')
    p_cg_ind.add_argument('--symbols', default=None)
    p_cg_ind.add_argument('--is-new', default='Y')
    p_cg_ind.add_argument('--no-wait', action='store_true')

    p_cg_theme = sub.add_parser('company-graph-sync-themes', help='Sync theme nodes and company-theme edges')
    p_cg_theme.add_argument('--data-dir', default=None)
    p_cg_theme.add_argument('--provider', default='ths', choices=['ths','dc'])
    p_cg_theme.add_argument('--symbols', default=None)
    p_cg_theme.add_argument('--no-wait', action='store_true')

    p_cg_anns = sub.add_parser('company-graph-sync-anns', help='Sync announcement manifest for company graph')
    p_cg_anns.add_argument('--data-dir', default=None)
    p_cg_anns.add_argument('--provider', default='cninfo', choices=['cninfo','tushare'])
    p_cg_anns.add_argument('--symbols', default=None)
    p_cg_anns.add_argument('--start-date', default=None)
    p_cg_anns.add_argument('--end-date', default=None)
    p_cg_anns.add_argument('--ann-date', default=None)
    p_cg_anns.add_argument('--download-pdf', action='store_true', help='Download announcement PDF files after syncing index metadata')
    p_cg_anns.add_argument('--overwrite-pdf', action='store_true', help='Overwrite existing announcement PDF files')
    p_cg_anns.add_argument('--no-wait', action='store_true')
    p_cg_company = sub.add_parser('company-graph-company', help='Show one company graph profile')
    p_cg_company.add_argument('--data-dir', default=None)
    p_cg_company.add_argument('--symbol', required=True)

    p_cg_theme_search = sub.add_parser('company-graph-theme-search', help='Find companies by theme')
    p_cg_theme_search.add_argument('--data-dir', default=None)
    p_cg_theme_search.add_argument('--theme-code', default=None)
    p_cg_theme_search.add_argument('--theme-name', default=None)
    p_cg_theme_search.add_argument('--theme-type', default=None, choices=['concept', 'event', 'industry', 'region', 'index', 'style', 'market', 'other'])
    p_cg_theme_search.add_argument('--limit', type=int, default=100)
    p_cg_theme_search.add_argument('--json', action='store_true')

    p_cg_schema = sub.add_parser('company-graph-export-schema', help='Export company graph schema docs')
    p_cg_schema.add_argument('--data-dir', default=None)
    sub.add_parser('observe-gui', help='Launch desktop observe workbench (remote mode)')
    return parser


def run_server(args, cfg):
    raise SystemExit('server-run has moved. Use: trade-view-server run --config <settings.yaml> --host 127.0.0.1 --port 8718')

def run_server_health(cfg):
    _json_print(_client(cfg).health())




def _wait_for_job(cfg, job_id: str, poll_interval: float = 1.0):
    import time
    c = _client(cfg)
    last_status = None
    while True:
        data = c.get_job(job_id)
        status = str(data.get('status') or '')
        if status != last_status or status in {'running', 'queued'}:
            cur = data.get('progress_current', 0) or 0
            total = data.get('progress_total', 0) or 0
            current_item = data.get('current_item') or ''
            msg = data.get('message') or ''
            print(f"[job={job_id}] status={status} progress={cur}/{total} current={current_item} success={data.get('success_count',0)} failed={data.get('failed_count',0)} skipped={data.get('skipped_count',0)} message={msg}")
            last_status = status
        if status not in {'queued', 'running'}:
            return data
        time.sleep(poll_interval)


def _submit_and_wait(cfg, submit_result: dict, no_wait: bool = False):
    job = (submit_result or {}).get('job') or {}
    job_id = job.get('job_id')
    if not job_id:
        return submit_result
    if no_wait:
        print(f"Submitted job -> {job_id}")
        return {'job': job}
    data = _wait_for_job(cfg, job_id)
    result = data.get('result_json')
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except Exception:
            pass
    return {'job': job, 'job_status': data, 'result': result or {}}


def run_job_show(args, cfg):
    _json_print(_client(cfg).get_job(args.job_id))


def run_job_items(args, cfg):
    data = _client(cfg).get_job_items(args.job_id, limit=args.limit)
    df = _df(data.get('items'))
    if df.empty:
        print('No job items.')
        return
    print(df.to_string(index=False))

def run_sync_list(args, cfg):
    data = _client(cfg).sync_list(provider=args.provider, token=args.token)
    df = _df(data.get('head'))
    if not df.empty:
        print(df.to_string(index=False))
    print(f"\nSaved stock universe: {data.get('rows', 0)} rows -> {data.get('path')}")


def run_sync_daily(args, cfg):
    submit = _client(cfg).sync_daily(provider=args.provider, token=args.token, mode=args.mode, start=args.start, end=args.end, workers=args.workers, limit=args.limit, refresh_list=args.refresh_list, req_interval=args.req_interval)
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    result = data.get('result') or {}
    df = _df(result.get('rows'))
    if not df.empty:
        print(df.head(20).to_string(index=False))
    summary = result.get('summary', {})
    if summary:
        print(f"\nSummary: success={summary.get('success', 0)}, failed={summary.get('failed', 0)}, skipped={summary.get('skipped', 0)}")


def run_validate_daily(cfg):
    data = _client(cfg).validate_daily()
    df = _df(data.get('rows'))
    if not df.empty:
        print(df.head(20).to_string(index=False))
    print(f"\nLocal parquet files checked: {data.get('count', 0)}")


def run_market_profile(args, cfg):
    data = _client(cfg).market_profile(date=args.date, limit=args.limit, skip_plots=args.skip_plots)
    _json_print(data.get('profile'))
    print(f"\nSaved market profile -> {data.get('json_path')}")
    for name, path in (data.get('plots') or {}).items():
        print(f"Saved {name} -> {path}")


def run_observe_init(args, cfg):
    data = _client(cfg).observe_init(sync_stock_master=args.sync_stock_master)
    print(f"Observe DB ready -> {data.get('observe_db_path')}")


def run_observe_import(args, cfg):
    c = _client(cfg)
    topic_id = None
    if args.topic:
        topic_id = c.create_topic(args.topic).get('topic_id')
    data = c.import_batch(file=args.file, batch_name=args.batch_name, topic_id=topic_id)
    _json_print(data.get('batch'))
    items = _df(c.list_batch_items(data.get('batch_id')).get('items'))
    if not items.empty:
        print(items.head(20).to_string(index=False))


def run_observe_plan_create(args, cfg):
    data = _client(cfg).create_plan(args.file)
    _json_print(data.get('plan'))


def run_observe_plan_list(args, cfg):
    df = _df(_client(cfg).list_plans(symbol=args.symbol, status=args.status, plan_type=args.plan_type, active_only=bool(args.active_only)).get('items'))
    if df.empty:
        print('No watch plans.')
        return
    out_df = df.copy()
    for c in ['created_at', 'updated_at', 'last_eval_at']:
        if c in out_df.columns:
            out_df[c] = pd.to_datetime(out_df[c], errors='coerce').dt.strftime('%Y-%m-%d %H:%M:%S')
    if args.json:
        print(out_df.to_json(orient='records', force_ascii=False, indent=2))
        return
    show_cols = [c for c in ['id', 'symbol', 'name', 'plan_name', 'plan_type', 'status', 'priority', 'topic_name', 'last_state', 'current_level', 'current_score', 'last_eval_at', 'thesis'] if c in out_df.columns]
    print(out_df[show_cols].to_string(index=False))
    print(f"\nRows: {len(out_df)}")


def run_observe_plan_show(args, cfg):
    if not args.plan_id and not args.symbol:
        raise SystemExit('Please pass --plan-id or --symbol')
    plan = _client(cfg).show_plan(plan_id=args.plan_id, symbol=args.symbol)
    if not plan:
        print('Plan not found.')
        return
    _json_print(plan)


def run_observe_scan_plans(args, cfg):
    if not args.symbol and not args.all_active:
        raise SystemExit('Please pass --symbol or --all-active')
    submit = _client(cfg).scan_plans(symbol=args.symbol, all_active=bool(args.all_active), date=args.date)
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    result = data.get('result') or {}
    if args.no_wait:
        return
    payload = result.get('summary', {})
    items = _df(result.get('items'))
    if args.json:
        payload['items'] = items.to_dict(orient='records') if not items.empty else []
        _json_print(payload)
        return
    _json_print(payload)
    if not items.empty:
        print(items.head(100).to_string(index=False))


def run_observe_query_alerts(args, cfg):
    data = _client(cfg).query_alerts(symbol=args.symbol, all_active=bool(args.all_active), latest=bool(args.latest), limit=args.limit)
    df = _df(data.get('items'))
    if df.empty:
        print('No watch plan alerts.')
        return
    out_df = df.copy()
    for c in ['alert_time', 'alert_date', 'created_at']:
        if c in out_df.columns:
            out_df[c] = pd.to_datetime(out_df[c], errors='coerce').dt.strftime('%Y-%m-%d %H:%M:%S')
    if args.export:
        export_path = Path(args.export)
        export_path.parent.mkdir(parents=True, exist_ok=True)
        if export_path.suffix.lower() == '.json':
            export_path.write_text(out_df.to_json(orient='records', force_ascii=False, indent=2), encoding='utf-8')
        else:
            out_df.to_csv(export_path, index=False, encoding='utf-8-sig')
        print(f'Exported -> {export_path}')
    if args.json:
        print(out_df.to_json(orient='records', force_ascii=False, indent=2))
        return
    show_cols = [c for c in ['symbol', 'name', 'alert_time', 'plan_name', 'plan_type', 'alert_type', 'alert_label', 'level', 'score', 'title', 'summary'] if c in out_df.columns]
    print(out_df[show_cols].to_string(index=False))
    print(f"\nRows: {len(out_df)}")


def run_observe_scan_events(args, cfg):
    submit = _client(cfg).scan_events(symbol=args.symbol, all_watch=bool(args.all_watch), force=bool(args.force), start=args.start, end=args.end, recent_days=args.recent_days, warmup_days=args.warmup_days)
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    result = data.get('result') or {}
    for item in result.get('items', []):
        print(f"{item.get('symbol')}: {item.get('meta') or item.get('message')}")


def run_observe_scan_narrative(args, cfg):
    submit = _client(cfg).scan_narrative_candidates(symbol=args.symbol, all_watch=bool(args.all_watch), force=bool(args.force), start=args.start, end=args.end, recent_days=args.recent_days, warmup_days=args.warmup_days)
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    result = data.get('result') or {}
    if args.no_wait:
        return
    _json_print(result.get('summary', {}))
    df = _df(result.get('items'))
    if not df.empty:
        print(df.head(50).to_string(index=False))


def run_observe_analyze_narrative(args, cfg):
    submit = _client(cfg).analyze_narrative(symbol=args.symbol, all_watch=bool(args.all_watch), force=bool(args.force), provider=args.provider, start=args.start, end=args.end, recent_days=args.recent_days, warmup_days=args.warmup_days)
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    result = data.get('result') or {}
    if args.no_wait:
        return
    _json_print(result.get('summary', {}))
    df = _df(result.get('items'))
    if not df.empty:
        print(df.head(50).to_string(index=False))


def run_observe_query_events(args, cfg):
    data = _client(cfg).query_events(symbol=args.symbol, all_watch=bool(args.all_watch), include_archived=bool(args.include_archived), level=args.level, event_type=args.event_types, start=args.start, end=args.end, latest_per_symbol=bool(args.latest_per_symbol), limit=args.limit)
    df = _df(data.get('items'))
    if df.empty:
        print('No matching events.')
        return
    out_df = df.copy()
    for col in ['event_date', 'window_start', 'window_end']:
        if col in out_df.columns:
            out_df[col] = pd.to_datetime(out_df[col], errors='coerce').dt.strftime('%Y-%m-%d')
    if args.export:
        export_path = Path(args.export)
        export_path.parent.mkdir(parents=True, exist_ok=True)
        if export_path.suffix.lower() == '.json':
            export_path.write_text(out_df.to_json(orient='records', force_ascii=False, indent=2), encoding='utf-8')
        else:
            out_df.to_csv(export_path, index=False, encoding='utf-8-sig')
        print(f'Exported -> {export_path}')
    if args.json:
        print(out_df.to_json(orient='records', force_ascii=False, indent=2))
        return
    show_cols = [c for c in ['symbol', 'name', 'event_date', 'event_level', 'event_type', 'event_label', 'direction', 'phase', 'strength', 'confidence', 'summary'] if c in out_df.columns]
    print(out_df[show_cols].to_string(index=False))
    print(f"\nRows: {len(out_df)}")


def run_observe_analyze_action(args, cfg):
    submit = _client(cfg).analyze_action(symbol=args.symbol, all_watch=bool(args.all_watch), force=bool(args.force), provider=args.provider, start=args.start, end=args.end, recent_days=args.recent_days, warmup_days=args.warmup_days)
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    result = data.get('result') or {}
    if args.no_wait:
        return
    _json_print(result.get('summary', {}))
    df = _df(result.get('items'))
    if not df.empty:
        print(df.head(50).to_string(index=False))


def run_observe_query_action(args, cfg):
    data = _client(cfg).query_actions(symbol=args.symbol, all_watch=bool(args.all_watch), include_archived=bool(args.include_archived), action=args.actions, start=args.start, end=args.end, limit=args.limit)
    df = _df(data.get('items'))
    if df.empty:
        print('No matching action recommendations.')
        return
    out_df = df.copy()
    if 'event_date' in out_df.columns:
        out_df['event_date'] = pd.to_datetime(out_df['event_date'], errors='coerce').dt.strftime('%Y-%m-%d')
    if args.export:
        export_path = Path(args.export)
        export_path.parent.mkdir(parents=True, exist_ok=True)
        if export_path.suffix.lower() == '.json':
            export_path.write_text(out_df.to_json(orient='records', force_ascii=False, indent=2), encoding='utf-8')
        else:
            out_df.to_csv(export_path, index=False, encoding='utf-8-sig')
        print(f'Exported -> {export_path}')
    if args.json:
        print(out_df.to_json(orient='records', force_ascii=False, indent=2))
        return
    show_cols = [c for c in ['symbol', 'name', 'event_date', 'action', 'action_label', 'confidence', 'strength', 'title', 'summary', 'position_mode', 'source_provider', 'source_model'] if c in out_df.columns]
    print(out_df[show_cols].to_string(index=False))
    print(f"\nRows: {len(out_df)}")


def run_observe_gui(args, cfg) -> int:
    from trade_view.observe.gui import run_observe_gui as _run
    return _run(args.config)




def _parse_stocklang_symbols(value: str | None):
    if not value:
        return None
    return [s.strip().zfill(6) for s in value.split(',') if s.strip()]


def _warn_client_data_dir_ignored(args) -> None:
    if getattr(args, 'data_dir', None):
        print('[warning] --data-dir is ignored by trade-view-cli. The server owns data_dir; change it in server settings.yaml and restart trade-view-server.')


def run_stocklang_init(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_init()
    print(f"Initialized stocklang on server -> {data.get('data_dir')}")


def run_stocklang_build_features(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_build_features(symbols=_parse_stocklang_symbols(args.symbols), min_history=int(args.min_history), workers=int(args.workers or 0), show_progress=not bool(args.no_progress))
    print(f"Built feature snapshot rows={data.get('rows', 0)}")


def run_stocklang_build_segments(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_build_segments(symbols=_parse_stocklang_symbols(args.symbols), min_history=int(args.min_history), workers=int(args.workers or 0), show_progress=not bool(args.no_progress))
    print(f"Built segments rows={data.get('rows', 0)}")


def run_stocklang_build_signals(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_build_signals(symbols=_parse_stocklang_symbols(args.symbols), as_of_date=args.as_of_date)
    print(f"Built strategy signals rows={data.get('rows', 0)}")


def run_stocklang_build_profiles(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_build_profiles(symbols=_parse_stocklang_symbols(args.symbols), as_of_date=args.as_of_date)
    print(f"Built language profiles rows={data.get('rows', 0)}")


def run_stocklang_export_schema(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_export_schema()
    print(f"Exported schema -> {data.get('schema_dir')}")


def run_stocklang_query(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_query(text=args.text, as_of_date=args.as_of_date, limit=int(args.limit))
    df = _df(data.get('items'))
    if args.json:
        print(df.to_json(orient='records', force_ascii=False, date_format='iso', indent=2))
    elif df.empty:
        print('No result.')
    else:
        out = df.copy()
        if 'matched_reasons' in out.columns:
            out['matched_reasons'] = out['matched_reasons'].apply(lambda x: '；'.join(x) if isinstance(x, list) else str(x))
        print(out.to_string(index=False, max_colwidth=80))


def run_stocklang_stock(args, cfg):
    _warn_client_data_dir_ignored(args)
    _json_print(_client(cfg).stocklang_stock_profile(args.symbol, as_of_date=args.as_of_date))


def run_stocklang_explain_stock(args, cfg):
    _warn_client_data_dir_ignored(args)
    _json_print(_client(cfg).stocklang_explain_stock(symbol=args.symbol, question=args.question, as_of_date=args.as_of_date))


def run_stocklang_ask(args, cfg):
    run_stocklang_explain_stock(args, cfg)


def run_stocklang_eval_strategy(args, cfg):
    _warn_client_data_dir_ignored(args)
    _json_print(_client(cfg).stocklang_eval_strategy(symbol=args.symbol, strategy_name=args.strategy_name, as_of_date=args.as_of_date))


def run_stocklang_screen_strategy(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_screen_strategy(strategy_name=args.strategy_name, as_of_date=args.as_of_date, limit=int(args.limit))
    _json_print(data.get('items', []))


def run_stocklang_readonly_sql(args, cfg):
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).stocklang_sql(args.sql)
    _json_print(data.get('items', []))



def _parse_strategy_value_cli(text: str):
    low = str(text).strip().lower()
    if low in {'true', 'yes', 'y', '1'}:
        return True
    if low in {'false', 'no', 'n', '0'}:
        return False
    if low in {'none', 'null', ''}:
        return None
    try:
        if all(ch in '+-0123456789' for ch in low) and any(ch.isdigit() for ch in low):
            return int(low)
        return float(low)
    except Exception:
        return text


def _set_nested_cli(target: dict, dotted_key: str, value):
    cur = target
    parts = str(dotted_key).split('.')
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


def _parse_param_overrides(items: list[str] | None) -> dict:
    out: dict = {}
    for item in items or []:
        if '=' not in item:
            raise SystemExit(f'--param expects key=value, got: {item}')
        k, v = item.split('=', 1)
        _set_nested_cli(out, k.strip(), _parse_strategy_value_cli(v.strip()))
    return out


def _parse_grid_params(items: list[str] | None) -> dict:
    out: dict = {}
    for item in items or []:
        if '=' not in item:
            raise SystemExit(f'--grid-param expects key=v1,v2,..., got: {item}')
        k, v = item.split('=', 1)
        vals = [_parse_strategy_value_cli(x.strip()) for x in v.split(',')]
        out[k.strip()] = vals
    return out

def _subsystem_payload(args, **extra):
    payload = dict(extra)
    data_dir = getattr(args, 'data_dir', None)
    if data_dir:
        payload['data_dir'] = data_dir
    return payload


def _print_job_result(data: dict, no_wait: bool = False) -> dict:
    result = data.get('result') or {}
    if not no_wait:
        _json_print(result)
    return result


def run_company_graph_init(args, cfg) -> None:
    data = _client(cfg).company_graph_init(**_subsystem_payload(args))
    print(f"company_graph ready -> {data.get('duckdb_path')}")


def run_company_graph_sync_company_basics(args, cfg) -> None:
    submit = _client(cfg).company_graph_sync_company_basics_submit(**_subsystem_payload(args))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_company_graph_sync_products(args, cfg) -> None:
    submit = _client(cfg).company_graph_sync_products_submit(**_subsystem_payload(
        args,
        symbols=_parse_symbols(args.symbols),
        start_date=args.start_date,
        end_date=args.end_date,
        period=args.period,
        use_vip=bool(args.use_vip),
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_company_graph_sync_industries(args, cfg) -> None:
    submit = _client(cfg).company_graph_sync_industries_submit(**_subsystem_payload(
        args,
        src=args.src,
        symbols=_parse_symbols(args.symbols),
        is_new=args.is_new,
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_company_graph_sync_themes(args, cfg) -> None:
    submit = _client(cfg).company_graph_sync_themes_submit(**_subsystem_payload(
        args,
        provider=args.provider,
        symbols=_parse_symbols(args.symbols),
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_company_graph_sync_anns(args, cfg) -> None:
    submit = _client(cfg).company_graph_sync_anns_submit(**_subsystem_payload(
        args,
        provider=args.provider,
        symbols=_parse_symbols(args.symbols),
        start_date=args.start_date,
        end_date=args.end_date,
        ann_date=args.ann_date,
        download_pdf=bool(args.download_pdf),
        overwrite_pdf=bool(args.overwrite_pdf),
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))

def run_company_graph_company(args, cfg) -> None:
    _json_print(_client(cfg).company_graph_company(args.symbol))


def run_company_graph_theme_search(args, cfg) -> None:
    data = _client(cfg).company_graph_theme_search(theme_code=args.theme_code, theme_name=args.theme_name, theme_type=args.theme_type, limit=int(args.limit))
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_company_graph_export_schema(args, cfg) -> None:
    data = _client(cfg).company_graph_export_schema(**_subsystem_payload(args))
    print(f"exported company_graph schema -> {data.get('schema_dir')}")


def run_fundamentals_init(args, cfg) -> None:
    data = _client(cfg).fundamentals_init(**_subsystem_payload(args))
    print(f"fundamentals ready -> {data.get('duckdb_path')}")


def run_fundamentals_sync(args, cfg) -> None:
    submit = _client(cfg).fundamentals_sync_submit(
        args.table_name,
        **_subsystem_payload(args, symbols=_parse_symbols(args.symbols), start_date=args.start_date, end_date=args.end_date),
    )
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_fundamentals_sync_all(args, cfg) -> None:
    submit = _client(cfg).fundamentals_sync_all_submit(
        **_subsystem_payload(args, symbols=_parse_symbols(args.symbols), start_date=args.start_date, end_date=args.end_date),
    )
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_fundamentals_build_snapshot(args, cfg) -> None:
    submit = _client(cfg).fundamentals_build_snapshot_submit(
        **_subsystem_payload(args, symbols=_parse_symbols(args.symbols), as_of_date=args.as_of_date),
    )
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_fundamentals_stock(args, cfg) -> None:
    snap = _client(cfg).fundamentals_stock_snapshot(args.symbol, as_of_date=args.as_of_date)
    data = snap if bool(getattr(args, 'raw', False)) else _fundamentals_stock_brief(snap)
    if bool(getattr(args, 'text', False)):
        _print_fundamentals_text(data)
    else:
        _json_print(data)


def run_fundamentals_explain_stock(args, cfg) -> None:
    data = _client(cfg).fundamentals_explain_stock(
        **_subsystem_payload(
            args,
            symbol=args.symbol,
            question=args.question,
            as_of_date=args.as_of_date,
            include_snapshot=bool(getattr(args, 'with_snapshot', False) or getattr(args, 'raw_json', False)),
        )
    )
    if bool(getattr(args, 'text', False)):
        _print_fundamentals_text(data)
    else:
        _json_print(data)


def run_fundamentals_export_schema(args, cfg) -> None:
    data = _client(cfg).fundamentals_export_schema(**_subsystem_payload(args))
    print(f"exported fundamentals schema -> {data.get('schema_dir')}")


def run_knowledge_init(args, cfg) -> None:
    data = _client(cfg).knowledge_init(**_subsystem_payload(args))
    print(f"knowledge ready -> {data.get('duckdb_path')}")


def run_knowledge_sync(args, cfg) -> None:
    submit = _client(cfg).knowledge_sync_submit(
        args.source_type,
        **_subsystem_payload(
            args,
            symbols=_parse_symbols(args.symbols),
            start_date=args.start_date,
            end_date=args.end_date,
            trade_date=args.trade_date,
            ann_date=args.ann_date,
            src=args.src,
            report_type=args.report_type,
            inst_csname=args.inst_csname,
            ind_name=args.ind_name,
        ),
    )
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_knowledge_search(args, cfg) -> None:
    data = _client(cfg).knowledge_search(**_subsystem_payload(args, keyword=args.keyword, symbol=args.symbol, source_type=args.source_type, limit=args.limit))
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_knowledge_stock(args, cfg) -> None:
    data = _client(cfg).knowledge_stock_docs(args.symbol, source_type=args.source_type, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_knowledge_manifests(args, cfg) -> None:
    data = _client(cfg).knowledge_manifests(source_type=args.source_type, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_knowledge_export_schema(args, cfg) -> None:
    data = _client(cfg).knowledge_export_schema(**_subsystem_payload(args))
    print(f"exported knowledge schema -> {data.get('schema_dir')}")


def run_limit_up_init(args, cfg) -> None:
    data = _client(cfg).limit_up_init(**_subsystem_payload(args))
    print(f"limit-up ready -> {data.get('duckdb_path')}")


def run_limit_up_build_pool(args, cfg) -> None:
    submit = _client(cfg).limit_up_build_pool_submit(**_subsystem_payload(
        args,
        symbols=_parse_symbols(args.symbols),
        start_date=args.start_date,
        end_date=args.end_date,
        include_broken=args.include_broken,
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_build_next_day_labels(args, cfg) -> None:
    submit = _client(cfg).limit_up_build_labels_submit(**_subsystem_payload(
        args,
        symbols=_parse_symbols(args.symbols),
        start_date=args.start_date,
        end_date=args.end_date,
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_list_pool(args, cfg) -> None:
    data = _client(cfg).limit_up_list_pool(args.trade_date, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_limit_up_ladder(args, cfg) -> None:
    data = _client(cfg).limit_up_ladder(args.trade_date, group_by=args.group_by)
    print(data.get('text') or '(empty)')


def run_limit_up_status(args, cfg) -> None:
    _json_print(_client(cfg).limit_up_status())


def run_limit_up_export_schema(args, cfg) -> None:
    data = _client(cfg).limit_up_export_schema(**_subsystem_payload(args))
    print(f"exported limit-up schema -> {data.get('schema_dir')}")


def run_limit_up_decide(args, cfg) -> None:
    _json_print(_client(cfg).limit_up_decide(**_subsystem_payload(
        args,
        trade_date=args.trade_date,
        symbol=args.symbol,
        decision_status=args.status,
        decision_reason=args.reason,
        manual_score=args.manual_score,
        action_plan=args.action_plan,
    )))


def run_limit_up_note(args, cfg) -> None:
    _json_print(_client(cfg).limit_up_note(**_subsystem_payload(
        args,
        trade_date=args.trade_date,
        symbol=args.symbol,
        title=args.title,
        thesis=args.thesis,
        risk_points=args.risk_points,
        conclusion=args.conclusion,
        rating=args.rating,
        action_plan=args.action_plan,
    )))


def run_limit_up_eval_day(args, cfg) -> None:
    submit = _client(cfg).limit_up_eval_day_submit(**_subsystem_payload(args, trade_date=args.trade_date, positive_rule=args.positive_rule))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_review_summary(args, cfg) -> None:
    _json_print(_client(cfg).limit_up_review_summary(args.trade_date, positive_rule=args.positive_rule))


def run_limit_up_list_missed(args, cfg) -> None:
    data = _client(cfg).limit_up_list_missed(args.trade_date, positive_rule=args.positive_rule)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_limit_up_daily_run(args, cfg) -> None:
    submit = _client(cfg).limit_up_daily_run_submit(**_subsystem_payload(
        args,
        trade_date=args.trade_date,
        symbols=_parse_symbols(args.symbols),
        rebuild_window_days=args.rebuild_window_days,
        include_broken=bool(args.include_broken),
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_import_theme_csv(args, cfg) -> None:
    data = _client(cfg).limit_up_import_theme_csv(**_subsystem_payload(args, csv_path=args.csv))
    print(f"imported theme mapping: {data.get('rows', 0)} rows")


def run_limit_up_list_themes(args, cfg) -> None:
    data = _client(cfg).limit_up_list_themes(trade_date=args.trade_date, theme_name=args.theme_name, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def _parse_csv_list(value: str | None):
    if not value:
        return None
    if value in {'core', 'all'}:
        return value
    return [x.strip() for x in str(value).replace('，', ',').split(',') if x.strip()]


def run_limit_up_sync_daban(args, cfg) -> None:
    submit = _client(cfg).limit_up_daban_sync_day_submit(**_subsystem_payload(
        args,
        trade_date=args.trade_date,
        apis=_parse_csv_list(args.apis),
        ths_limit_types=_parse_csv_list(args.ths_limit_types),
        sleep_sec=args.sleep_sec,
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_sync_daban_range(args, cfg) -> None:
    submit = _client(cfg).limit_up_daban_sync_range_submit(**_subsystem_payload(
        args,
        start_date=args.start_date,
        end_date=args.end_date,
        apis=_parse_csv_list(args.apis),
        ths_limit_types=_parse_csv_list(args.ths_limit_types),
        sleep_sec=args.sleep_sec,
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_daban_day(args, cfg) -> None:
    data = _client(cfg).limit_up_daban_day(args.trade_date, limit=args.limit)
    if args.json:
        _json_print(data)
        return
    print(f"trade_date: {data.get('trade_date')}  highest_step: {data.get('highest_step')}")
    for key in ['limit_step', 'limit_cpt_list', 'limit_list_ths', 'limit_list_d', 'top_list']:
        df = _df(data.get(key))
        print(f"\n## {key} ({len(df)})")
        if df.empty:
            print('(empty)')
        else:
            cols = [c for c in ['trade_date','ts_code','symbol','name','nums','limit_type','tag','status','lu_desc','up_nums','cons_nums','hot_rank','pct_chg','net_amount','reason'] if c in df.columns]
            print(df[cols].head(args.limit).to_string(index=False))




def run_limit_up_build_canonical(args, cfg) -> None:
    submit = _client(cfg).limit_up_build_canonical_day_submit(**_subsystem_payload(args, trade_date=args.trade_date))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_build_canonical_range(args, cfg) -> None:
    submit = _client(cfg).limit_up_build_canonical_range_submit(**_subsystem_payload(args, start_date=args.start_date, end_date=args.end_date))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_update_research_pool(args, cfg) -> None:
    submit = _client(cfg).limit_up_update_research_pool_day_submit(**_subsystem_payload(
        args,
        trade_date=args.trade_date,
        build_canonical_if_missing=not bool(args.no_build_canonical),
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_update_research_pool_range(args, cfg) -> None:
    submit = _client(cfg).limit_up_update_research_pool_range_submit(**_subsystem_payload(args, start_date=args.start_date, end_date=args.end_date))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_evaluate_research_pool(args, cfg) -> None:
    submit = _client(cfg).limit_up_evaluate_research_pool_day_submit(**_subsystem_payload(
        args,
        trade_date=args.trade_date,
        lookback=args.lookback,
        model_name=args.model_name,
        model_version=args.model_version,
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_research_pool(args, cfg) -> None:
    data = _client(cfg).limit_up_research_pool(stage=args.stage, status=args.status, action_bias=args.action_bias, focus_level=args.focus_level, trade_date=args.trade_date, active_only=args.active_only, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        cols = [c for c in ['symbol', 'name', 'focus_level', 'last_limit_date', 'limit_count_total', 'latest_board_count', 'recent_limit_count_20d', 'model_state', 'model_action_bias', 'model_score', 'latest_sector', 'latest_reason'] if c in df.columns]
        print(df[cols].to_string(index=False) if not df.empty else '(empty)')


def run_limit_up_research_stock(args, cfg) -> None:
    data = _client(cfg).limit_up_research_stock(args.symbol, event_limit=args.event_limit)
    if args.json:
        _json_print(data)
        return
    pool = data.get('pool') or {}
    print(json.dumps(pool, ensure_ascii=False, default=str, indent=2))
    events = _df(data.get('events'))
    if not events.empty:
        print('\n## events')
        cols = [c for c in ['trade_date', 'event_type', 'event_desc', 'source'] if c in events.columns]
        print(events[cols].head(args.event_limit).to_string(index=False))
    alerts = _df(data.get('alerts'))
    if not alerts.empty:
        print('\n## alerts')
        cols = [c for c in ['trade_date', 'alert_type', 'alert_level', 'message', 'is_active'] if c in alerts.columns]
        print(alerts[cols].head(args.event_limit).to_string(index=False))


def run_limit_up_mark_research(args, cfg) -> None:
    _json_print(_client(cfg).limit_up_mark_research(**_subsystem_payload(
        args,
        symbol=args.symbol,
        status=args.status,
        stage=args.stage,
        reason=args.reason,
        action_bias=args.action_bias,
        focus_level=args.focus_level,
        manual_tags=args.manual_tags,
        manual_note=args.manual_note,
    )))


def run_limit_up_promote_observe(args, cfg) -> None:
    _json_print(_client(cfg).limit_up_promote_observe(**_subsystem_payload(
        args,
        symbol=args.symbol,
        reason=args.reason,
        watch_level=args.watch_level,
        watch_name=args.watch_name,
    )))




def run_limit_up_strategy_signal(args, cfg) -> None:
    submit = _client(cfg).limit_up_strategy_signal_build_submit(**_subsystem_payload(
        args,
        strategy_name=args.strategy_name,
        trade_date=args.trade_date,
        min_score=args.min_score,
        build_canonical_if_missing=not bool(args.no_build_canonical),
        config_path=args.config_path,
        params=_parse_param_overrides(args.param),
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_strategy_signals(args, cfg) -> None:
    data = _client(cfg).limit_up_strategy_signals(strategy_name=args.strategy_name, trade_date=args.trade_date, min_score=args.min_score, signal_level=args.signal_level, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
        return
    cols = [c for c in ['trade_date', 'symbol', 'name', 'score_total', 'signal_level', 'action_bias', 'reason'] if c in df.columns]
    print(df[cols].to_string(index=False) if not df.empty else '(empty)')


def run_limit_up_strategy_backtest(args, cfg) -> None:
    submit = _client(cfg).limit_up_strategy_backtest_submit(**_subsystem_payload(
        args,
        strategy_name=args.strategy_name,
        start_date=args.start_date,
        end_date=args.end_date,
        min_score=args.min_score,
        rebuild_signals=not bool(args.no_rebuild_signals),
        config_path=args.config_path,
        params=_parse_param_overrides(args.param),
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    _print_job_result(data, bool(args.no_wait))


def run_limit_up_strategy_backtest_runs(args, cfg) -> None:
    data = _client(cfg).limit_up_strategy_backtest_runs(strategy_name=args.strategy_name, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
        return
    cols = [c for c in ['run_id', 'strategy_name', 'start_date', 'end_date', 'min_score', 'total_trades', 'win_rate', 'avg_return_pct', 'total_return_pct', 'max_drawdown_pct', 'hit_next_limit_up_rate', 'created_at'] if c in df.columns]
    print(df[cols].to_string(index=False) if not df.empty else '(empty)')


def run_limit_up_strategy_backtest_show(args, cfg) -> None:
    data = _client(cfg).limit_up_strategy_backtest_show(args.run_id, limit=args.limit)
    if args.json:
        _json_print(data)
        return
    print('## run')
    print(json.dumps(data.get('run') or {}, ensure_ascii=False, default=str, indent=2))
    trades = _df(data.get('trades'))
    if not trades.empty:
        print('\n## trades')
        cols = [c for c in ['signal_date', 'entry_date', 'symbol', 'name', 'score_total', 'signal_level', 'entry_price', 'exit_price', 'return_pct', 'max_drawdown_pct', 'max_profit_pct', 'label_next_limit_up', 'reason'] if c in trades.columns]
        print(trades[cols].head(args.limit).to_string(index=False))


def run_limit_up_strategy_optimize(args, cfg) -> None:
    submit = _client(cfg).limit_up_strategy_optimize_submit(**_subsystem_payload(
        args,
        strategy_name=args.strategy_name,
        start_date=args.start_date,
        end_date=args.end_date,
        config_path=args.config_path,
        params=_parse_param_overrides(args.param),
        param_grid=_parse_grid_params(args.grid_param),
        rebuild_signals=not bool(args.no_rebuild_signals),
        top_n=args.top_n,
        sort_by=args.sort_by,
    ))
    data = _submit_and_wait(cfg, submit, no_wait=bool(args.no_wait))
    result = _print_job_result(data, bool(args.no_wait))
    if args.json and not args.no_wait:
        return
    if not args.no_wait:
        df = _df(result.get('results'))
        if not df.empty:
            cols = [c for c in ['run_id', 'total_trades', 'win_rate', 'avg_return_pct', 'total_return_pct', 'max_drawdown_pct', 'hit_next_limit_up_rate', 'params_json'] if c in df.columns]
            print(df[cols].to_string(index=False))


def run_multibagger_init(args, cfg) -> None:
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).multibagger_init()
    print(f"multibagger ready -> {data.get('duckdb_path')}")


def run_multibagger_scan(args, cfg) -> None:
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).multibagger_scan(
        symbols=_parse_symbols(args.symbols),
        start_date=args.start_date,
        end_date=args.end_date,
        min_gain=args.min_gain,
        min_bars=args.min_bars,
        min_hold_bars=args.min_hold_bars,
        min_avg_amount=args.min_avg_amount,
        max_start_price=args.max_start_price,
        min_latest_close=args.min_latest_close,
        max_latest_from_peak_drop_pct=args.max_latest_from_peak_drop_pct,
        min_gain_to_latest=args.min_gain_to_latest,
        event_log=args.event_log,
    )
    print(f"multibagger scan done: run_id={data.get('run_id')} rows={data.get('rows', 0)}")


def run_multibagger_runs(args, cfg) -> None:
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).multibagger_runs()
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_multibagger_results(args, cfg) -> None:
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).multibagger_results(args.run_id, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_multibagger_events(args, cfg) -> None:
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).multibagger_events(args.run_id, limit=args.limit)
    df = _df(data.get('items'))
    if args.json:
        _json_print(df.to_dict(orient='records'))
    else:
        print(df.to_string(index=False) if not df.empty else '(empty)')


def run_multibagger_export_schema(args, cfg) -> None:
    _warn_client_data_dir_ignored(args)
    data = _client(cfg).multibagger_export_schema()
    print(f"exported multibagger schema -> {data.get('schema_dir')}")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == 'server-run':
        run_server(args, None)
        return
    cfg = load_config(args.config)
    if getattr(args, 'base_url', None):
        cfg.raw.setdefault('server', {})['base_url'] = args.base_url
    # CLI is a pure HTTP client.  It does not create runtime dirs or open DuckDB.

    if args.command == 'server-health':
        run_server_health(cfg)
    elif args.command == 'sync-list':
        run_sync_list(args, cfg)
    elif args.command == 'sync-daily':
        run_sync_daily(args, cfg)
    elif args.command == 'validate-daily':
        run_validate_daily(cfg)
    elif args.command == 'market-profile':
        run_market_profile(args, cfg)
    elif args.command == 'observe-init':
        run_observe_init(args, cfg)
    elif args.command == 'observe-import':
        run_observe_import(args, cfg)
    elif args.command == 'observe-plan-create':
        run_observe_plan_create(args, cfg)
    elif args.command == 'observe-plan-list':
        run_observe_plan_list(args, cfg)
    elif args.command == 'observe-plan-show':
        run_observe_plan_show(args, cfg)
    elif args.command == 'observe-scan-plans':
        run_observe_scan_plans(args, cfg)
    elif args.command == 'observe-query-alerts':
        run_observe_query_alerts(args, cfg)
    elif args.command == 'observe-scan-events':
        run_observe_scan_events(args, cfg)
    elif args.command == 'observe-scan-narrative':
        run_observe_scan_narrative(args, cfg)
    elif args.command == 'observe-analyze-narrative':
        run_observe_analyze_narrative(args, cfg)
    elif args.command == 'observe-query-events':
        run_observe_query_events(args, cfg)
    elif args.command == 'observe-analyze-action':
        run_observe_analyze_action(args, cfg)
    elif args.command == 'observe-query-action':
        run_observe_query_action(args, cfg)
    elif args.command == 'job-show':
        run_job_show(args, cfg)
    elif args.command == 'job-items':
        run_job_items(args, cfg)

    elif args.command == 'stocklang-init':
        run_stocklang_init(args, cfg)
    elif args.command == 'stocklang-build-features':
        run_stocklang_build_features(args, cfg)
    elif args.command == 'stocklang-build-segments':
        run_stocklang_build_segments(args, cfg)
    elif args.command == 'stocklang-build-signals':
        run_stocklang_build_signals(args, cfg)
    elif args.command == 'stocklang-build-profiles':
        run_stocklang_build_profiles(args, cfg)
    elif args.command == 'stocklang-export-schema':
        run_stocklang_export_schema(args, cfg)
    elif args.command == 'stocklang-query':
        run_stocklang_query(args, cfg)
    elif args.command == 'stocklang-stock':
        run_stocklang_stock(args, cfg)
    elif args.command == 'stocklang-explain-stock':
        run_stocklang_explain_stock(args, cfg)
    elif args.command == 'stocklang-ask':
        print('[deprecated] use: trade-view stocklang-explain-stock ...')
        run_stocklang_explain_stock(args, cfg)
    elif args.command == 'stocklang-eval-strategy':
        run_stocklang_eval_strategy(args, cfg)
    elif args.command == 'stocklang-screen-strategy':
        run_stocklang_screen_strategy(args, cfg)
    elif args.command == 'stocklang-readonly-sql':
        run_stocklang_readonly_sql(args, cfg)

    elif args.command == 'fundamentals-init':
        run_fundamentals_init(args, cfg)
    elif args.command == 'fundamentals-sync':
        run_fundamentals_sync(args, cfg)
    elif args.command == 'fundamentals-sync-all':
        run_fundamentals_sync_all(args, cfg)
    elif args.command == 'fundamentals-build-snapshot':
        run_fundamentals_build_snapshot(args, cfg)
    elif args.command == 'fundamentals-stock':
        run_fundamentals_stock(args, cfg)
    elif args.command == 'fundamentals-explain-stock':
        run_fundamentals_explain_stock(args, cfg)
    elif args.command == 'fundamentals-export-schema':
        run_fundamentals_export_schema(args, cfg)
    elif args.command == 'knowledge-init':
        run_knowledge_init(args, cfg)
    elif args.command == 'knowledge-sync':
        run_knowledge_sync(args, cfg)
    elif args.command == 'knowledge-search':
        run_knowledge_search(args, cfg)
    elif args.command == 'knowledge-stock':
        run_knowledge_stock(args, cfg)
    elif args.command == 'knowledge-manifests':
        run_knowledge_manifests(args, cfg)
    elif args.command == 'knowledge-export-schema':
        run_knowledge_export_schema(args, cfg)
    elif args.command == 'limit-up-init':
        run_limit_up_init(args, cfg)
    elif args.command == 'limit-up-build-pool':
        run_limit_up_build_pool(args, cfg)
    elif args.command == 'limit-up-build-next-day-labels':
        run_limit_up_build_next_day_labels(args, cfg)
    elif args.command == 'limit-up-daily-run':
        run_limit_up_daily_run(args, cfg)
    elif args.command == 'limit-up-list-pool':
        run_limit_up_list_pool(args, cfg)
    elif args.command == 'limit-up-ladder':
        run_limit_up_ladder(args, cfg)
    elif args.command == 'limit-up-status':
        run_limit_up_status(args, cfg)
    elif args.command == 'limit-up-export-schema':
        run_limit_up_export_schema(args, cfg)
    elif args.command == 'limit-up-decide':
        run_limit_up_decide(args, cfg)
    elif args.command == 'limit-up-note':
        run_limit_up_note(args, cfg)
    elif args.command == 'limit-up-eval-day':
        run_limit_up_eval_day(args, cfg)
    elif args.command == 'limit-up-review-summary':
        run_limit_up_review_summary(args, cfg)
    elif args.command == 'limit-up-list-missed':
        run_limit_up_list_missed(args, cfg)
    elif args.command == 'limit-up-import-theme-csv':
        run_limit_up_import_theme_csv(args, cfg)
    elif args.command == 'limit-up-list-themes':
        run_limit_up_list_themes(args, cfg)
    elif args.command == 'limit-up-sync-daban':
        run_limit_up_sync_daban(args, cfg)
    elif args.command == 'limit-up-sync-daban-range':
        run_limit_up_sync_daban_range(args, cfg)
    elif args.command == 'limit-up-daban-day':
        run_limit_up_daban_day(args, cfg)
    elif args.command == 'limit-up-build-canonical':
        run_limit_up_build_canonical(args, cfg)
    elif args.command == 'limit-up-build-canonical-range':
        run_limit_up_build_canonical_range(args, cfg)
    elif args.command == 'limit-up-update-research-pool':
        run_limit_up_update_research_pool(args, cfg)
    elif args.command == 'limit-up-update-research-pool-range':
        run_limit_up_update_research_pool_range(args, cfg)
    elif args.command == 'limit-up-evaluate-research-pool':
        run_limit_up_evaluate_research_pool(args, cfg)
    elif args.command == 'limit-up-research-pool':
        run_limit_up_research_pool(args, cfg)
    elif args.command == 'limit-up-research-stock':
        run_limit_up_research_stock(args, cfg)
    elif args.command == 'limit-up-mark-research':
        run_limit_up_mark_research(args, cfg)
    elif args.command == 'limit-up-promote-observe':
        run_limit_up_promote_observe(args, cfg)

    elif args.command == 'limit-up-strategy-signal':
        run_limit_up_strategy_signal(args, cfg)
    elif args.command == 'limit-up-strategy-signals':
        run_limit_up_strategy_signals(args, cfg)
    elif args.command == 'limit-up-strategy-backtest':
        run_limit_up_strategy_backtest(args, cfg)
    elif args.command == 'limit-up-strategy-backtest-runs':
        run_limit_up_strategy_backtest_runs(args, cfg)
    elif args.command == 'limit-up-strategy-backtest-show':
        run_limit_up_strategy_backtest_show(args, cfg)
    elif args.command == 'limit-up-strategy-optimize':
        run_limit_up_strategy_optimize(args, cfg)
    elif args.command == 'multibagger-init':
        run_multibagger_init(args, cfg)
    elif args.command == 'multibagger-scan':
        run_multibagger_scan(args, cfg)
    elif args.command == 'multibagger-runs':
        run_multibagger_runs(args, cfg)
    elif args.command == 'multibagger-results':
        run_multibagger_results(args, cfg)
    elif args.command == 'multibagger-events':
        run_multibagger_events(args, cfg)
    elif args.command == 'multibagger-export-schema':
        run_multibagger_export_schema(args, cfg)
    elif args.command == 'company-graph-init':
        run_company_graph_init(args, cfg)
    elif args.command == 'company-graph-sync-company-basics':
        run_company_graph_sync_company_basics(args, cfg)
    elif args.command == 'company-graph-sync-products':
        run_company_graph_sync_products(args, cfg)
    elif args.command == 'company-graph-sync-industries':
        run_company_graph_sync_industries(args, cfg)
    elif args.command == 'company-graph-sync-themes':
        run_company_graph_sync_themes(args, cfg)
    elif args.command == 'company-graph-sync-anns':
        run_company_graph_sync_anns(args, cfg)
    elif args.command == 'company-graph-company':
        run_company_graph_company(args, cfg)
    elif args.command == 'company-graph-theme-search':
        run_company_graph_theme_search(args, cfg)
    elif args.command == 'company-graph-export-schema':
        run_company_graph_export_schema(args, cfg)
    elif args.command == 'observe-gui':
        raise SystemExit(run_observe_gui(args, cfg))
    else:
        parser.error(f'Unknown command: {args.command}')


if __name__ == '__main__':
    main()
