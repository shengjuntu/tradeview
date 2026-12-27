from __future__ import annotations
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException
from trade_view.server.deps import get_observe_service, get_cfg, get_job_manager
from trade_view.server.utils import to_jsonable
from trade_view.common.calendar import format_yyyymmdd, parse_date

router = APIRouter()


def _job_response(job_id: str, job_type: str):
    return {'ok': True, 'data': {'job': {'job_id': job_id, 'job_type': job_type, 'status': 'queued'}}}


def _scan_symbols_from_payload(svc, payload: dict) -> list[str]:
    if payload.get('symbol'):
        return [str(payload['symbol']).zfill(6)]
    if payload.get('all_watch'):
        df = svc.db.fetch_df("SELECT DISTINCT symbol FROM watch_item ORDER BY symbol")
        return sorted(set(df['symbol'].astype(str).tolist())) if df is not None and not df.empty else []
    raise HTTPException(status_code=400, detail='Please pass symbol or all_watch')


def _run_scan_events_job(jm, job_id: str, payload: dict, svc):
    symbols = _scan_symbols_from_payload(svc, payload)
    force = bool(payload.get('force', False))
    start = format_yyyymmdd(parse_date(payload['start'])) if payload.get('start') else None
    end = format_yyyymmdd(parse_date(payload['end'])) if payload.get('end') else None
    recent_days = int(payload['recent_days']) if payload.get('recent_days') is not None else None
    warmup_days = int(payload.get('warmup_days', 60))
    total = len(symbols)
    jm.start_job(job_id, total=total, message='running')
    items=[]; success=failed=skipped=0
    for idx, symbol in enumerate(symbols, start=1):
        try:
            meta = svc.refresh_symbol_events(symbol, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days) if (force or start or end or recent_days is not None) else (svc.ensure_symbol_events(symbol) or {})
            status='skipped' if meta.get('bars_count', 0) == 0 and str(meta.get('events_count', 0)) == '0' and not (force or start or end or recent_days is not None) else 'success'
            success += 1 if status == 'success' else 0
            skipped += 1 if status == 'skipped' else 0
            row={'symbol': symbol, 'meta': to_jsonable(meta)}
            items.append(row)
            jm.record_item(job_id, idx, symbol, status=status, rows=int(meta.get('events_count') or 0), message='', detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, skipped_count=skipped, message='running')
        except Exception as exc:
            failed += 1
            row={'symbol': symbol, 'message': str(exc)}
            items.append(row)
            jm.record_item(job_id, idx, symbol, status='failed', rows=0, message=str(exc), detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, skipped_count=skipped, message=str(exc))
    final_status = 'partial' if failed > 0 and success > 0 else ('failed' if failed > 0 and success == 0 else 'success')
    return {'status': final_status, 'items': items}


