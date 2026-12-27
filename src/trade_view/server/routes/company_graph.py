from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from trade_view.company_graph.services import CompanyGraphEngine
from trade_view.server.deps import get_company_graph_engine, get_job_manager
from trade_view.server.utils import job_response, ok_response

router = APIRouter()


class BaseSubsystemRequest(BaseModel):
    data_dir: str | None = None


class SymbolsRequest(BaseSubsystemRequest):
    symbols: list[str] | None = None
    start_date: str | None = None
    provider: str | None = None
    end_date: str | None = None
    ann_date: str | None = None
    period: str | None = None
    use_vip: bool = False
    download_pdf: bool = False
    overwrite_pdf: bool = False


class IndustryRequest(BaseSubsystemRequest):
    src: str = 'SW2021'
    symbols: list[str] | None = None
    is_new: str | None = 'Y'


class ThemeRequest(BaseSubsystemRequest):
    provider: str = 'ths'
    symbols: list[str] | None = None


def _payload(req: BaseModel | None) -> dict[str, Any]:
    return req.model_dump() if req is not None else {}


def _engine(default_engine: CompanyGraphEngine, data_dir: str | None = None) -> CompanyGraphEngine:
    if data_dir and Path(data_dir).expanduser().resolve() != Path(default_engine.paths.data_dir).resolve():
        raise ValueError("data_dir is owned by the server; change paths.data_dir in settings.yaml and restart")
    return default_engine


def _job_status(success: int, failed: int) -> str:
    if failed and not success:
        return 'failed'
    if failed:
        return 'partial'
    return 'success'


def _runner_company_basics(default_engine: CompanyGraphEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='sync company basics started')
        df = engine.sync_company_basics()
        jm.record_item(job_id, 1, 'company_basics', 'success', rows=int(len(df)), message='synced')
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='done')
        return {'status': 'success', 'rows': int(len(df))}
    return _run


