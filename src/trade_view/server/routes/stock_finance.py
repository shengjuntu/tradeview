from datetime import datetime, timedelta, timezone
from functools import partial
import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from trade_view.common.symbols import normalize_ts_code
from trade_view.fundamentals.quarterly import JOB, QUARTERS, TABLES, QuarterlyStore, cells, period_key, run_quarterly
from trade_view.server.jobs import ActiveJobConflict
from trade_view.server.utils import job_response, ok_response

router = APIRouter()


class FinanceRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    period: str
    tables: list[Literal['income','balancesheet','cashflow','fina_indicator']] = Field(default_factory=lambda:list(TABLES), min_length=1, max_length=4)
    scope: Literal['market','symbols']
    symbols: list[str] = Field(default_factory=list, max_length=300)


def _store(request):
    return QuarterlyStore(request.app.state.cfg.data_dir)


def _latest_period():
    today = datetime.now(timezone(timedelta(hours=8))).date()
    quarter = (today.month - 1) // 3
    return str(today.year if quarter else today.year - 1) + QUARTERS[quarter - 1]


def _codes(symbols):
    codes = sorted({normalize_ts_code(s) for s in symbols.split(',') if s.strip()})
    if len(codes) > 300:
        raise ValueError('每次最多选择 300 只股票。')
    return codes


@router.get('/coverage')
def coverage(request: Request, period: str | None = None, symbols: str = Query('',max_length=3500),
             tables: str = Query('', max_length=100)):
    period = period_key(period) if period else _latest_period()
    codes = _codes(symbols)
    selected = sorted(set(tables.split(','))) if tables else []
    if any(table not in TABLES for table in selected):
        raise ValueError('未知财报类型。')
    result = _store(request).coverage(period, codes)
    manager = request.app.state.job_manager
    # Match the submitted scope, including exact symbol and statement sets.
    # Scanning the jobs index from newest avoids bringing unrelated job results into the response.
    query = """SELECT job_id FROM system_job WHERE job_type=? AND json_extract(payload_json,'$.period')=?
               AND json_extract(payload_json,'$.symbols')=?"""
    args = [JOB, period, json.dumps(codes, separators=(',', ':'))]
    if selected:
        query += " AND json_extract(payload_json,'$.tables')=?"
        args.append(json.dumps(selected, separators=(',', ':')))
    latest = manager.db.fetch_one(query + ' ORDER BY rowid DESC LIMIT 1', args)
    job = manager.get_job(latest['job_id']) if latest else None
    if selected:
        result['attempts'] = [item for item in result['attempts'] if item['dataset'] in selected]
    if job:
        result['latest_job'] = {k:job[k] for k in ('job_id','status','result','payload','message','current_item','progress_current','progress_total')}
        result['latest_job']['payload'] = {k:v for k,v in (job.get('payload') or {}).items() if k != 'completed'}
    result['configured'] = request.app.state.collection_service.client.configured
    return ok_response(result)


@router.get('/reports')
def reports(request: Request, period: str, table: str='income', symbols: str = Query('', max_length=3500),
            limit:int=Query(30,ge=1,le=100),offset:int=Query(0,ge=0)):
    return ok_response(_store(request).reports(period_key(period),table,_codes(symbols),limit,offset))


def _submit(request, payload):
    state = request.app.state
    runner = partial(run_quarterly,_store(request),state.collection_service.client)
    try:
        job_id = state.job_manager.submit(JOB,payload,runner,reuse_active=True)
    except ActiveJobConflict:
        raise HTTPException(409,'另一个季度财报任务正在运行，请在任务结束后提交。') from None
    return job_response(job_id,JOB,(state.job_manager.get_job(job_id) or {}).get('status','queued'))


@router.post('/sync',status_code=202)
def sync(request: Request, body: FinanceRequest):
    codes = sorted({normalize_ts_code(s) for s in body.symbols})
    if (body.scope == 'symbols') != bool(codes):
        raise ValueError('指定股票时请输入股票代码，全市场模式请留空股票列表。')
    payload = {'period': period_key(body.period), 'tables': sorted(set(body.tables)), 'symbols': codes}
    return _submit(request,payload)


@router.post('/retry/{job_id}',status_code=202)
def retry(request: Request, job_id:str):
    old = request.app.state.job_manager.get_job(job_id)
    if not old or old['job_type'] != JOB:
        raise HTTPException(404,'未找到季度财报任务。')
    if old['status'] in {'queued','running'}:
        return job_response(job_id,JOB,old['status'])
    payload = dict(old['payload'])
    done = {tuple(x) for x in payload.get('completed',[])} | _store(request).finished(job_id)
    if done == set(cells(payload)):
        raise HTTPException(409,'此任务的全部请求均已成功。重新采集可查找新披露或修订。')
    payload['completed'] = sorted(done)
    return _submit(request,payload)