def _run_scan_narrative_job(jm, job_id: str, payload: dict, svc):
    symbols = _scan_symbols_from_payload(svc, payload)
    force = bool(payload.get('force', False))
    start = format_yyyymmdd(parse_date(payload['start'])) if payload.get('start') else None
    end = format_yyyymmdd(parse_date(payload['end'])) if payload.get('end') else None
    recent_days = int(payload['recent_days']) if payload.get('recent_days') is not None else None
    warmup_days = int(payload.get('warmup_days', 60))
    total = len(symbols)
    jm.start_job(job_id, total=total, message='running')
    items=[]; success=failed=0
    for idx, symbol in enumerate(symbols, start=1):
        try:
            count = svc.scan_narrative_candidates(symbol, force=force, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
            snap = svc.get_symbol_narrative_candidate_snapshot(symbol, start=start, end=end)
            row={'symbol': symbol, 'count': count, 'snapshot': to_jsonable(snap)}
            items.append(row); success += 1
            jm.record_item(job_id, idx, symbol, 'success', rows=int(count or 0), detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, message='running')
        except Exception as exc:
            failed += 1
            row={'symbol': symbol, 'message': str(exc)}
            items.append(row)
            jm.record_item(job_id, idx, symbol, 'failed', rows=0, message=str(exc), detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, message=str(exc))
    final_status = 'partial' if failed > 0 and success > 0 else ('failed' if failed > 0 and success == 0 else 'success')
    return {'status': final_status, 'summary': {'symbols': total, 'success': success, 'failed': failed}, 'items': items}


def _run_analyze_narrative_job(jm, job_id: str, payload: dict, svc, cfg):
    provider = payload.get('provider') or cfg.observe_settings().get('narrative_provider', 'heuristic')
    symbols = _scan_symbols_from_payload(svc, payload)
    force = bool(payload.get('force', False))
    start = format_yyyymmdd(parse_date(payload['start'])) if payload.get('start') else None
    end = format_yyyymmdd(parse_date(payload['end'])) if payload.get('end') else None
    recent_days = int(payload['recent_days']) if payload.get('recent_days') is not None else None
    warmup_days = int(payload.get('warmup_days', 60))
    total = len(symbols)
    jm.start_job(job_id, total=total, message='running')
    items=[]; success=failed=0
    for idx, symbol in enumerate(symbols, start=1):
        try:
            res = svc.run_symbol_narrative_analysis(symbol, force=force, provider=provider, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
            snap = svc.get_symbol_narrative_event_snapshot(symbol, start=start, end=end)
            row={'symbol': symbol, 'result': to_jsonable(res), 'snapshot': to_jsonable(snap)}
            items.append(row); success += 1
            jm.record_item(job_id, idx, symbol, 'success', rows=1, detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, message='running')
        except Exception as exc:
            failed += 1
            row={'symbol': symbol, 'message': str(exc)}
            items.append(row)
            jm.record_item(job_id, idx, symbol, 'failed', rows=0, message=str(exc), detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, message=str(exc))
    final_status = 'partial' if failed > 0 and success > 0 else ('failed' if failed > 0 and success == 0 else 'success')
    return {'status': final_status, 'summary': {'symbols': total, 'success': success, 'failed': failed}, 'items': items}


def _run_analyze_action_job(jm, job_id: str, payload: dict, svc, cfg):
    provider = payload.get('provider') or cfg.observe_settings().get('action_provider', 'heuristic')
    symbols = _scan_symbols_from_payload(svc, payload)
    force = bool(payload.get('force', False))
    start = format_yyyymmdd(parse_date(payload['start'])) if payload.get('start') else None
    end = format_yyyymmdd(parse_date(payload['end'])) if payload.get('end') else None
    recent_days = int(payload['recent_days']) if payload.get('recent_days') is not None else None
    warmup_days = int(payload.get('warmup_days', 60))
    total = len(symbols)
    jm.start_job(job_id, total=total, message='running')
    items=[]; success=failed=0
    for idx, symbol in enumerate(symbols, start=1):
        try:
            res = svc.run_symbol_action_analysis(symbol, force=force, provider=provider, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
            snap = svc.get_symbol_action_snapshot(symbol, start=start, end=end)
            row={'symbol': symbol, 'result': to_jsonable(res), 'snapshot': to_jsonable(snap)}
            items.append(row); success += 1
            jm.record_item(job_id, idx, symbol, 'success', rows=1, detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, message='running')
        except Exception as exc:
            failed += 1
            row={'symbol': symbol, 'message': str(exc)}
            items.append(row)
            jm.record_item(job_id, idx, symbol, 'failed', rows=0, message=str(exc), detail=row)
            jm.set_progress(job_id, idx, total, current_item=symbol, success_count=success, failed_count=failed, message=str(exc))
    final_status = 'partial' if failed > 0 and success > 0 else ('failed' if failed > 0 and success == 0 else 'success')
    return {'status': final_status, 'summary': {'symbols': total, 'success': success, 'failed': failed}, 'items': items}


def _run_scan_plans_job(jm, job_id: str, payload: dict, svc):
    scan_date = format_yyyymmdd(parse_date(payload['date'])) if payload.get('date') else None
    jm.start_job(job_id, total=1, message='running')
    result = svc.scan_watch_plans(symbol=payload.get('symbol'), all_active=bool(payload.get('all_active')), as_of=scan_date)
    rows = result.get('df')
    rows_count = int(len(rows)) if rows is not None and not rows.empty else 0
    items = rows.to_dict(orient='records') if rows is not None and not rows.empty else []
    for idx, row in enumerate(items, start=1):
        status = 'success' if str(row.get('state')) != 'failed' else 'failed'
        jm.record_item(job_id, idx, str(row.get('symbol') or row.get('plan_id') or idx), status=status, rows=int(row.get('alerts') or 0), detail=row)
    summary = {k: v for k, v in result.items() if k != 'df'}
    jm.set_progress(job_id, 1, 1, current_item='done', success_count=int(summary.get('success') or 0), failed_count=int(summary.get('failed') or 0), message='done')
    final_status = 'partial' if int(summary.get('failed') or 0) > 0 and int(summary.get('success') or 0) > 0 else ('failed' if int(summary.get('failed') or 0) > 0 and int(summary.get('success') or 0) == 0 else 'success')
    return {'status': final_status, 'summary': summary, 'items': items}

@router.post('/init')
def observe_init(payload: dict, svc=Depends(get_observe_service), cfg=Depends(get_cfg)):
    svc.initialize()
    if payload.get('sync_stock_master'):
        svc.sync_stock_master_from_local_list()
    return {'ok': True, 'data': {'observe_db_path': str(cfg.observe_db_path)}}

@router.post('/topics')
def create_topic(payload: dict, svc=Depends(get_observe_service)):
    topic_id = svc.create_topic(payload['name'], description=payload.get('description'), status=payload.get('status', 'active'))
    return {'ok': True, 'data': {'topic_id': topic_id}}

@router.get('/topics')
def list_topics(svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_topics())}}

@router.post('/import-batches')
def import_batch(payload: dict, svc=Depends(get_observe_service)):
    batch_id = svc.import_batch_from_file(Path(payload['file']), batch_name=payload.get('batch_name'), topic_id=payload.get('topic_id'))
    batch = svc.db.fetch_one('SELECT * FROM import_batch WHERE id = ?', [batch_id])
    return {'ok': True, 'data': {'batch_id': batch_id, 'batch': to_jsonable(batch)}}

@router.get('/import-batches')
def list_import_batches(svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_import_batches())}}

