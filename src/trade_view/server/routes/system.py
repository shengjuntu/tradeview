from __future__ import annotations

import os
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from trade_view import __version__
from trade_view.server.jobs import TERMINAL_JOB_STATUSES
from trade_view.server.utils import ok_response, redact_sensitive

router = APIRouter()


@router.get('/health')
def health(request: Request):
    cfg = request.app.state.cfg
    jm = request.app.state.job_manager
    runtime = jm.health()
    healthy = bool(runtime['worker_alive'] and runtime['database_ok'] and runtime['accepting_jobs'])
    data = {
        'status': 'ok' if healthy else 'degraded',
        'version': __version__, 'mode': 'single_user',
        'project_root': str(cfg.project_root), 'observe_db_path': str(cfg.observe_db_path),
        'jobs_db_path': str(cfg.jobs_db_path), 'jobs': runtime,
    }
    return JSONResponse(status_code=200 if healthy else 503, content=ok_response(data))


@router.get('/capabilities')
def capabilities(request: Request):
    return ok_response({
        'server_version': __version__, 'api_versions': ['v1'], 'legacy_api_supported': True,
        'webui': '/console', 'openapi': '/openapi.json', 'docs': '/docs',
        'trade_mcp': {'path': '/mcp', 'transport': 'streamable-http', 'read_only': True},
        'job_statuses': ['queued', 'running', *sorted(TERMINAL_JOB_STATUSES)],
        'job_cancel': 'queued_immediate_running_cooperative',
        'job_restart': 'unfinished_jobs_marked_interrupted_explicit_resubmit',
        'idempotent_submission': True, 'collection': hasattr(request.app.state, 'collection_service'),
    })


@router.get('/config-summary')
def config_summary(request: Request):
    cfg = request.app.state.cfg
    server = cfg.raw.get('server', {})
    providers = cfg.raw.get('providers', {})
    tushare = providers.get('tushare', {})
    token_env = (cfg.raw.get('collection') or {}).get('token_env', tushare.get('token_env', 'TUSHARE_TOKEN'))
    return ok_response({
        'data_dir': str(cfg.data_dir), 'outputs_dir': str(cfg.outputs_dir),
        'observe_dir': str(cfg.observe_dir), 'observe_db_path': str(cfg.observe_db_path),
        'runtime_dir': str(cfg.runtime_dir), 'jobs_db_path': str(cfg.jobs_db_path),
        'server': {key: server[key] for key in ('host', 'port', 'base_url', 'timeout') if key in server},
        'collection': redact_sensitive(cfg.raw.get('collection', {})),
        'tushare_configured': bool(os.environ.get(token_env) or tushare.get('token')),
    })
