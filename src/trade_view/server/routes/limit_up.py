from __future__ import annotations

from pathlib import Path
import json
from typing import Any

import pandas as pd

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from trade_view.server.deps import (
    get_limit_up_engine,
    get_job_manager,
    get_observe_service,
    get_fundamentals_engine,
    get_company_graph_engine,
)
from trade_view.server.utils import job_response, ok_response
from trade_view.shortline.limit_up.services import LimitUpEngine
from trade_view.observe.service import new_id, now_ts

router = APIRouter()


class BaseSubsystemRequest(BaseModel):
    data_dir: str | None = None


class BuildPoolReq(BaseSubsystemRequest):
    symbols: list[str] | None = None
    start_date: str | None = None
    end_date: str | None = None
    include_broken: bool = False


class BuildLabelReq(BaseSubsystemRequest):
    symbols: list[str] | None = None
    start_date: str | None = None
    end_date: str | None = None


class DecideReq(BaseSubsystemRequest):
    trade_date: str
    symbol: str
    decision_status: str
    decision_reason: str = ''
    manual_score: float | None = None
    action_plan: str = ''


class NoteReq(BaseSubsystemRequest):
    trade_date: str
    symbol: str
    title: str = ''
    thesis: str = ''
    risk_points: str = ''
    conclusion: str = ''
    rating: int | None = None
    action_plan: str = ''


class EvalReq(BaseSubsystemRequest):
    trade_date: str
    positive_rule: str = 'high_7'


class DailyRunReq(BaseSubsystemRequest):
    trade_date: str
    symbols: list[str] | None = None
    rebuild_window_days: int = 7
    include_broken: bool = False




class DabanDayReq(BaseSubsystemRequest):
    trade_date: str
    apis: str | list[str] | None = 'core'
    ths_limit_types: list[str] | None = None
    continue_on_error: bool = True
    sleep_sec: float = 0.0


class DabanRangeReq(BaseSubsystemRequest):
    start_date: str
    end_date: str
    apis: str | list[str] | None = 'core'
    ths_limit_types: list[str] | None = None
    continue_on_error: bool = True
    sleep_sec: float = 0.0



class CanonicalDayReq(BaseSubsystemRequest):
    trade_date: str


class CanonicalRangeReq(BaseSubsystemRequest):
    start_date: str
    end_date: str


class ResearchPoolUpdateReq(BaseSubsystemRequest):
    trade_date: str
    build_canonical_if_missing: bool = True


class ResearchPoolRangeReq(BaseSubsystemRequest):
    start_date: str
    end_date: str


class ResearchPoolEvaluateReq(BaseSubsystemRequest):
    trade_date: str
    lookback: int = 120
    model_name: str = 'trend_lifecycle_v1'
    model_version: str = 'v4.9.1'


class ResearchMarkReq(BaseSubsystemRequest):
    symbol: str
    status: str | None = None
    stage: str | None = None
    reason: str = ''
    action_bias: str | None = None
    focus_level: str | None = None
    manual_tags: str | None = None
    manual_note: str | None = None


class ResearchPromoteReq(BaseSubsystemRequest):
    symbol: str
    reason: str = ''
    watch_level: str = 'shortline'
    watch_name: str = '短线观察'



class StrategySignalReq(BaseSubsystemRequest):
    trade_date: str
    strategy_name: str = '1to2_v1'
    min_score: float | None = None
    build_canonical_if_missing: bool = True
    config_path: str | None = None
    params: dict[str, Any] | None = None


class StrategyBacktestReq(BaseSubsystemRequest):
    start_date: str
    end_date: str
    strategy_name: str = '1to2_v1'
    min_score: float | None = None
    rebuild_signals: bool = True
    config_path: str | None = None
    params: dict[str, Any] | None = None


class StrategyOptimizeReq(BaseSubsystemRequest):
    start_date: str
    end_date: str
    strategy_name: str = '1to2_v1'
    config_path: str | None = None
    params: dict[str, Any] | None = None
    param_grid: dict[str, Any] | None = None
    rebuild_signals: bool = True
    top_n: int = 20
    sort_by: str = 'total_return_pct'

class ThemeImportReq(BaseSubsystemRequest):
    csv_path: str


def _payload(req: BaseModel | None) -> dict[str, Any]:
    return req.model_dump() if req is not None else {}


def _engine(default_engine: LimitUpEngine, data_dir: str | None = None) -> LimitUpEngine:
    if data_dir and Path(data_dir).expanduser().resolve() != Path(default_engine.paths.data_dir).resolve():
        raise ValueError("data_dir is owned by the server; change paths.data_dir in settings.yaml and restart")
    return default_engine


def _runner_build_pool(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='build pool started')
        df = engine.build_limit_pool(symbols=payload.get('symbols'), start_date=payload.get('start_date'), end_date=payload.get('end_date'), include_broken=payload.get('include_broken', False))
        jm.record_item(job_id, 1, 'build_pool', 'success', rows=int(len(df)), message='pool built')
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='done')
        return {'status': 'success', 'rows': int(len(df))}
    return _run


def _runner_build_labels(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='build labels started')
        df = engine.build_next_day_labels(symbols=payload.get('symbols'), start_date=payload.get('start_date'), end_date=payload.get('end_date'))
        jm.record_item(job_id, 1, 'build_labels', 'success', rows=int(len(df)), message='labels built')
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='done')
        return {'status': 'success', 'rows': int(len(df))}
    return _run


def _runner_daily(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='daily run started')
        result = engine.daily_run(payload['trade_date'], symbols=payload.get('symbols'), rebuild_window_days=payload.get('rebuild_window_days', 7), include_broken=payload.get('include_broken', False))
        jm.record_item(job_id, 1, 'daily_run', 'success', rows=int(result.get('pool_rows', 0)), message='daily run done', detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='done')
        return {'status': 'success', **result}
    return _run


def _runner_eval_day(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='eval day started')
        result = engine.evaluate_day(payload['trade_date'], payload.get('positive_rule', 'high_7'))
        jm.record_item(job_id, 1, 'eval_day', 'success', rows=int(result.get('evaluated', 0)), message='eval done', detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='done')
        return {'status': 'success', **result}
    return _run


def _runner_daban_day(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='sync daban day started')
        def progress(msg: str):
            jm.set_progress(job_id, current=0, total=1, message=msg)
        result = engine.sync_daban_day(
            payload['trade_date'],
            apis=payload.get('apis') or 'core',
            ths_limit_types=payload.get('ths_limit_types'),
            continue_on_error=payload.get('continue_on_error', True),
            progress_callback=progress,
            sleep_sec=payload.get('sleep_sec', 0.0) or 0.0,
        )
        status = 'success' if not result.get('failed') else 'partial_failed'
        jm.record_item(job_id, 1, 'daban_day', status, rows=int(result.get('rows_total', 0)), message=status, detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1 if status == 'success' else 0, failed_count=1 if status != 'success' else 0, message=status)
        return result
    return _run


