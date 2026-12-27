from __future__ import annotations
from fastapi import APIRouter, Depends
from trade_view.server.deps import get_cfg, get_job_manager
from trade_view.server.utils import to_jsonable
from trade_view.data.sync import DailySyncService
from trade_view.market.snapshot import DailySnapshotBuilder
from trade_view.market.features import SnapshotFeatureConfig
from trade_view.market.profile import MarketProfileAggregator
from trade_view.market.plots import MarketProfilePlotter
from trade_view.common.calendar import format_yyyymmdd, parse_date
from trade_view.collection.stock_sync import stock_publication_date

router = APIRouter()


def _resolve_provider(cfg, provider):
    return provider or cfg.raw.get('providers', {}).get('default', 'akshare')


def _run_sync_daily_job(jm, job_id: str, payload: dict, cfg):
    provider = _resolve_provider(cfg, payload.get('provider'))
    sync_cfg = cfg.sync_settings()
    svc = DailySyncService(
        data_dir=cfg.data_dir,
        provider_name=provider,
        token=payload.get('token'),
        req_interval=payload.get('req_interval') if payload.get('req_interval') is not None else sync_cfg.get('req_interval', 0.5),
        workers=payload.get('workers') or sync_cfg.get('workers', 4),
    )
    mode = payload.get('mode', 'incremental')
    end = format_yyyymmdd(parse_date(payload['end'])) if payload.get('end') else stock_publication_date().strftime('%Y%m%d')
    start = payload.get('start') or sync_cfg.get('full_sync_start', '20180101')
    refresh_list = bool(payload.get('refresh_list'))
    limit = payload.get('limit')
    stocks = svc.load_stock_list(refresh=refresh_list)
    if limit:
        stocks = stocks.head(int(limit))
    total = int(len(stocks))
    jm.start_job(job_id, total=total, message='running')
    rows = []
    success = failed = skipped = 0

    def _on_progress(res):
        nonlocal success, failed, skipped, rows
        row = dict(res.__dict__)
        rows.append(row)
        status = 'success' if bool(row.get('success')) else 'failed'
        if str(row.get('message') or '') == 'already latest':
            status = 'skipped'
        if status == 'success':
            success += 1
        elif status == 'failed':
            failed += 1
        else:
            skipped += 1
        idx = len(rows)
        jm.record_item(job_id, seq_no=idx, item_key=str(row.get('symbol') or ''), status=status, rows=int(row.get('rows') or 0), message=str(row.get('message') or ''), detail=row)
        jm.set_progress(job_id, current=idx, total=total, current_item=str(row.get('symbol') or ''), success_count=success, failed_count=failed, skipped_count=skipped, message=str(row.get('message') or ''))

    if mode == 'full':
        svc.sync_full(start_date=start, end_date=end, limit=limit, refresh_list=False, progress_callback=_on_progress)
    else:
        svc.sync_incremental(end_date=end, limit=limit, refresh_list=False, progress_callback=_on_progress)
    final_status = 'partial' if failed > 0 and success > 0 else ('failed' if failed > 0 and success == 0 else 'success')
    return {'status': final_status, 'rows': rows, 'summary': {'success': success, 'failed': failed, 'skipped': skipped, 'total': total}}

@router.post('/sync-list')
def sync_list(payload: dict, cfg=Depends(get_cfg)):
    provider = _resolve_provider(cfg, payload.get('provider'))
    sync_cfg = cfg.sync_settings()
    svc = DailySyncService(cfg.data_dir, provider_name=provider, token=payload.get('token'), req_interval=sync_cfg.get('req_interval', 0.5), workers=sync_cfg.get('workers', 4))
    df = svc.refresh_stock_list()
    return {'ok': True, 'data': {'head': to_jsonable(df.head(10)), 'rows': int(len(df)), 'path': str(svc.stock_list_path)}}

@router.post('/sync-daily')
def sync_daily(payload: dict, cfg=Depends(get_cfg), jm=Depends(get_job_manager)):
    job_id = jm.submit('sync_daily', payload or {}, lambda jm2, jid, pay: _run_sync_daily_job(jm2, jid, pay, cfg))
    return {'ok': True, 'data': {'job': {'job_id': job_id, 'job_type': 'sync_daily', 'status': 'queued'}}}

@router.get('/validate-daily')
def validate_daily(cfg=Depends(get_cfg)):
    provider = cfg.raw.get('providers', {}).get('default', 'akshare')
    sync_cfg = cfg.sync_settings()
    svc = DailySyncService(cfg.data_dir, provider_name=provider, token=None, req_interval=sync_cfg.get('req_interval', 0.5), workers=sync_cfg.get('workers', 4))
    result = svc.validate_local_daily()
    return {'ok': True, 'data': {'rows': to_jsonable(result), 'count': int(len(result))}}

@router.post('/market-profile')
def market_profile(payload: dict, cfg=Depends(get_cfg)):
    market_cfg = cfg.market_settings()
    feature_cfg = SnapshotFeatureConfig(
        ma_windows=tuple(market_cfg.get('ma_windows', [5, 20])),
        return_windows=tuple(market_cfg.get('return_windows', [5, 20])),
        volume_window=int(market_cfg.get('volume_window', 5)),
        high_low_window=int(market_cfg.get('high_low_window', 20)),
        volatility_threshold=float(market_cfg.get('volatility_threshold', 0.07)),
        long_shadow_threshold=float(market_cfg.get('long_shadow_threshold', 0.4)),
        body_threshold=float(market_cfg.get('body_threshold', 0.6)),
    )
    snapshot_builder = DailySnapshotBuilder(data_dir=cfg.data_dir, output_dir=cfg.market_stats_dir, feature_config=feature_cfg)
    trade_date = payload.get('date')
    snapshot = snapshot_builder.build_for_date(trade_date=trade_date, limit=payload.get('limit'))
    aggregator = MarketProfileAggregator(output_dir=cfg.market_stats_dir)
    profile_result = aggregator.build(snapshot=snapshot, trade_date=trade_date)
    result = {'profile': to_jsonable(profile_result.profile), 'json_path': str(profile_result.json_path)}
    if not payload.get('skip_plots'):
        plotter = MarketProfilePlotter(output_dir=cfg.market_stats_dir / 'plots')
        result['plots'] = to_jsonable(plotter.plot_all(snapshot=snapshot, trade_date=trade_date))
    return {'ok': True, 'data': result}