@router.get('/import-batches/{batch_id}/items')
def list_batch_items(batch_id: str, svc=Depends(get_observe_service)):
    df = svc.list_batch_items(batch_id)
    return {'ok': True, 'data': {'items': to_jsonable(df)}}

@router.get('/batch-items/{batch_item_id}')
def get_batch_item_detail(batch_item_id: str, svc=Depends(get_observe_service)):
    detail = svc.get_batch_item_detail(batch_item_id)
    if not detail:
        raise HTTPException(status_code=404, detail='batch item not found')
    return {'ok': True, 'data': to_jsonable(detail)}

@router.post('/analysis-decisions')
def save_analysis_decision(payload: dict, svc=Depends(get_observe_service)):
    decision_id = svc.save_analysis_decision(payload['batch_item_id'], payload['decision_status'], payload.get('reason'), payload.get('topic_id'), payload.get('confidence'), payload.get('priority_score'))
    return {'ok': True, 'data': {'decision_id': decision_id}}

@router.get('/watch-items')
def list_watch_items(include_archived: bool = False, refresh_metrics: bool = False, svc=Depends(get_observe_service)):
    df = svc.list_watch_items(include_archived=include_archived, refresh_metrics=refresh_metrics)
    return {'ok': True, 'data': {'items': to_jsonable(df)}}

@router.get('/watch-items/{watch_item_id}')
def get_watch_detail(watch_item_id: str, svc=Depends(get_observe_service)):
    detail = svc.get_watch_detail(watch_item_id)
    if not detail:
        raise HTTPException(status_code=404, detail='watch item not found')
    return {'ok': True, 'data': to_jsonable(detail)}

@router.post('/watch-items/{watch_item_id}/archive')
def archive_watch_item(watch_item_id: str, payload: dict, svc=Depends(get_observe_service)):
    svc.archive_watch_item(watch_item_id, archive_reason=payload.get('archive_reason'))
    return {'ok': True, 'data': {'watch_item_id': watch_item_id}}

@router.post('/watch-items/{watch_item_id}/restore')
def restore_watch_item(watch_item_id: str, payload: dict, svc=Depends(get_observe_service)):
    svc.restore_watch_item(watch_item_id, reason=payload.get('reason'))
    return {'ok': True, 'data': {'watch_item_id': watch_item_id}}

