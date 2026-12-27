import json
from datetime import date, datetime

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from trade_view.server.contracts import install_api_contract
from trade_view.server.utils import ok_response, to_jsonable


def test_strict_json_handles_missing_numpy_and_dates():
    value = {'a': np.float64('nan'), 'b': np.float32('inf'), 'c': float('-inf'),
             'd': pd.NaT, 'e': pd.NA, 'day': date(2026, 1, 1), 'ts': datetime(2026, 1, 1)}
    result = to_jsonable(value)
    assert [result[k] for k in ('a', 'b', 'c', 'd', 'e')] == [None] * 5
    assert result['day'] == '2026-01-01'
    json.dumps(result, allow_nan=False)
    assert ok_response(0)['data'] == 0
    assert ok_response([])['data'] == []
    assert ok_response(pd.DataFrame({'x': [np.nan]}))['data'] == [{'x': None}]


def contract_app():
    app = FastAPI()
    install_api_contract(app)
    @app.get('/ok')
    def good(): return ok_response({'answer': 42})
    @app.get('/bad')
    def bad(): raise HTTPException(404, 'missing item')
    @app.get('/validate')
    def validate(number: int): return number
    @app.get('/explode')
    def explode(): raise RuntimeError('private diagnostics not for HTTP clients')
    return app


def test_errors_and_request_id_have_one_contract():
    client = TestClient(contract_app(), raise_server_exceptions=False)
    result = client.get('/bad', headers={'X-Request-ID': 'integration-1'})
    assert result.status_code == 404
    assert result.json()['ok'] is False
    assert result.json()['error']['code'] == 'http_404'
    assert result.json()['request_id'] == 'integration-1'
    assert result.headers['X-Request-ID'] == 'integration-1'
    result = client.get('/validate?number=sensitive-raw-input')
    assert result.status_code == 422
    assert 'sensitive-raw-input' not in result.text
    result = client.get('/explode')
    assert result.status_code == 500
    assert 'private diagnostics' not in result.text
    assert result.json()['error']['code'] == 'internal_error'
    assert client.get('/ok').json()['data']['answer'] == 42


def test_http_error_redacts_configured_credential(monkeypatch):
    monkeypatch.setenv('TUSHARE_TOKEN', 'synthetic-secret-987')
    app = FastAPI()
    install_api_contract(app)
    @app.get('/error')
    def error(): raise HTTPException(400, 'Rejected synthetic-secret-987')
    result = TestClient(app).get('/error')
    assert 'synthetic-secret-987' not in result.text


def test_legacy_job_interruption_mapping_keeps_v1_status():
    from starlette.requests import Request
    from trade_view.server.routes.jobs import _client_job
    job = {'job_id': 'old', 'status': 'interrupted', 'terminal': True}
    legacy = Request({'type': 'http', 'path': '/api/jobs/old', 'headers': []})
    versioned = Request({'type': 'http', 'path': '/api/v1/jobs/old', 'headers': []})
    assert _client_job(legacy, job)['status'] == 'failed'
    assert _client_job(legacy, job)['original_status'] == 'interrupted'
    assert _client_job(versioned, job)['status'] == 'interrupted'