def _runner_products(default_engine: CompanyGraphEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        symbols = [str(s).zfill(6) for s in (payload.get('symbols') or [])]
        use_vip = bool(payload.get('use_vip', False))
        period = payload.get('period')
        # VIP period sync can fetch the full market once and split internally; keep it as one job item.
        if use_vip and period and not symbols:
            total = 1
            jm.set_progress(job_id, current=0, total=total, message='sync company products by vip period started')
            try:
                result = engine.sync_products([], start_date=payload.get('start_date'), end_date=payload.get('end_date'), period=period, use_vip=True)
                failed = int(result.get('failed', 0))
                status = 'failed' if failed and not int(result.get('product_edges', 0)) else ('partial' if failed else 'success')
                jm.record_item(job_id, 1, f'vip:{period}', status, rows=int(result.get('product_edges', 0)), message='synced', detail=result)
                jm.set_progress(job_id, current=1, total=total, success_count=0 if status == 'failed' else 1, failed_count=1 if status == 'failed' else failed, message=status)
                return {'status': status, **result, 'summary': {'success': 0 if status == 'failed' else 1, 'failed': failed, 'total': total}}
            except Exception as exc:
                detail = {'error': str(exc), 'error_type': type(exc).__name__}
                jm.record_item(job_id, 1, f'vip:{period}', 'failed', rows=0, message=str(exc), detail=detail)
                jm.set_progress(job_id, current=1, total=total, failed_count=1, message=str(exc))
                return {'status': 'failed', 'product_edges': 0, 'failed': 1, 'failed_items': [detail], 'summary': {'success': 0, 'failed': 1, 'total': total}}

        total = len(symbols) or 1
        jm.set_progress(job_id, current=0, total=total, message='sync company products started')
        success = failed = 0
        agg: dict[str, Any] = {'symbols': 0, 'product_nodes': 0, 'product_edges': 0, 'source_rows': 0, 'failed_items': []}
        if symbols:
            for idx, symbol in enumerate(symbols, start=1):
                try:
                    result = engine.sync_products([symbol], start_date=payload.get('start_date'), end_date=payload.get('end_date'), period=period, use_vip=use_vip)
                    item_failed = int(result.get('failed', 0))
                    item_edges = int(result.get('product_edges', 0))
                    if item_failed and not item_edges:
                        failed += 1
                        item_status = 'failed'
                    else:
                        success += 1
                        item_status = 'partial' if item_failed else 'success'
                    for k in ['symbols', 'product_nodes', 'product_edges', 'source_rows']:
                        agg[k] += int(result.get(k, 0))
                    agg['failed_items'].extend(result.get('failed_items', []))
                    jm.record_item(job_id, idx, symbol, item_status, rows=item_edges, message='synced' if item_status != 'failed' else 'failed', detail=result)
                except Exception as exc:
                    failed += 1
                    detail = {'item_key': symbol, 'error': str(exc), 'error_type': type(exc).__name__}
                    agg['failed_items'].append(detail)
                    jm.record_item(job_id, idx, symbol, 'failed', rows=0, message=str(exc), detail=detail)
                jm.set_progress(job_id, current=idx, total=total, current_item=symbol, success_count=success, failed_count=failed, message=f'{symbol} done')
        else:
            result = engine.sync_products([], start_date=payload.get('start_date'), end_date=payload.get('end_date'), period=period, use_vip=use_vip)
            for k in ['symbols', 'product_nodes', 'product_edges', 'source_rows']:
                agg[k] = int(result.get(k, 0))
            agg['failed_items'].extend(result.get('failed_items', []))
            failed = int(result.get('failed', 0))
            success = 0 if failed else 1
            status = _job_status(success, failed)
            jm.record_item(job_id, 1, 'products', status, rows=int(result.get('product_edges', 0)), message='synced', detail=result)
            jm.set_progress(job_id, current=1, total=1, success_count=success, failed_count=failed, message=status)
        status = _job_status(success, failed)
        return {'status': status, **agg, 'failed': failed, 'summary': {'success': success, 'failed': failed, 'total': total}}
    return _run


def _runner_industries(default_engine: CompanyGraphEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='sync industries started')
        try:
            result = engine.sync_industries(src=payload.get('src', 'SW2021'), symbols=payload.get('symbols'), is_new=payload.get('is_new'))
            failed = int(result.get('failed', 0))
            rows = int(result.get('industry_edges', 0))
            status = 'failed' if failed and not rows else ('partial' if failed else 'success')
            jm.record_item(job_id, 1, 'industries', status, rows=rows, message='synced' if status != 'failed' else 'failed', detail=result)
            jm.set_progress(job_id, current=1, total=1, success_count=0 if status == 'failed' else 1, failed_count=failed, message=status)
            return {'status': status, **result}
        except Exception as exc:
            detail = {'error': str(exc), 'error_type': type(exc).__name__}
            jm.record_item(job_id, 1, 'industries', 'failed', rows=0, message=str(exc), detail=detail)
            jm.set_progress(job_id, current=1, total=1, failed_count=1, message=str(exc))
            return {'status': 'failed', 'industry_edges': 0, 'failed': 1, 'failed_items': [detail]}
    return _run


def _runner_themes(default_engine: CompanyGraphEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        provider = payload.get('provider', 'ths')
        jm.set_progress(job_id, current=0, total=1, message=f'sync {provider} themes started')
        try:
            result = engine.sync_themes(provider=provider, symbols=payload.get('symbols'))
            failed = int(result.get('failed', 0))
            rows = int(result.get('theme_edges', 0))
            status = 'failed' if failed and not rows else ('partial' if failed else 'success')
            jm.record_item(job_id, 1, f'themes:{provider}', status, rows=rows, message='synced' if status != 'failed' else 'failed', detail=result)
            jm.set_progress(job_id, current=1, total=1, success_count=0 if status == 'failed' else 1, failed_count=failed, message=status)
            return {'status': status, **result}
        except Exception as exc:
            detail = {'error': str(exc), 'error_type': type(exc).__name__}
            jm.record_item(job_id, 1, f'themes:{provider}', 'failed', rows=0, message=str(exc), detail=detail)
            jm.set_progress(job_id, current=1, total=1, failed_count=1, message=str(exc))
            return {'status': 'failed', 'theme_edges': 0, 'failed': 1, 'failed_items': [detail]}
    return _run


def _runner_anns(default_engine: CompanyGraphEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        provider = payload.get('provider') or 'cninfo'
        jm.set_progress(job_id, current=0, total=1, message=f'sync {provider} announcements started')

        def _progress(evt: dict[str, Any]) -> None:
            stage = evt.get('stage')
            if stage == 'query':
                msg = (
                    f"cninfo {evt.get('symbol')} page={evt.get('page')} "
                    f"page_rows={evt.get('page_rows')} total_rows={evt.get('total_rows')}"
                )
            elif stage == 'download_pdf':
                title = str(evt.get('title') or '')[:32]
                msg = f"download pdf {evt.get('symbol')} {title}"
            else:
                msg = f"sync announcements {evt}"
            jm.set_progress(job_id, current=0, total=1, message=msg)

        try:
            df = engine.sync_announcements(
                symbols=payload.get('symbols'),
                start_date=payload.get('start_date'),
                end_date=payload.get('end_date'),
                ann_date=payload.get('ann_date'),
                provider=provider,
                download_pdf=bool(payload.get('download_pdf', False)),
                overwrite_pdf=bool(payload.get('overwrite_pdf', False)),
                progress_callback=_progress,
            )
            outcome = df.attrs['collection_outcome']
            status = outcome['status']
            jm.record_item(job_id, 1, 'announcements', status, rows=len(df), message=outcome['message'], detail=outcome)
            jm.set_progress(job_id, current=1, total=1, success_count=int(status == 'success'),
                            failed_count=int(status in {'failed', 'partial'}), message=outcome['message'])
            return {**outcome, 'status': 'partial' if status == 'empty' else status}
        except Exception as exc:
            detail = {'error': str(exc), 'error_type': type(exc).__name__}
            jm.record_item(job_id, 1, 'announcements', 'failed', rows=0, message=str(exc), detail=detail)
            jm.set_progress(job_id, current=1, total=1, failed_count=1, message=str(exc))
            return {'status': 'failed', 'rows': 0, 'failed': 1, 'failed_items': [detail]}
    return _run


@router.post('/init')
def init(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_company_graph_engine)):
    payload = _payload(req)
    engine = _engine(default_engine, payload.get('data_dir'))
    engine.paths.ensure()
    return ok_response({'duckdb_path': str(engine.paths.duckdb_path), 'root_dir': str(engine.paths.root_dir), 'schema_dir': str(engine.paths.schema_dir)})


@router.get('/status')
def status(default_engine=Depends(get_company_graph_engine)):
    return ok_response({'duckdb_path': str(default_engine.paths.duckdb_path), 'root_dir': str(default_engine.paths.root_dir)})


@router.post('/sync/company-basics')
def sync_company_basics(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_company_graph_engine)):
    engine = _engine(default_engine, _payload(req).get('data_dir'))
    df = engine.sync_company_basics()
    return ok_response({'rows': int(len(df))})


@router.post('/sync/company-basics/submit')
def sync_company_basics_submit(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_company_graph_engine), jm=Depends(get_job_manager)):
    job_type = 'company_graph_sync_company_basics'
    job_id = jm.submit(job_type, _payload(req), _runner_company_basics(default_engine))
    return job_response(job_id, job_type)