@router.post('/watch-items/{watch_item_id}/delete')
def delete_watch_item(watch_item_id: str, payload: dict, svc=Depends(get_observe_service)):
    svc.delete_watch_item(watch_item_id, remove_files=bool(payload.get('remove_files', True)))
    return {'ok': True, 'data': {'watch_item_id': watch_item_id}}

@router.get('/watch-pool/stats')
def get_watch_pool_stats(include_archived: bool = False, refresh_metrics: bool = False, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': to_jsonable(svc.get_watch_pool_stats(include_archived=include_archived, refresh_metrics=refresh_metrics))}

@router.get('/watch-pool/report')
def build_watch_pool_report(include_archived: bool = False, refresh_metrics: bool = False, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'report': svc.build_watch_pool_report(include_archived=include_archived, refresh_metrics=refresh_metrics)}}

@router.get('/watch-items/{watch_item_id}/trades')
def list_trades(watch_item_id: str, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_trades(watch_item_id))}}

@router.post('/watch-items/{watch_item_id}/trades')
def record_trade(watch_item_id: str, payload: dict, svc=Depends(get_observe_service)):
    trade_id = svc.record_trade(watch_item_id, payload['trade_type'], payload['trade_date'], payload['price'], payload['quantity'], payload.get('fee', 0.0), payload.get('note'))
    return {'ok': True, 'data': {'trade_id': trade_id}}

@router.get('/watch-items/{watch_item_id}/notes')
def list_notes(watch_item_id: str, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_notes(watch_item_id))}}

@router.post('/watch-items/{watch_item_id}/notes')
def add_note(watch_item_id: str, payload: dict, svc=Depends(get_observe_service)):
    note_id = svc.add_note(watch_item_id, payload['note_type'], payload.get('title'), payload.get('content'))
    return {'ok': True, 'data': {'note_id': note_id}}

@router.get('/watch-items/{watch_item_id}/attachments')
def list_attachments(watch_item_id: str, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_attachments(watch_item_id))}}

@router.post('/watch-items/{watch_item_id}/attachments')
def add_attachment(watch_item_id: str, payload: dict, svc=Depends(get_observe_service)):
    attachment_id = svc.add_attachment(watch_item_id, payload['source_path'], payload.get('description'))
    return {'ok': True, 'data': {'attachment_id': attachment_id}}

@router.get('/watch-items/{watch_item_id}/timeline')
def get_watch_item_timeline(watch_item_id: str, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.get_watch_item_timeline(watch_item_id))}}

@router.get('/timeline')
def list_global_timeline(limit: int = 100, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_global_timeline(limit=limit))}}

@router.get('/daily-bars/{symbol}')
def list_daily_bars(symbol: str, limit: int = 240, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_daily_bars(symbol, limit=limit))}}

@router.post('/events/scan')
def scan_events(payload: dict, svc=Depends(get_observe_service), jm=Depends(get_job_manager)):
    job_id = jm.submit('scan_events', payload or {}, lambda jm2, jid, pay: _run_scan_events_job(jm2, jid, pay, svc))
    return _job_response(job_id, 'scan_events')

@router.get('/events/query')
def query_events(symbol: str | None = None, all_watch: bool = False, include_archived: bool = False, level: list[str] | None = None, event_type: list[str] | None = None, start: str | None = None, end: str | None = None, latest_per_symbol: bool = False, limit: int = 100, svc=Depends(get_observe_service)):
    df = svc.query_kline_events(symbol=symbol, all_watch=all_watch, include_archived=include_archived, event_levels=level, event_types=event_type, start=start, end=end, limit=limit, latest_per_symbol=latest_per_symbol)
    return {'ok': True, 'data': {'items': to_jsonable(df)}}

@router.get('/events/snapshot/{symbol}')
def event_snapshot(symbol: str, start: str | None = None, end: str | None = None, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': to_jsonable(svc.get_symbol_event_snapshot(symbol, start=start, end=end))}

@router.post('/narrative/candidates/scan')
def scan_narrative_candidates(payload: dict, svc=Depends(get_observe_service), jm=Depends(get_job_manager)):
    job_id = jm.submit('scan_narrative', payload or {}, lambda jm2, jid, pay: _run_scan_narrative_job(jm2, jid, pay, svc))
    return _job_response(job_id, 'scan_narrative')

@router.get('/narrative/candidates/query')
def query_narrative_candidates(symbol: str, limit: int = 20, start: str | None = None, end: str | None = None, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_symbol_narrative_candidates(symbol, limit=limit, start=start, end=end))}}