def _runner_daban_range(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='sync daban range started')
        def progress(msg: str):
            jm.set_progress(job_id, current=0, total=1, message=msg)
        result = engine.sync_daban_range(
            payload['start_date'],
            payload['end_date'],
            apis=payload.get('apis') or 'core',
            ths_limit_types=payload.get('ths_limit_types'),
            continue_on_error=payload.get('continue_on_error', True),
            progress_callback=progress,
            sleep_sec=payload.get('sleep_sec', 0.0) or 0.0,
        )
        status = 'success' if not result.get('failed') else 'partial_failed'
        jm.record_item(job_id, 1, 'daban_range', status, rows=int(result.get('rows_total', 0)), message=status, detail={'failed': result.get('failed'), 'days': result.get('days')})
        jm.set_progress(job_id, current=1, total=1, success_count=1 if status == 'success' else 0, failed_count=1 if status != 'success' else 0, message=status)
        return result
    return _run




def _runner_build_canonical_day(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='build canonical started')
        result = engine.build_canonical_day(payload['trade_date'])
        rows = int(result.get('fact_limit_stock_day_rows', 0))
        jm.record_item(job_id, 1, 'build_canonical_day', 'success', rows=rows, message='canonical built', detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run


def _runner_build_canonical_range(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        def progress(msg: str):
            jm.set_progress(job_id, current=0, total=1, message=msg)
        result = engine.build_canonical_range(payload['start_date'], payload['end_date'], progress_callback=progress)
        jm.record_item(job_id, 1, 'build_canonical_range', 'success', rows=int(result.get('rows', 0)), message='canonical range built', detail={'days': result.get('days')})
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run


def _runner_update_research_pool_day(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='update research pool started')
        result = engine.update_research_pool_day(payload['trade_date'], build_canonical_if_missing=payload.get('build_canonical_if_missing', True))
        jm.record_item(job_id, 1, 'update_research_pool_day', 'success', rows=int(result.get('updated', 0)), message='research pool updated', detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run


def _runner_update_research_pool_range(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        def progress(msg: str):
            jm.set_progress(job_id, current=0, total=1, message=msg)
        result = engine.update_research_pool_range(payload['start_date'], payload['end_date'], progress_callback=progress)
        jm.record_item(job_id, 1, 'update_research_pool_range', 'success', rows=int(result.get('updated', 0)), message='research pool range updated', detail={'days': result.get('days')})
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run


def _runner_evaluate_research_pool_day(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='evaluate research pool started')
        result = engine.evaluate_research_pool_day(
            payload['trade_date'],
            lookback=int(payload.get('lookback', 120) or 120),
            model_name=payload.get('model_name') or 'trend_lifecycle_v1',
            model_version=payload.get('model_version') or 'v4.9.1',
        )
        jm.record_item(job_id, 1, 'evaluate_research_pool_day', 'success', rows=int(result.get('evaluated', 0)), message='research pool evaluated', detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run



def _dispatch_strategy_signal(engine: LimitUpEngine, payload: dict[str, Any]):
    strategy_name = payload.get('strategy_name') or '1to2_v1'
    if strategy_name == '1to2_v1':
        return engine.build_strategy_signal_1to2(payload['trade_date'], min_score=payload.get('min_score'), build_canonical_if_missing=payload.get('build_canonical_if_missing', True), config_path=payload.get('config_path'), params=payload.get('params'), strategy_name=strategy_name)
    if strategy_name == 'pullback_channel_v1':
        return engine.build_strategy_signal_pullback_channel(payload['trade_date'], min_score=payload.get('min_score'), build_canonical_if_missing=payload.get('build_canonical_if_missing', True), config_path=payload.get('config_path'), params=payload.get('params'), strategy_name=strategy_name)
    raise ValueError(f'unsupported strategy_name: {strategy_name}')


def _dispatch_strategy_backtest(engine: LimitUpEngine, payload: dict[str, Any], progress=None):
    strategy_name = payload.get('strategy_name') or '1to2_v1'
    if strategy_name == '1to2_v1':
        return engine.backtest_strategy_1to2(payload['start_date'], payload['end_date'], min_score=payload.get('min_score'), rebuild_signals=payload.get('rebuild_signals', True), progress_callback=progress, config_path=payload.get('config_path'), params=payload.get('params'), strategy_name=strategy_name)
    if strategy_name == 'pullback_channel_v1':
        return engine.backtest_strategy_pullback_channel(payload['start_date'], payload['end_date'], min_score=payload.get('min_score'), rebuild_signals=payload.get('rebuild_signals', True), progress_callback=progress, config_path=payload.get('config_path'), params=payload.get('params'), strategy_name=strategy_name)
    raise ValueError(f'unsupported strategy_name: {strategy_name}')


def _dispatch_strategy_optimize(engine: LimitUpEngine, payload: dict[str, Any], progress=None):
    strategy_name = payload.get('strategy_name') or '1to2_v1'
    if strategy_name == '1to2_v1':
        return engine.optimize_strategy_1to2(payload['start_date'], payload['end_date'], config_path=payload.get('config_path'), param_grid=payload.get('param_grid'), base_params=payload.get('params'), rebuild_signals=payload.get('rebuild_signals', True), top_n=int(payload.get('top_n', 20) or 20), sort_by=payload.get('sort_by') or 'total_return_pct', progress_callback=progress, strategy_name=strategy_name)
    if strategy_name == 'pullback_channel_v1':
        return engine.optimize_strategy_pullback_channel(payload['start_date'], payload['end_date'], config_path=payload.get('config_path'), param_grid=payload.get('param_grid'), base_params=payload.get('params'), rebuild_signals=payload.get('rebuild_signals', True), top_n=int(payload.get('top_n', 20) or 20), sort_by=payload.get('sort_by') or 'total_return_pct', progress_callback=progress, strategy_name=strategy_name)
    raise ValueError(f'unsupported strategy_name: {strategy_name}')


def _runner_strategy_signal(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        jm.set_progress(job_id, current=0, total=1, message='build strategy signal started')
        result = _dispatch_strategy_signal(engine, payload)
        jm.record_item(job_id, 1, 'strategy_signal', 'success', rows=int(result.get('signals', 0)), message='signal built', detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run


def _runner_strategy_backtest(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        def progress(msg: str):
            jm.set_progress(job_id, current=0, total=1, message=msg)
        result = _dispatch_strategy_backtest(engine, payload, progress=progress)
        jm.record_item(job_id, 1, 'strategy_backtest', 'success', rows=int(result.get('total_trades', 0)), message='backtest done', detail=result)
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run


def _runner_strategy_optimize(default_engine: LimitUpEngine):
    def _run(jm, job_id: str, payload: dict[str, Any]):
        engine = _engine(default_engine, payload.get('data_dir'))
        def progress(msg: str):
            jm.set_progress(job_id, current=0, total=1, message=msg)
        result = _dispatch_strategy_optimize(engine, payload, progress=progress)
        jm.record_item(job_id, 1, 'strategy_optimize', 'success', rows=int(result.get('total_combos', 0)), message='optimize done', detail={'top': result.get('results', [])[:5]})
        jm.set_progress(job_id, current=1, total=1, success_count=1, message='success')
        return result
    return _run

@router.post('/init')
def init(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, _payload(req).get('data_dir'))
    engine.paths.ensure()
    return ok_response({'duckdb_path': str(engine.paths.duckdb_path), 'root_dir': str(engine.paths.root_dir), 'schema_dir': str(engine.paths.schema_dir)})


@router.post('/build/pool')
def build_pool(req: BuildPoolReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    df = engine.build_limit_pool(symbols=req.symbols, start_date=req.start_date, end_date=req.end_date, include_broken=req.include_broken)
    return ok_response({'rows': int(len(df))})


@router.post('/build/pool/submit')
def build_pool_submit(req: BuildPoolReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_build_pool'
    job_id = jm.submit(job_type, _payload(req), _runner_build_pool(default_engine))
    return job_response(job_id, job_type)


@router.post('/build/next-day-labels')
def build_labels(req: BuildLabelReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    df = engine.build_next_day_labels(symbols=req.symbols, start_date=req.start_date, end_date=req.end_date)
    return ok_response({'rows': int(len(df))})


@router.post('/build/next-day-labels/submit')
def build_labels_submit(req: BuildLabelReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_build_labels'
    job_id = jm.submit(job_type, _payload(req), _runner_build_labels(default_engine))
    return job_response(job_id, job_type)


@router.post('/daily-run')
def daily_run(req: DailyRunReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.daily_run(req.trade_date, symbols=req.symbols, rebuild_window_days=req.rebuild_window_days, include_broken=req.include_broken))


@router.post('/daily-run/submit')
def daily_run_submit(req: DailyRunReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_daily_run'
    job_id = jm.submit(job_type, _payload(req), _runner_daily(default_engine))
    return job_response(job_id, job_type)


@router.post('/daban/sync/day')
def daban_sync_day(req: DabanDayReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.sync_daban_day(
        req.trade_date,
        apis=req.apis or 'core',
        ths_limit_types=req.ths_limit_types,
        continue_on_error=req.continue_on_error,
        sleep_sec=req.sleep_sec,
    ))


@router.post('/daban/sync/day/submit')
def daban_sync_day_submit(req: DabanDayReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_daban_sync_day'
    job_id = jm.submit(job_type, _payload(req), _runner_daban_day(default_engine))
    return job_response(job_id, job_type)


@router.post('/daban/sync/range')
def daban_sync_range(req: DabanRangeReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.sync_daban_range(
        req.start_date,
        req.end_date,
        apis=req.apis or 'core',
        ths_limit_types=req.ths_limit_types,
        continue_on_error=req.continue_on_error,
        sleep_sec=req.sleep_sec,
    ))


@router.post('/daban/sync/range/submit')
def daban_sync_range_submit(req: DabanRangeReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_daban_sync_range'
    job_id = jm.submit(job_type, _payload(req), _runner_daban_range(default_engine))
    return job_response(job_id, job_type)


@router.get('/daban/day/{trade_date}')
def daban_day(trade_date: str, limit: int = 500, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_daban_day(trade_date, limit=limit))




@router.post('/canonical/build/day')
def build_canonical_day(req: CanonicalDayReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.build_canonical_day(req.trade_date))


@router.post('/canonical/build/day/submit')
def build_canonical_day_submit(req: CanonicalDayReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_build_canonical_day'
    job_id = jm.submit(job_type, _payload(req), _runner_build_canonical_day(default_engine))
    return job_response(job_id, job_type)


@router.post('/canonical/build/range')
def build_canonical_range(req: CanonicalRangeReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.build_canonical_range(req.start_date, req.end_date))


@router.post('/canonical/build/range/submit')
def build_canonical_range_submit(req: CanonicalRangeReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_build_canonical_range'
    job_id = jm.submit(job_type, _payload(req), _runner_build_canonical_range(default_engine))
    return job_response(job_id, job_type)


@router.post('/research-pool/update/day')
def update_research_pool_day(req: ResearchPoolUpdateReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.update_research_pool_day(req.trade_date, build_canonical_if_missing=req.build_canonical_if_missing))


@router.post('/research-pool/update/day/submit')
def update_research_pool_day_submit(req: ResearchPoolUpdateReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_update_research_pool_day'
    job_id = jm.submit(job_type, _payload(req), _runner_update_research_pool_day(default_engine))
    return job_response(job_id, job_type)


@router.post('/research-pool/update/range')
def update_research_pool_range(req: ResearchPoolRangeReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.update_research_pool_range(req.start_date, req.end_date))


@router.post('/research-pool/update/range/submit')
def update_research_pool_range_submit(req: ResearchPoolRangeReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_update_research_pool_range'
    job_id = jm.submit(job_type, _payload(req), _runner_update_research_pool_range(default_engine))
    return job_response(job_id, job_type)


@router.post('/research-pool/evaluate/day')
def evaluate_research_pool_day(req: ResearchPoolEvaluateReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.evaluate_research_pool_day(req.trade_date, lookback=req.lookback, model_name=req.model_name, model_version=req.model_version))


@router.post('/research-pool/evaluate/day/submit')
def evaluate_research_pool_day_submit(req: ResearchPoolEvaluateReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_evaluate_research_pool_day'
    job_id = jm.submit(job_type, _payload(req), _runner_evaluate_research_pool_day(default_engine))
    return job_response(job_id, job_type)


@router.get('/research-pool')
def list_research_pool(stage: str | None = None, status: str | None = None, action_bias: str | None = None, focus_level: str | None = None, trade_date: str | None = None, active_only: bool = False, limit: int = 200, default_engine=Depends(get_limit_up_engine)):
    df = default_engine.list_research_pool(stage=stage, status=status, action_bias=action_bias, focus_level=focus_level, trade_date=trade_date, active_only=active_only, limit=limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.get('/research-pool/{symbol}')
def get_research_stock(symbol: str, event_limit: int = 100, as_of_date: str | None = None, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_research_stock(symbol, event_limit=event_limit, as_of_date=as_of_date))


@router.post('/research-pool/mark')
def mark_research(req: ResearchMarkReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.mark_research(
        req.symbol,
        status=req.status,
        stage=req.stage,
        reason=req.reason,
        action_bias=req.action_bias,
        focus_level=req.focus_level,
        manual_tags=req.manual_tags,
        manual_note=req.manual_note,
    ))


@router.post('/research-pool/promote-observe')
def promote_observe(req: ResearchPromoteReq, default_engine=Depends(get_limit_up_engine), observe=Depends(get_observe_service)):
    engine = _engine(default_engine, req.data_dir)
    symbol = str(req.symbol).zfill(6)
    ts = now_ts()
    existing = observe.db.fetch_one("SELECT id FROM watch_item WHERE symbol=? AND status='active' ORDER BY added_at DESC LIMIT 1", [symbol])
    if existing:
        watch_id = existing['id']
        observe.db.execute("UPDATE watch_item SET added_reason=?, watch_level=?, watch_name=?, updated_at=? WHERE id=?", [req.reason, req.watch_level, req.watch_name, ts, watch_id])
    else:
        watch_id = new_id('watch')
        observe.db.execute(
            "INSERT INTO watch_item(id, symbol, from_analysis_decision_id, watch_name, added_at, added_reason, status, watch_level, topic_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [watch_id, symbol, None, req.watch_name, ts, req.reason, 'active', req.watch_level, None, ts, ts],
        )
    try:
        observe.refresh_watch_metrics(watch_id)
    except Exception:
        pass
    row = engine.mark_promoted_to_observe(symbol, observe_item_id=watch_id, reason=req.reason)
    return ok_response({'watch_item_id': watch_id, 'research_pool': row})





def _float_or_none(value: Any) -> float | None:
    try:
        if value is None:
            return None
        f = float(value)
        if f != f:
            return None
        return f
    except Exception:
        return None


def _json_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            obj = json.loads(text)
            return obj if isinstance(obj, list) else [obj]
        except Exception:
            return [text]
    return [value]


def _safe_call(fn, default: Any) -> tuple[Any, str]:
    try:
        return fn(), ''
    except Exception as exc:
        return default, str(exc)


def _names(rows: list[dict[str, Any]], *keys: str, limit: int = 8) -> list[str]:
    out: list[str] = []
    for row in rows or []:
        val = None
        for key in keys:
            if row.get(key):
                val = row.get(key)
                break
        if val is None:
            continue
        text = str(val).strip()
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _four_dim_from_sources(
    *,
    symbol: str,
    end_date: str | None,
    strategy_name: str | None,
    limit_engine: LimitUpEngine,
    fundamentals_engine: Any,
    company_graph_engine: Any,
) -> dict[str, Any]:
    sym = str(symbol).zfill(6)
    research, research_error = _safe_call(lambda: limit_engine.get_research_stock(sym, event_limit=80, as_of_date=end_date), {'symbol': sym})
    kline, kline_error = _safe_call(lambda: limit_engine.get_stock_kline_detail(sym, end_date=end_date, lookback=180, strategy_name=strategy_name), {'symbol': sym, 'bars': [], 'summary': {}})
    snapshot, fundamental_error = _safe_call(lambda: fundamentals_engine.get_stock_snapshot(sym, as_of_date=end_date), None)
    company, company_error = _safe_call(lambda: company_graph_engine.get_company_profile(sym), None)

    pool = (research or {}).get('pool') or {}
    facts = (research or {}).get('facts') or []
    latest_fact = facts[0] if facts else {}
    summary = (kline or {}).get('summary') or {}
    name = pool.get('name') or latest_fact.get('name') or (kline or {}).get('name') or sym

    as_of = end_date or summary.get('trade_date') or latest_fact.get('trade_date') or pool.get('last_seen_date')
    dragon = limit_engine.repo.query_df(
        'SELECT * FROM fact_dragon_tiger_day WHERE symbol=? AND (? IS NULL OR CAST(trade_date AS VARCHAR)<=?) ORDER BY trade_date DESC LIMIT 10',
        [sym, as_of, as_of],
    ).to_dict(orient='records')
    seats = limit_engine.repo.query_df(
        'SELECT * FROM fact_dragon_tiger_seat WHERE symbol=? AND (? IS NULL OR CAST(trade_date AS VARCHAR)<=?) ORDER BY trade_date DESC LIMIT 30',
        [sym, as_of, as_of],
    ).to_dict(orient='records')
    latest_sector = latest_fact.get('latest_sector') or pool.get('latest_sector')
    sector_heat: list[dict[str, Any]] = []
    if latest_sector:
        sector_heat = limit_engine.repo.query_df(
            'SELECT * FROM fact_sector_heat_day WHERE sector_name=? AND (? IS NULL OR CAST(trade_date AS VARCHAR)<=?) ORDER BY trade_date DESC LIMIT 20',
            [latest_sector, as_of, as_of],
        ).to_dict(orient='records')

    close_above_ma20 = bool(summary.get('close_above_ma20'))
    ma20_slope_up = bool(summary.get('ma20_slope_up'))
    pct20 = _float_or_none(summary.get('pct20'))
    limit_count20 = int(summary.get('limit_up_count_20') or 0)
    technical_status = '通过' if close_above_ma20 and ma20_slope_up else ('观察' if close_above_ma20 or ma20_slope_up else '警惕')
    technical_bullets = [
        f"收盘价={summary.get('close')}，MA20={summary.get('ma20')}，站上MA20={close_above_ma20}，MA20上行={ma20_slope_up}",
        f"20日涨幅={pct20}%，60日涨幅={summary.get('pct60')}%，20日涨停次数={limit_count20}",
    ]
    if latest_fact:
        technical_bullets.append(f"最近涨停/触板：{latest_fact.get('trade_date')}，板数={latest_fact.get('board_count')}，状态={latest_fact.get('limit_status') or latest_fact.get('pool_type')}")

    open_times = _float_or_none(latest_fact.get('open_times'))
    seal_amount = _float_or_none(latest_fact.get('seal_amount'))
    turnover_rate = _float_or_none(latest_fact.get('turnover_rate'))
    net_buy = sum((_float_or_none(r.get('net_buy')) or 0.0) for r in dragon)
    capital_status = '通过' if latest_fact and (open_times is None or open_times <= 2) else ('观察' if latest_fact else '缺失')
    capital_bullets = [
        f"最近涨停资金：首次封板={latest_fact.get('first_limit_time')}，最后封板={latest_fact.get('last_limit_time')}，炸板={latest_fact.get('open_times')}，封单={latest_fact.get('seal_amount')}，换手={latest_fact.get('turnover_rate')}",
        f"龙虎榜近10条净买入合计={net_buy:.0f}，龙虎榜记录={len(dragon)}，席位记录={len(seats)}",
    ]

    fundamental_status = '缺失'
    fundamental_bullets: list[str] = []
    if snapshot:
        risk = _float_or_none(snapshot.get('financial_risk_score'))
        audit_risk = bool(snapshot.get('audit_risk_flag'))
        warnings = _json_list(snapshot.get('warning_flags_json')) or snapshot.get('warning_flags') or []
        fundamental_status = '警惕' if audit_risk or (risk is not None and risk >= 0.65) or len(warnings) >= 3 else '通过'
        fundamental_bullets = [
            str(snapshot.get('summary_short') or '').strip(),
            f"成长={snapshot.get('growth_score')}，质量={snapshot.get('quality_score')}，现金流质量={snapshot.get('cashflow_quality_score')}，财务风险={snapshot.get('financial_risk_score')}",
            f"营收同比={snapshot.get('revenue_yoy')}，净利同比={snapshot.get('netprofit_yoy')}，ROE={snapshot.get('roe')}，资产负债率={snapshot.get('debt_to_assets')}",
            f"审计意见={snapshot.get('audit_result')}，审计风险={snapshot.get('audit_risk_flag')}，下一财报预计披露={snapshot.get('next_report_pre_date')}",
        ]
    elif fundamental_error:
        fundamental_bullets = [f"未找到 fundamentals snapshot：{fundamental_error}"]

    company = company or {}
    themes = _names(company.get('themes') or [], 'theme_name', limit=12)
    industries = _names(company.get('industries') or [], 'industry_name', 'index_name', 'l1_name', 'l2_name', 'l3_name', limit=8)
    products = _names((company.get('products') or []) + (company.get('business_segments') or []), 'product_name', 'bz_item', 'item_name', limit=10)
    docs = company.get('docs') or []
    latest_docs = docs[:8]
    catalyst_status = '通过' if latest_sector or themes or latest_docs else '缺失'
    catalyst_bullets = [
        f"最新板块/题材={latest_sector or ''}，板块热度记录={len(sector_heat)}",
        f"概念/事件标签：{' / '.join(themes[:8]) if themes else '暂无'}",
        f"行业：{' / '.join(industries[:5]) if industries else '暂无'}；主营：{' / '.join(products[:5]) if products else '暂无'}",
        f"近期公告记录={len(latest_docs)}",
    ]
    if company_error:
        catalyst_bullets.append(f"company_graph 读取提示：{company_error}")

    checklist = [
        {'dimension': '基本面', 'status': fundamental_status, 'evidence': fundamental_bullets[:3]},
        {'dimension': 'K线趋势', 'status': technical_status, 'evidence': technical_bullets[:3]},
        {'dimension': '资金面', 'status': capital_status, 'evidence': capital_bullets[:3]},
        {'dimension': '消息题材', 'status': catalyst_status, 'evidence': catalyst_bullets[:3]},
    ]
    pass_count = sum(1 for item in checklist if item['status'] == '通过')
    warn_count = sum(1 for item in checklist if item['status'] == '警惕')
    missing_count = sum(1 for item in checklist if item['status'] == '缺失')
    if pass_count >= 3 and warn_count == 0:
        overall = '强匹配'
    elif pass_count >= 2 and warn_count <= 1:
        overall = '可观察'
    elif missing_count >= 2:
        overall = '信息不足'
    else:
        overall = '谨慎'

    return {
        'symbol': sym,
        'name': name,
        'as_of_date': as_of,
        'overall': {'status': overall, 'pass_count': pass_count, 'warn_count': warn_count, 'missing_count': missing_count},
        'checklist': checklist,
        'technical': {'status': technical_status, 'summary': summary, 'bullets': technical_bullets, 'kline_error': kline_error},
        'capital': {'status': capital_status, 'latest_fact': latest_fact, 'dragon_tiger': dragon, 'seats': seats, 'bullets': capital_bullets},
        'fundamental': {'status': fundamental_status, 'snapshot': snapshot, 'bullets': fundamental_bullets, 'error': fundamental_error},
        'catalyst': {'status': catalyst_status, 'latest_sector': latest_sector, 'sector_heat': sector_heat, 'themes': themes, 'industries': industries, 'products': products, 'docs': latest_docs, 'bullets': catalyst_bullets, 'error': company_error},
        'research': research,
        'strategy_signals': (kline or {}).get('strategy_signals') or [],
    }


def _contains_any(text: Any, keywords: list[str]) -> bool:
    s = str(text or '')
    return any(k in s for k in keywords)


def _classify_doc_type(title: Any) -> str:
    t = str(title or '')
    rules = [
        ('业绩预告', ['业绩预告', '业绩预计', '盈利预告']),
        ('业绩快报', ['业绩快报']),
        ('定期报告', ['年度报告', '半年度报告', '季度报告', '一季报', '三季报']),
        ('重大合同/订单', ['重大合同', '中标', '订单', '合作协议', '框架协议', '采购合同', '销售合同']),
        ('并购重组', ['重组', '收购', '并购', '发行股份购买资产', '资产购买']),
        ('定增融资', ['定向增发', '非公开发行', '向特定对象发行', '募集资金']),
        ('回购增持', ['回购', '增持']),
        ('减持风险', ['减持', '减持计划']),
        ('股权激励', ['股权激励', '员工持股']),
        ('风险提示', ['风险提示', '异常波动', '监管函', '问询函', '处罚', '立案']),
        ('分红', ['权益分派', '利润分配', '分红', '派息']),
    ]
    for label, keys in rules:
        if _contains_any(t, keys):
            return label
    return '一般公告'


def _doc_importance(doc_type: str) -> int:
    return {
        '重大合同/订单': 85,
        '并购重组': 85,
        '业绩预告': 75,
        '业绩快报': 70,
        '定增融资': 65,
        '股权激励': 60,
        '回购增持': 60,
        '风险提示': 55,
        '定期报告': 45,
        '减持风险': 35,
        '分红': 40,
        '一般公告': 25,
    }.get(doc_type, 25)


def _value_text(value: Any) -> str:
    if value is None:
        return ''
    try:
        if pd.isna(value):
            return ''
    except Exception:
        pass
    return str(value).strip()


def _sum_numeric(rows: list[dict[str, Any]], key: str) -> float:
    total = 0.0
    for row in rows or []:
        v = _float_or_none(row.get(key))
        if v is not None:
            total += v
    return total


def _latest_limit_reason(limit_engine: LimitUpEngine, symbol: str, as_of: str | None) -> dict[str, Any]:
    return limit_engine.repo.query_df(
        'SELECT * FROM fact_limit_stock_day WHERE symbol=? AND (? IS NULL OR CAST(trade_date AS VARCHAR)<=?) ORDER BY trade_date DESC LIMIT 1',
        [symbol, as_of, as_of],
    ).to_dict(orient='records')[:1]


def _stock_catalyst_detail(
    *,
    symbol: str,
    end_date: str | None,
    limit_engine: LimitUpEngine,
    company_graph_engine: Any,
) -> dict[str, Any]:
    sym = str(symbol).zfill(6)
    research, research_error = _safe_call(lambda: limit_engine.get_research_stock(sym, event_limit=50, as_of_date=end_date), {'symbol': sym})
    company, company_error = _safe_call(lambda: company_graph_engine.get_company_profile(sym), {})
    pool = (research or {}).get('pool') or {}
    facts = (research or {}).get('facts') or []
    latest_fact = facts[0] if facts else {}
    as_of = end_date or latest_fact.get('trade_date') or pool.get('last_seen_date') or pool.get('last_limit_date')
    if not latest_fact:
        latest_rows = _latest_limit_reason(limit_engine, sym, as_of)
        latest_fact = latest_rows[0] if latest_rows else {}
    name = pool.get('name') or latest_fact.get('name') or sym

    company = company or {}
    company_node = company.get('company') or {}
    themes = company.get('themes') or []
    theme_concepts = company.get('theme_concepts') or []
    theme_events = company.get('theme_events') or []
    theme_industries = company.get('theme_industries') or []
    theme_styles = company.get('theme_styles') or []
    theme_indices = company.get('theme_indices') or []
    theme_regions = company.get('theme_regions') or []
    theme_markets = company.get('theme_markets') or []
    industries = company.get('industries') or []
    products = company.get('products') or []
    business_segments = company.get('business_segments') or []
    regions = company.get('regions') or []
    mainbz = company.get('mainbz') or []
    docs = company.get('docs') or []

    # Enrich announcement rows with doc_type / importance.
    enriched_docs: list[dict[str, Any]] = []
    doc_type_counts: dict[str, int] = {}
    catalyst_docs: list[dict[str, Any]] = []
    risk_docs: list[dict[str, Any]] = []
    for d in docs:
        item = dict(d)
        doc_type = _classify_doc_type(item.get('title'))
        item['doc_type'] = doc_type
        item['importance_score'] = _doc_importance(doc_type)
        doc_type_counts[doc_type] = doc_type_counts.get(doc_type, 0) + 1
        enriched_docs.append(item)
        if doc_type in {'重大合同/订单', '并购重组', '业绩预告', '业绩快报', '定增融资', '股权激励', '回购增持'}:
            catalyst_docs.append(item)
        if doc_type in {'减持风险', '风险提示'}:
            risk_docs.append(item)

    latest_sector = latest_fact.get('latest_sector') or pool.get('latest_sector')
    reason = latest_fact.get('reason') or pool.get('latest_reason') or ''
    tags = latest_fact.get('tags') or pool.get('latest_tags') or ''
    sector_heat: list[dict[str, Any]] = []
    sector_stocks: list[dict[str, Any]] = []
    if latest_sector:
        sector_heat = limit_engine.repo.query_df(
            'SELECT * FROM fact_sector_heat_day WHERE sector_name=? AND (? IS NULL OR CAST(trade_date AS VARCHAR)<=?) ORDER BY trade_date DESC LIMIT 20',
            [latest_sector, as_of, as_of],
        ).to_dict(orient='records')
        try:
            sector_stocks = (limit_engine.get_sector_stocks(latest_sector, trade_date=as_of, lookback=20, limit=80) or {}).get('items') or []
        except Exception:
            sector_stocks = []

    names_concepts = _names(theme_concepts, 'theme_name', limit=20)
    names_events = _names(theme_events, 'theme_name', limit=20)
    names_industries = _names(industries, 'industry_name', 'theme_name', 'index_name', 'l3_name', 'l2_name', 'l1_name', limit=12)
    names_products = _names(products + business_segments, 'product_name', 'bz_item', 'item_name', 'theme_name', limit=16)
    names_markets = _names(theme_markets, 'theme_name', limit=12)
    names_styles = _names(theme_styles, 'theme_name', limit=12)
    names_indices = _names(theme_indices, 'theme_name', limit=12)
    names_regions = _names(theme_regions, 'theme_name', limit=12)

    # Consistency: whether涨停原因/板块 can be cross-confirmed by company graph labels/products.
    graph_terms = names_concepts + names_events + names_industries + names_products + names_regions
    reason_text = f'{latest_sector} {reason} {tags}'
    matched_terms = [x for x in graph_terms if x and (str(x) in reason_text or reason_text.find(str(x)) >= 0)]
    if not matched_terms:
        # fuzzy reverse contains for longer reason strings
        matched_terms = [x for x in graph_terms if x and any(part and part in str(x) for part in str(reason_text).replace('/', ' ').replace('，', ' ').split())][:8]

    heat_latest = sector_heat[0] if sector_heat else {}
    heat_score = _float_or_none(heat_latest.get('hot_score')) or 0.0
    heat_count = _float_or_none(heat_latest.get('limit_up_count')) or 0.0
    count_change = None
    if len(sector_heat) >= 2:
        a = _float_or_none(sector_heat[0].get('limit_up_count')) or 0.0
        b = _float_or_none(sector_heat[1].get('limit_up_count')) or 0.0
        count_change = a - b

    scores = {
        'reason_score': 80 if reason else 30,
        'theme_score': min(100, 30 + 8 * len(names_concepts) + 10 * len(names_events)),
        'sector_score': min(100, 30 + heat_count * 8 + max(0, count_change or 0) * 8),
        'announcement_score': min(100, max([d.get('importance_score', 0) for d in enriched_docs] or [0]) + min(20, len(catalyst_docs) * 5)),
        'graph_score': min(100, 30 + 8 * len(names_products) + 6 * len(names_industries) + 10 * len(matched_terms)),
    }
    catalyst_score = round(
        0.25 * scores['reason_score']
        + 0.20 * scores['theme_score']
        + 0.20 * scores['sector_score']
        + 0.20 * scores['announcement_score']
        + 0.15 * scores['graph_score'],
        2,
    )
    if risk_docs:
        catalyst_score = max(0.0, catalyst_score - min(20, len(risk_docs) * 8))

    if catalyst_score >= 75 and len(matched_terms) >= 1:
        quality = '强催化'
        status = '通过'
    elif catalyst_score >= 60:
        quality = '可跟踪'
        status = '观察'
    elif reason or names_concepts or enriched_docs:
        quality = '信息一般'
        status = '观察'
    else:
        quality = '缺失'
        status = '缺失'
    if risk_docs and status == '通过':
        status = '警惕'
        quality = '有风险公告'

    checklist = [
        {
            'name': '涨停原因清晰',
            'status': '通过' if reason else '缺失',
            'score': scores['reason_score'],
            'evidence': [f'涨停原因：{reason}', f'标签：{tags}'],
        },
        {
            'name': '题材可验证',
            'status': '通过' if matched_terms else ('观察' if names_concepts or names_events else '缺失'),
            'score': scores['theme_score'],
            'evidence': [f'匹配项：{" / ".join(matched_terms[:8]) if matched_terms else "暂无"}', f'概念：{" / ".join(names_concepts[:8]) if names_concepts else "暂无"}', f'事件：{" / ".join(names_events[:6]) if names_events else "暂无"}'],
        },
        {
            'name': '板块热度支持',
            'status': '通过' if heat_count >= 3 else ('观察' if latest_sector else '缺失'),
            'score': scores['sector_score'],
            'evidence': [f'板块：{latest_sector or ""}', f'最新涨停数：{heat_count}', f'较前日变化：{count_change}'],
        },
        {
            'name': '公告催化',
            'status': '通过' if catalyst_docs else ('警惕' if risk_docs else ('观察' if enriched_docs else '缺失')),
            'score': scores['announcement_score'],
            'evidence': [f'催化公告：{len(catalyst_docs)}', f'风险公告：{len(risk_docs)}', f'公告类型：{doc_type_counts}'],
        },
        {
            'name': '主营/行业映射',
            'status': '通过' if names_products or names_industries else '缺失',
            'score': scores['graph_score'],
            'evidence': [f'主营/产品：{" / ".join(names_products[:6]) if names_products else "暂无"}', f'行业：{" / ".join(names_industries[:6]) if names_industries else "暂无"}'],
        },
    ]

    timeline: list[dict[str, Any]] = []
    if latest_fact:
        timeline.append({'date': latest_fact.get('trade_date'), 'type': 'limit_up', 'title': f'涨停/触板：{reason or tags}', 'importance': 70})
    for d in enriched_docs[:20]:
        timeline.append({'date': d.get('ann_date') or d.get('publish_time'), 'type': 'announcement', 'title': d.get('title'), 'doc_type': d.get('doc_type'), 'importance': d.get('importance_score'), 'pdf_status': d.get('pdf_status'), 'pdf_path': d.get('pdf_path')})
    timeline = sorted(timeline, key=lambda x: str(x.get('date') or ''), reverse=True)

    return {
        'symbol': sym,
        'name': name,
        'as_of_date': as_of,
        'status': status,
        'quality_level': quality,
        'catalyst_score': catalyst_score,
        'score_detail': scores,
        'summary': {
            'latest_sector': latest_sector,
            'latest_reason': reason,
            'latest_tags': tags,
            'sector_heat_score': heat_score,
            'sector_limit_up_count': heat_count,
            'sector_count_change': count_change,
            'matched_terms': matched_terms[:12],
            'catalyst_doc_count': len(catalyst_docs),
            'risk_doc_count': len(risk_docs),
            'doc_type_counts': doc_type_counts,
        },
        'checklist': checklist,
        'company': company_node,
        'theme_groups': {
            'concepts': names_concepts,
            'events': names_events,
            'industries': _names(theme_industries, 'theme_name', limit=20),
            'styles': names_styles,
            'indices': names_indices,
            'regions': names_regions,
            'markets': names_markets,
        },
        'industries': industries,
        'products': products,
        'business_segments': business_segments,
        'regions': regions,
        'mainbz': mainbz,
        'announcements': enriched_docs,
        # Compatibility aliases for the independent v4.9.4 desktop renderer.
        'docs': enriched_docs,
        'graph': {
            'themes': names_concepts + names_events, 'industries': industries,
            'products': products, 'business_segments': business_segments,
        },
        'catalyst_announcements': catalyst_docs,
        'risk_announcements': risk_docs,
        'sector_heat': sector_heat,
        'sector_stocks': sector_stocks,
        'timeline': timeline,
        'research_error': research_error,
        'company_error': company_error,
    }


@router.post('/strategy/signal/build')
def strategy_signal_build(req: StrategySignalReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(_dispatch_strategy_signal(engine, _payload(req)))


@router.post('/strategy/signal/build/submit')
def strategy_signal_build_submit(req: StrategySignalReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = f"limit_up_strategy_signal_{req.strategy_name}"
    job_id = jm.submit(job_type, _payload(req), _runner_strategy_signal(default_engine))
    return job_response(job_id, job_type)


@router.get('/strategy/signals')
def strategy_signals(strategy_name: str = '1to2_v1', trade_date: str | None = None, min_score: float | None = None, signal_level: str | None = None, limit: int = 200, default_engine=Depends(get_limit_up_engine)):
    df = default_engine.list_strategy_signals(strategy_name=strategy_name, trade_date=trade_date, min_score=min_score, signal_level=signal_level, limit=limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.post('/strategy/backtest')
def strategy_backtest(req: StrategyBacktestReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(_dispatch_strategy_backtest(engine, _payload(req)))


@router.post('/strategy/backtest/submit')
def strategy_backtest_submit(req: StrategyBacktestReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = f"limit_up_strategy_backtest_{req.strategy_name}"
    job_id = jm.submit(job_type, _payload(req), _runner_strategy_backtest(default_engine))
    return job_response(job_id, job_type)


@router.post('/strategy/optimize')
def strategy_optimize(req: StrategyOptimizeReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(_dispatch_strategy_optimize(engine, _payload(req)))


@router.post('/strategy/optimize/submit')
def strategy_optimize_submit(req: StrategyOptimizeReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = f"limit_up_strategy_optimize_{req.strategy_name}"
    job_id = jm.submit(job_type, _payload(req), _runner_strategy_optimize(default_engine))
    return job_response(job_id, job_type)


@router.get('/strategy/backtest/runs')
def strategy_backtest_runs(strategy_name: str | None = None, limit: int = 20, default_engine=Depends(get_limit_up_engine)):
    df = default_engine.list_strategy_backtest_runs(strategy_name=strategy_name, limit=limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.get('/strategy/backtest/{run_id}')
def strategy_backtest_show(run_id: str, limit: int = 200, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_strategy_backtest(run_id, limit=limit))





@router.get('/day-ladder')
def day_ladder_detail(
    trade_date: str,
    include_open_board: bool = True,
    include_limit_down: bool = False,
    limit: int = 5000,
    default_engine=Depends(get_limit_up_engine),
):
    return ok_response(default_engine.get_day_ladder_detail(
        trade_date=trade_date,
        include_open_board=include_open_board,
        include_limit_down=include_limit_down,
        limit=limit,
    ))


@router.get('/limit-history')
def limit_history_samples(
    end_date: str,
    lookback: int = 120,
    min_limit_count: int = 1,
    min_board_count: int = 1,
    keyword: str | None = None,
    sector: str | None = None,
    reason_keyword: str | None = None,
    focus_level: str | None = None,
    limit: int = 1000,
    default_engine=Depends(get_limit_up_engine),
):
    return ok_response(default_engine.query_limit_history_samples(
        end_date=end_date,
        lookback=lookback,
        min_limit_count=min_limit_count,
        min_board_count=min_board_count,
        keyword=keyword,
        sector=sector,
        reason_keyword=reason_keyword,
        focus_level=focus_level,
        limit=limit,
    ))


@router.get('/market/brief')
def market_brief(trade_date: str, top_n: int = 12, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_market_brief(trade_date, top_n=top_n))


@router.get('/sector-heat')
def sector_heat(trade_date: str, lookback: int = 20, limit: int = 80, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_sector_heat(trade_date, lookback=lookback, limit=limit))


@router.get('/sector-stocks')
def sector_stocks(sector_name: str, trade_date: str | None = None, lookback: int = 20, limit: int = 200, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_sector_stocks(sector_name, trade_date=trade_date, lookback=lookback, limit=limit))




@router.get('/stock/{symbol}/catalyst')
def stock_catalyst(
    symbol: str,
    end_date: str | None = None,
    default_engine=Depends(get_limit_up_engine),
    company_graph_engine=Depends(get_company_graph_engine),
):
    return ok_response(_stock_catalyst_detail(
        symbol=symbol,
        end_date=end_date,
        limit_engine=default_engine,
        company_graph_engine=company_graph_engine,
    ))

@router.get('/stock/{symbol}/capital')
def stock_capital(symbol: str, end_date: str | None = None, lookback: int = 60, seat_limit: int = 80, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_stock_capital_detail(symbol, end_date=end_date, lookback=lookback, seat_limit=seat_limit))

@router.get('/stock/{symbol}/four-dim')
def stock_four_dim(
    symbol: str,
    end_date: str | None = None,
    strategy_name: str | None = None,
    default_engine=Depends(get_limit_up_engine),
    fundamentals_engine=Depends(get_fundamentals_engine),
    company_graph_engine=Depends(get_company_graph_engine),
):
    return ok_response(_four_dim_from_sources(
        symbol=symbol,
        end_date=end_date,
        strategy_name=strategy_name,
        limit_engine=default_engine,
        fundamentals_engine=fundamentals_engine,
        company_graph_engine=company_graph_engine,
    ))

@router.get('/stock/{symbol}/kline')
def stock_kline(symbol: str, end_date: str | None = None, lookback: int = 160, strategy_name: str | None = None, default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_stock_kline_detail(symbol, end_date=end_date, lookback=lookback, strategy_name=strategy_name))


@router.post('/theme/import-csv')
def import_theme_csv(req: ThemeImportReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    df = engine.import_theme_mapping_csv(req.csv_path)
    return ok_response({'rows': int(len(df))})


@router.get('/theme/list')
def list_theme_mapping(trade_date: str | None = None, theme_name: str | None = None, limit: int = 200, default_engine=Depends(get_limit_up_engine)):
    return ok_response({'items': default_engine.list_theme_mapping(trade_date=trade_date, theme_name=theme_name, limit=limit).to_dict(orient='records')})


@router.get('/pool/{trade_date}')
def list_pool(trade_date: str, limit: int = 100, default_engine=Depends(get_limit_up_engine)):
    df = default_engine.list_pool(trade_date, limit=limit)
    return ok_response({'items': df.to_dict(orient='records')})


@router.get('/ladder/{trade_date}')
def ladder(trade_date: str, group_by: str = 'board', default_engine=Depends(get_limit_up_engine)):
    return ok_response({'text': default_engine.ladder(trade_date, group_by=group_by)})


@router.get('/status')
def status(default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_status())


@router.post('/schema/export')
def export_schema(req: BaseSubsystemRequest | None = None, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, _payload(req).get('data_dir'))
    engine.export_schema()
    return ok_response({'schema_dir': str(engine.paths.schema_dir)})


@router.post('/decision')
def decide(req: DecideReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.decide(req.trade_date, req.symbol, req.decision_status, req.decision_reason, req.manual_score, req.action_plan))


@router.post('/note')
def note(req: NoteReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.note(req.trade_date, req.symbol, req.title, req.thesis, req.risk_points, req.conclusion, req.rating, req.action_plan))


@router.post('/eval/day')
def eval_day(req: EvalReq, default_engine=Depends(get_limit_up_engine)):
    engine = _engine(default_engine, req.data_dir)
    return ok_response(engine.evaluate_day(req.trade_date, req.positive_rule))


@router.post('/eval/day/submit')
def eval_day_submit(req: EvalReq, default_engine=Depends(get_limit_up_engine), jm=Depends(get_job_manager)):
    job_type = 'limit_up_eval_day'
    job_id = jm.submit(job_type, _payload(req), _runner_eval_day(default_engine))
    return job_response(job_id, job_type)


@router.get('/eval/summary/{trade_date}')
def eval_summary(trade_date: str, positive_rule: str = 'high_7', default_engine=Depends(get_limit_up_engine)):
    return ok_response(default_engine.get_eval_summary(trade_date, positive_rule))


@router.get('/eval/missed/{trade_date}')
def list_missed(trade_date: str, positive_rule: str = 'high_7', default_engine=Depends(get_limit_up_engine)):
    return ok_response({'items': default_engine.list_missed(trade_date, positive_rule).to_dict(orient='records')})