@router.post('/sync/products')
def sync_products(req: SymbolsRequest, default_engine=Depends(get_company_graph_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.sync_products(symbols=req.symbols or [], start_date=req.start_date, end_date=req.end_date, period=req.period, use_vip=req.use_vip))


@router.post('/sync/products/submit')
def sync_products_submit(req: SymbolsRequest, default_engine=Depends(get_company_graph_engine), jm=Depends(get_job_manager)):
    job_type = 'company_graph_sync_products'
    job_id = jm.submit(job_type, _payload(req), _runner_products(default_engine))
    return job_response(job_id, job_type)


@router.post('/sync/industries')
def sync_industries(req: IndustryRequest, default_engine=Depends(get_company_graph_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.sync_industries(src=req.src, symbols=req.symbols, is_new=req.is_new))


@router.post('/sync/industries/submit')
def sync_industries_submit(req: IndustryRequest, default_engine=Depends(get_company_graph_engine), jm=Depends(get_job_manager)):
    job_type = 'company_graph_sync_industries'
    job_id = jm.submit(job_type, _payload(req), _runner_industries(default_engine))
    return job_response(job_id, job_type)


@router.post('/sync/themes')
def sync_themes(req: ThemeRequest, default_engine=Depends(get_company_graph_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.sync_themes(provider=req.provider, symbols=req.symbols))


@router.post('/sync/themes/submit')
def sync_themes_submit(req: ThemeRequest, default_engine=Depends(get_company_graph_engine), jm=Depends(get_job_manager)):
    job_type = 'company_graph_sync_themes'
    job_id = jm.submit(job_type, _payload(req), _runner_themes(default_engine))
    return job_response(job_id, job_type)


@router.post('/sync/anns')
def sync_anns(req: SymbolsRequest, default_engine=Depends(get_company_graph_engine)):
    engine = _engine(default_engine, req.data_dir)
    df = engine.sync_announcements(
        symbols=req.symbols,
        start_date=req.start_date,
        end_date=req.end_date,
        ann_date=req.ann_date,
        provider=req.provider or 'cninfo',
        download_pdf=bool(req.download_pdf),
        overwrite_pdf=bool(req.overwrite_pdf),
    )
    return ok_response(df.attrs['collection_outcome'])


@router.post('/sync/anns/submit')
def sync_anns_submit(req: SymbolsRequest, default_engine=Depends(get_company_graph_engine), jm=Depends(get_job_manager)):
    job_type = 'company_graph_sync_anns'
    job_id = jm.submit(job_type, _payload(req), _runner_anns(default_engine))
    return job_response(job_id, job_type)


@router.get('/companies/{symbol}')
def company_profile(symbol: str, default_engine=Depends(get_company_graph_engine)):
    return ok_response(default_engine.get_company_profile(symbol))


@router.get('/themes/search')
def theme_companies(theme_code: str | None = None, theme_name: str | None = None, theme_type: str | None = None, limit: int = 100, default_engine=Depends(get_company_graph_engine)):
    df = default_engine.find_companies_by_theme(theme_code=theme_code, theme_name=theme_name, theme_type=theme_type, limit=limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.post('/schema/export')
def export_schema(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_company_graph_engine)):
    engine = _engine(default_engine, _payload(req).get('data_dir'))
    engine.export_schema()
    return ok_response({'schema_dir': str(engine.paths.schema_dir)})