@router.get('/narrative/candidates/snapshot/{symbol}')
def narrative_candidate_snapshot(symbol: str, start: str | None = None, end: str | None = None, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': to_jsonable(svc.get_symbol_narrative_candidate_snapshot(symbol, start=start, end=end))}

@router.post('/narrative/analyze')
def analyze_narrative(payload: dict, svc=Depends(get_observe_service), cfg=Depends(get_cfg), jm=Depends(get_job_manager)):
    job_id = jm.submit('analyze_narrative', payload or {}, lambda jm2, jid, pay: _run_analyze_narrative_job(jm2, jid, pay, svc, cfg))
    return _job_response(job_id, 'analyze_narrative')

@router.get('/narrative/query')
def query_narrative(symbol: str, limit: int = 10, start: str | None = None, end: str | None = None, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': {'items': to_jsonable(svc.list_symbol_narrative_events(symbol, limit=limit, start=start, end=end))}}

@router.get('/narrative/snapshot/{symbol}')
def narrative_snapshot(symbol: str, start: str | None = None, end: str | None = None, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': to_jsonable(svc.get_symbol_narrative_event_snapshot(symbol, start=start, end=end))}

@router.post('/actions/analyze')
def analyze_action(payload: dict, svc=Depends(get_observe_service), cfg=Depends(get_cfg), jm=Depends(get_job_manager)):
    job_id = jm.submit('analyze_action', payload or {}, lambda jm2, jid, pay: _run_analyze_action_job(jm2, jid, pay, svc, cfg))
    return _job_response(job_id, 'analyze_action')

@router.get('/actions/query')
def query_actions(symbol: str | None = None, all_watch: bool = False, include_archived: bool = False, action: list[str] | None = None, start: str | None = None, end: str | None = None, limit: int = 100, svc=Depends(get_observe_service)):
    df = svc.query_action_recommendations(symbol=symbol, all_watch=all_watch, include_archived=include_archived, actions=action, start=start, end=end, limit=limit)
    return {'ok': True, 'data': {'items': to_jsonable(df)}}

@router.get('/actions/snapshot/{symbol}')
def action_snapshot(symbol: str, start: str | None = None, end: str | None = None, svc=Depends(get_observe_service)):
    return {'ok': True, 'data': to_jsonable(svc.get_symbol_action_snapshot(symbol, start=start, end=end))}

@router.post('/plans/create')
def create_plan(payload: dict, svc=Depends(get_observe_service)):
    plan_id = svc.create_watch_plan_from_file(Path(payload['file']))
    plan = svc.get_watch_plan(plan_id=plan_id)
    return {'ok': True, 'data': {'plan_id': plan_id, 'plan': to_jsonable(plan)}}

@router.get('/plans')
def list_plans(symbol: str | None = None, status: str | None = None, plan_type: str | None = None, active_only: bool = False, limit: int = 500, svc=Depends(get_observe_service)):
    df = svc.list_watch_plans(symbol=symbol, status=status, plan_type=plan_type, active_only=active_only, limit=limit)
    return {'ok': True, 'data': {'items': to_jsonable(df)}}

@router.get('/plans/show')
def show_plan(plan_id: str | None = None, symbol: str | None = None, svc=Depends(get_observe_service)):
    plan = svc.get_watch_plan(plan_id=plan_id, symbol=symbol)
    if not plan:
        raise HTTPException(status_code=404, detail='Plan not found')
    return {'ok': True, 'data': to_jsonable(plan)}

@router.post('/plans/scan')
def scan_plans(payload: dict, svc=Depends(get_observe_service), jm=Depends(get_job_manager)):
    job_id = jm.submit('scan_plans', payload or {}, lambda jm2, jid, pay: _run_scan_plans_job(jm2, jid, pay, svc))
    return _job_response(job_id, 'scan_plans')

@router.get('/plans/alerts')
def query_alerts(symbol: str | None = None, all_active: bool = False, latest: bool = False, limit: int = 100, svc=Depends(get_observe_service)):
    df = svc.query_watch_plan_alerts(symbol=symbol, all_active=all_active, latest=latest, limit=limit)
    return {'ok': True, 'data': {'items': to_jsonable(df)}}
