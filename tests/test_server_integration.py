"""Exercise real FastAPI, DuckDB, SQLite, worker and projection without network."""
import json
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest
import requests
from fastapi.testclient import TestClient

from trade_view import __version__
from trade_view.server.app import create_app


class FixtureTushare:
    def query(self, api_name, **params):
        day = params.get('trade_date', '20261109')
        if api_name == 'stock_basic':
            if params.get('exchange') != 'SZSE' or params.get('list_status', 'L') != 'L':
                return pd.DataFrame()
            return pd.DataFrame([dict(ts_code='000001.SZ',symbol='000001',name='测试股票',exchange='SZSE',list_status='L',list_date='19910403')])
        if api_name == 'trade_cal':
            return pd.DataFrame([dict(exchange=params.get('exchange','SSE'),cal_date=d.strftime('%Y%m%d'),is_open=int(d.weekday()<5),pretrade_date='20261106') for d in pd.date_range(params['start_date'],params['end_date'])])
        base = dict(ts_code='000001.SZ',trade_date=day)
        if api_name == 'daily':
            return pd.DataFrame([{**base,'open':10.,'high':11.,'low':9.,'close':10.5,'pre_close':10.,'change':.5,'pct_chg':5.,'vol':100.,'amount':10.}])
        if api_name == 'daily_basic':
            return pd.DataFrame([{**base,'close':10.5,'turnover_rate':1.5,'circ_mv':1200.}])
        if api_name == 'adj_factor':
            return pd.DataFrame([{**base,'adj_factor':1.2}])
        if api_name == 'stk_limit':
            return pd.DataFrame([{**base,'up_limit':11.,'down_limit':9.,'pre_close':10.}])
        return pd.DataFrame()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv('TRADE_VIEW_API_KEY',raising=False)
    cfg=tmp_path/'settings.yaml'
    cfg.write_text(f'paths:\n  data_dir: {tmp_path / "data"}\n  outputs_dir: {tmp_path / "outputs"}\ncollection:\n  request_interval: 0\n  retries: 0\n',encoding='utf-8')
    return create_app(str(cfg),collection_client=FixtureTushare())


def wait_job(client,job_id):
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        response=client.get('/api/v1/jobs/'+job_id)
        assert response.status_code==200,response.text
        job=response.json()['data']
        if job['terminal']:
            return job
        time.sleep(.02)
    raise AssertionError('worker did not complete')


def test_console_health_catalog_and_errors(app):
    with TestClient(app) as client:
        assert client.get('/').status_code==200
        assert client.get('/static/console.css').status_code==200
        assert client.get('/static/console.js').status_code==200
        for prefix in ('/api','/api/v1'):
            health=client.get(prefix+'/system/health')
            assert health.status_code==200,health.text
            assert health.json()['data']['version']==__version__
        catalog=client.get('/api/v1/collection/catalog').json()['data']['items']
        assert {'daily','adj_factor','trade_cal','stock_basic','daily_basic','stk_limit'} <= {row['name'] for row in catalog}
        assert client.get('/openapi.json').json()['info']['version']==__version__
        invalid=client.post('/api/v1/collection/pipeline',json={'start_date':'bad','end_date':'20261109'})
        assert invalid.status_code==422
        assert invalid.json()['ok'] is False and invalid.headers['X-Request-ID']


def test_pipeline_real_worker_and_legacy_data(app):
    with TestClient(app) as client:
        body={'profile':'market_core','start_date':'20261109','end_date':'20261109','idempotency_key':'integration-day'}
        response=client.post('/api/v1/collection/pipeline',json=body)
        assert response.status_code==202,response.text
        job_id=response.json()['data']['job']['job_id']
        job=wait_job(client,job_id)
        assert job['status']=='success',job
        repeated=client.post('/api/v1/collection/pipeline',json=body)
        assert repeated.json()['data']['job']['job_id']==job_id
        data=client.get('/api/v1/collection/data/daily?trade_date=20261109').json()['data']
        assert data['total']==1
        assert data['items'][0]['volume_shares']==10000.
        assert data['items'][0]['amount_cny']==10000.
        frame=pd.read_parquet(app.state.cfg.data_dir/'daily'/'000001.parquet')
        assert frame.iloc[0]['volume']==10000.
        assert frame.iloc[0]['amount']==10000.
        assert frame.iloc[0]['turnover_rate']==1.5
        assert frame.iloc[0]['adjustment']=='unadjusted'
        series = client.get('/api/v1/interop/market-series', params={
            'symbol': '000001.SZ', 'start': '2026-11-08', 'end': '2026-11-09',
        }).json()['data']
        assert series['timezone'] == 'Asia/Shanghai'
        assert series['source'] == 'collection.daily'
        assert series['availability'] == 'available'
        assert series['items'] == [{
            'date': '2026-11-09', 'open': 10, 'high': 11, 'low': 9, 'close': 10.5,
            'volume': 10000, 'amount': 10000, 'source': 'tushare',
            'adjustment': 'unadjusted', 'price_unit': 'CNY', 'volume_unit': 'shares', 'amount_unit': 'CNY',
        }]
        research=client.get('/api/v1/shortline/limit-up/stock/000001/kline?end_date=20261109')
        assert research.status_code==200,research.text
        assert research.json()['data']['bars']
        assert len(client.get('/api/v1/collection/manifests').json()['data']['items'])>=6


def test_interop_market_range_and_legacy_exchange(app):
    path = app.state.observe_service.market.daily_path('000001')
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame({
        'trade_date': ['2026-11-11', '2026-11-09', '2026-11-10'],
        'close': [12, 10, 11],
        'source': ['legacy-provider'] * 3,
    }).to_parquet(path)
    with TestClient(app) as client:
        endpoint = '/api/v1/interop/market-series'
        params = {'symbol': '000001', 'start': '2026-11-09', 'end': '2026-11-10'}
        data = client.get(endpoint, params=params).json()['data']
        assert data['symbol'] == '000001.SZ'
        assert data['source'] == 'observe.daily'
        assert [row['date'] for row in data['items']] == ['2026-11-09', '2026-11-10']
        assert data['items'][0]['source'] == 'legacy-provider'
        assert data['items'][0]['adjustment'] is None
        missing = client.get(endpoint, params={**params, 'symbol': '000001.SH'}).json()['data']
        assert missing['availability'] == 'no_data'
        assert missing['items'] == []
        assert client.get(endpoint, params={**params, 'start': '2025-11-09'}).status_code == 422
        assert client.get(endpoint, params={**params, 'start': '2026-02-29'}).status_code == 422


def test_interop_news_opt_in_and_forwarding(app, monkeypatch):
    endpoint = '/api/v1/interop/news-events'
    window = {'start': '2026-11-08', 'end': '2026-11-09'}
    event = {
        'event_key': 'n2d-event-1', 'title': '事件', 'topic': '主题',
        'first_seen_at': '2026-11-08T04:00:00Z', 'reviewed_moment_date': '2026-11-08',
        'event_path': '/events/n2d-event-1', 'source_url': 'https://example.org/article',
    }
    upstream = {**window, 'timezone': 'Asia/Shanghai', 'time_basis': 'first_seen_at', 'items': [event], 'truncated': False}
    upstream_status = 200
    calls = []

    def get(session, url, **options):
        assert session.trust_env is False
        calls.append((url, options))
        response = requests.Response()
        response.status_code = upstream_status
        response._content = json.dumps({'ok': True, 'data': upstream}).encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, 'get', get)
    monkeypatch.setenv('TRADE_VIEW_NEWS2DOUYIN_BASE_URL', 'http://internal:8000')
    monkeypatch.setenv('TRADE_VIEW_NEWS2DOUYIN_API_KEY', 'peer-test-key')
    monkeypatch.setenv('TRADE_VIEW_NEWS2DOUYIN_PUBLIC_URL', 'https://example.com/news')
    with TestClient(app) as client:
        assert client.get(endpoint, params=window).status_code == 503
        assert not calls
        monkeypatch.setenv('TRADE_VIEW_API_KEY', 'trade-test-key')
        assert client.get(endpoint, params=window).status_code == 401
        auth = {'X-API-Key': 'trade-test-key'}
        assert client.get(endpoint, params={**window, 'limit': 101}, headers=auth).status_code == 422
        assert not calls
        data = client.get(endpoint, params={**window, 'q': '  主题  '}, headers=auth).json()['data']
        assert data['items'] == [{**event, 'event_url': 'https://example.com/news/events/n2d-event-1'}]
        assert calls == [('http://internal:8000/api/v1/interop/news-events', {
            'params': {**window, 'limit': 25, 'q': '主题'},
            'headers': {'Accept': 'application/json', 'X-API-Key': 'peer-test-key'},
            'timeout': (2, 5), 'allow_redirects': False, 'stream': True,
        })]
        upstream['start'] = '2026-11-07'
        assert client.get(endpoint, params=window, headers=auth).status_code == 502
        upstream_status = 302
        assert client.get(endpoint, params=window, headers=auth).status_code == 502


def test_api_key_and_sanitized_config(app,monkeypatch):
    monkeypatch.setenv('TRADE_VIEW_API_KEY','test-server-key')
    monkeypatch.setenv('TUSHARE_TOKEN','test-provider-secret')
    with TestClient(app) as client:
        assert client.get('/console').status_code==200
        unauthorized=client.get('/api/v1/system/health')
        assert unauthorized.status_code==401
        response=client.get('/api/v1/system/config-summary',headers={'X-API-Key':'test-server-key'})
        assert response.status_code==200,response.text
        assert 'test-provider-secret' not in response.text
        assert 'test-server-key' not in response.text


def test_single_sync_normalizes_bare_code_for_projection(app):
    with TestClient(app) as client:
        response=client.post('/api/v1/collection/sync',json={
            'dataset':'daily','params':{'trade_date':'20261109','ts_code':'000001'},
        })
        assert response.status_code==202,response.text
        job=wait_job(client,response.json()['data']['job']['job_id'])
        assert job['status']=='success',job
        assert job['result']['projection']['status']=='success',job
        assert (app.state.cfg.data_dir/'daily/000001.parquet').exists()


def test_invalid_sync_rejected_before_enqueue(app):
    with TestClient(app) as client:
        response=client.post('/api/v1/collection/sync',json={
            'dataset':'daily','params':{'trade_date':'not-a-date','token':'never-persist-me'},
        })
        assert response.status_code==400,response.text
        assert 'never-persist-me' not in response.text
        assert client.get('/api/v1/jobs/query').json()['data']['items']==[]


def test_legacy_api_cannot_switch_data_directory(app,tmp_path):
    with TestClient(app) as client:
        response=client.post('/api/fundamentals/init',json={'data_dir':str(tmp_path/'other')})
        assert response.status_code==400,response.text
        assert not (tmp_path/'other').exists()


def test_incompatible_daily_preserved_and_projection_can_retry(app):
    with TestClient(app) as client:
        path=app.state.cfg.data_dir/'daily/000001.parquet'
        path.parent.mkdir(parents=True,exist_ok=True)
        old=pd.DataFrame([{'trade_date':pd.Timestamp('2026-11-06'),'close':3.0,'volume':1.,'amount':2.}])
        old.to_parquet(path,index=False)
        original=path.read_bytes()
        body={'dataset':'daily','params':{'trade_date':'20261109','ts_code':'000001'}}
        response=client.post('/api/v1/collection/sync',json=body)
        job=wait_job(client,response.json()['data']['job']['job_id'])
        assert job['status']=='failed',job
        assert path.read_bytes()==original
        assert client.get('/api/v1/collection/data/daily').json()['data']['total']==1
        # Explicit reversible backup follows the documented upgrade procedure.
        path.rename(path.with_suffix('.before-v5.parquet'))
        response=client.post('/api/v1/collection/materialize',json=body)
        job=wait_job(client,response.json()['data']['job']['job_id'])
        assert job['status']=='success',job
        assert pd.read_parquet(path).iloc[0]['amount']==10000.


def test_embedded_price_and_trade(app, monkeypatch):
    from trade_view.pricedb.adapters.wb import WorldBankAdapter
    from trade_view.comtrade.services.comtrade_client import ComtradeClient
    from trade_view.comtrade.core.config import settings
    monkeypatch.setattr(settings, "app_secret_key", "integration-test-secret")
    monkeypatch.setattr(ComtradeClient, "get_availability", lambda *args: {"data": [
        {"reporterCode": 156, "period": 202401, "classificationCode": "H6",
         "datasetCode": "example", "totalRecords": 2}]})
    monkeypatch.setattr(ComtradeClient, "get_trade_data", lambda *args, **kw: {"data": [
        {"period": 202401, "reporterCode": 156, "reporterDesc": "China", "partnerCode": 0,
         "flowCode": "X", "classificationCode": "H6", "cmdCode": "010121", "primaryValue": 456},
        {"period": 202401, "reporterCode": 156, "reporterDesc": "China", "partnerCode": 840,
         "flowCode": "X", "classificationCode": "H6", "cmdCode": "010121",
         "primaryValue": 0, "netWgt": None}]})
    ct = "/api/v1/comtrade"
    with TestClient(app) as client:
        class SamplePrices:
            def list_commodities(self, freq):
                return pd.DataFrame([{"commodity": "Copper", "unit": "USD/mt"}])

            def get_prices(self, freq, start):
                return pd.DataFrame([{"commodity": "Copper", "date": "2024-01-01", "price": 123}])

        monkeypatch.setattr(WorldBankAdapter, "_client", lambda self: SamplePrices())
        for field in ("inserted", "updated"):
            result = client.post("/pricedb/api/sync", params={"source":"wb"})
            assert result.json()[field] == 2, result.text
        assert client.get("/pricedb/sources").status_code == 200
        assert len(client.get("/pricedb/api/sources").json()) == 4
        assert client.get("/api/v1/commodities/observations", params={
            "series_id": "wb:copper.monthly", "start": "2024-01-01", "end": "2024-01-31"
        }).json()["data"]["items"] == [{"date": "2024-01-01", "value": 123}]
        assert client.post(ct + "/settings/api-key", json={"api_key": "test-key-123"}).is_success
        assert client.post(ct + "/metadata/availability/sync").json()["inserted"] == 1
        assert client.post(ct + "/tasks/generate", json={}).json()["created"] == 1
        assert client.post(ct + "/tasks/start").json()["started"]
        deadline = time.monotonic() + 12
        while not client.get(ct + "/dashboard").json()["completed_records"]:
            assert time.monotonic() < deadline
            time.sleep(.05)
        files = client.get(ct + "/files").json()
        assert {f["file_type"] for f in files if f["complete"]} == {"parquet", "json"}
        parquet = next(f for f in files if f["file_type"] == "parquet")
        filters = {"reporter_code": 156, "flow_code": "X", "classification_code": "H6",
                   "cmd_code": "010121", "period_from": "202401", "period_to": "202401"}
        response = client.get(ct + "/observations", params={**filters, "page_size": 1, "page": 2})
        assert response.is_success, response.text
        assert response.json()["total"] == 2
        assert len(response.json()["items"]) == 1
        response = client.get(ct + "/observations", params={**filters, "partner_code": 840})
        result = response.json()
        assert result["total"] == 1 and result["coverage"]["files"] == 1
        row = result["items"][0]
        assert row["cmd_code"] == "010121" and row["primary_value"] == 0
        assert row["net_weight"] is None and row["file_id"] == parquet["id"]
        available = client.get(ct + "/hs-catalog", params={
            "mode": "observed", "q": "010", "reporter_code": 156, "period_from": "202401",
            "period_to": "202401",
        }).json()
        assert available["total"] == 1
        assert available["items"][0]["cmd_code"] == "010121"
        assert available["items"][0]["classification_code"] == "H6"
        elsewhere = client.get(ct + "/hs-catalog", params={
            "mode": "observed", "reporter_code": 840,
        }).json()
        assert elsewhere["total"] == 0
        assert client.get(ct + "/observations", params={**filters, "cmd_code": "10121"}).json()["total"] == 0
        assert client.get(ct + "/observations", params={"period_from": "202413"}).status_code == 422
        for f in files:
            import hashlib
            reply = client.get(ct + f"/files/{f['id']}/download")
            assert hashlib.sha256(reply.content).hexdigest() == f["sha256"]
        monkeypatch.setenv("TRADE_VIEW_API_KEY", "required")
        for url in [ct + "/dashboard", ct + "/observations", ct + "/hs-catalog?mode=observed", "/pricedb/api/sources"]:
            assert client.get(url).status_code == 401
            assert client.get(url, headers={"X-API-Key": "required"}).status_code == 200


def test_standard_hs_catalog_is_available_before_collection(app):
    ref_dir = app.state.cfg.data_dir / "comtrade" / "reference"
    ref_dir.mkdir(parents=True)
    ref_dir.joinpath("H6.json").write_text(json.dumps({
        "classCode": "H6", "className": "HS2022", "more": False,
        "results": [
            {"id": "01", "text": "01 - Live animals"},
            {"id": "010121", "text": "010121 - Pure-bred breeding horses"},
            {"id": "8501", "text": "8501 - Electric motors and generators"},
        ],
    }), encoding="utf-8")
    endpoint = "/api/v1/comtrade/hs-catalog"
    with TestClient(app) as client:
        empty = client.get(endpoint, params={"mode": "observed"}).json()
        assert empty["items"] == []
        page = client.get(endpoint, params={"q": "01", "page_size": 1, "page": 2}).json()
        assert page["total"] == 2 and page["items"][0]["cmd_code"] == "010121"
        assert page["items"][0]["classification_code"] == "H6"
        for keyword in ("电动机", "electric motor"):
            assert client.get(endpoint, params={"q": keyword}).json()["items"][0]["cmd_code"] == "8501"
        assert client.get(endpoint, params={"classification_code": "unknown"}).status_code == 422


class ConsoleControls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.workspace_ids = set()
        self.workspace_targets = set()
        self.workspace_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        control = attrs.get("id")
        if control:
            self.ids.append(control)
        if tag == "div" and (control == "hs-workbench" or self.workspace_depth):
            self.workspace_depth += 1
        if self.workspace_depth:
            if control:
                self.workspace_ids.add(control)
            for name in ("for", "aria-controls", "aria-labelledby", "aria-describedby"):
                self.workspace_targets.update(attrs.get(name, "").split())

    def handle_endtag(self, tag):
        if self.workspace_depth and tag == "div":
            self.workspace_depth -= 1


def test_hs_catalog_builder_embedded_import_and_product_classification(app, monkeypatch):
    monkeypatch.delenv("HS_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("HS_LLM_MODEL", raising=False)
    origin = {"Origin": "http://testserver"}
    with TestClient(app) as client:
        page = client.get("/hs-catalog/")
        assert page.is_success, page.text
        assert len(page.history) == 1 and page.url.path == "/console" and page.url.fragment == "hs-catalog"
        assert 'data-page="hs-catalog"' in page.text
        assert 'id="page-hs-catalog"' in page.text and 'id="page-comtrade"' in page.text
        assert 'id="hsw-classification-form"' in page.text
        assert page.text.count("<html") == 1 and "<iframe" not in page.text.lower()
        controls = ConsoleControls()
        controls.feed(page.text)
        assert len(controls.ids) == len(set(controls.ids))
        assert "hsw-product-description" in controls.workspace_targets
        assert controls.workspace_targets <= controls.workspace_ids
        assert "/hs-catalog/static/app.js" in page.text
        assert client.get("/hs-catalog/static/app.js").is_success
        reference = {
            "classCode": "H6",
            "className": "HS2022",
            "results": [
                {"id": "85", "text": "85 - Electrical machinery and equipment"},
                {"id": "8501", "text": "8501 - Electric motors and generators"},
                {"id": "850152", "text": "850152 - Of an output exceeding 750 W but not exceeding 75 kW"},
            ],
        }
        imported = client.post("/hs-catalog/api/import/H6", json=reference, headers=origin)
        assert imported.is_success, imported.text
        assert client.get("/hs-catalog/api/children/8501?version=H6").json()[0]["code"] == "850152"
        description = "三相交流异步电动机，用于工业机械驱动，铭牌额定输出功率 7.5 kW，380 V，不带控制器，独立完整电机单独出货。"
        classified = client.post("/hs-catalog/api/classification", json={"description": description}, headers=origin)
        assert classified.is_success, classified.text
        assert classified.json()["candidates"][0]["code"] == "850152"
        assert (app.state.cfg.data_dir / "hs_catalog" / "hs_catalog.db").is_file()
        monkeypatch.setenv("TRADE_VIEW_API_KEY", "catalog-test")
        assert client.get("/hs-catalog/api/info").status_code == 401
        assert client.get("/hs-catalog/api/info", headers={"X-API-Key": "catalog-test"}).is_success


def test_hs_bookmarks_keep_trade_scope_and_server_prefix(app):
    params = {"reporter_code": "156", "partner_code": "0", "flow_code": "X",
              "period_from": "202601", "period_to": "202610", "hs_code": "010121",
              "hs_version": "H6"}
    with TestClient(app, root_path="/trade") as client:
        for path in ("/hs-catalog", "/hs-catalog/"):
            result = client.get("/trade" + path, params={**params, "next": "//other.invalid/"},
                                follow_redirects=False)
            assert result.status_code == 307
            target = urlsplit(result.headers["Location"])
            assert (target.scheme, target.netloc, target.path, target.fragment) == (
                "", "", "/trade/console", "hs-catalog")
            assert parse_qs(target.query) == {k: [v] for k, v in params.items()}
            assert client.get(result.headers["Location"]).is_success


def test_existing_standalone_hs_catalog_opens_inside_tradeview(app):
    from trade_view.hs_catalog.web import create_app as create_hs_app

    # Populate the same SQLite through the original standalone API before TradeView starts.
    directory = app.state.cfg.data_dir / "hs_catalog"
    with TestClient(create_hs_app(data_dir=directory)) as standalone:
        home = standalone.get("/")
        assert home.is_success and not home.history
        assert 'id="classification-form"' in home.text and 'id="page-hs-catalog"' not in home.text
        reference = {"classCode": "H6", "className": "HS2022", "results": [
            {"id": "01", "text": "01 - Live animals"},
            {"id": "0101", "text": "0101 - Live horses, asses, mules and hinnies"},
        ]}
        standalone.post("/api/import/H6", json=reference).raise_for_status()
    with TestClient(app) as client:
        info = client.get("/hs-catalog/api/info").json()
        assert info["counts"]["H6"] == 2
        match, = client.get("/hs-catalog/api/search", params={"q": "horses"}).json()["results"]
        assert match["code"] == "0101"


def test_comtrade_observations_reuse_relocated_files_without_partial_or_retry_duplicates(app):
    from trade_view.comtrade.core.config import settings
    from trade_view.comtrade.db.database import SessionLocal
    from trade_view.comtrade.db.models import CollectionTask, DataFile

    with TestClient(app) as client, SessionLocal.begin() as db:
        parent = CollectionTask(task_key="parent", reporter_code=156, period="202401",
                                classification_code="H6", status="split")
        db.add(parent)
        db.flush()
        child = CollectionTask(task_key="child", parent_id=parent.id, reporter_code=156, period="202401",
                               classification_code="H6", flow_code="X", status="completed")
        db.add(child)
        db.flush()
        path = settings.data_dir / "parquet" / "year=2024" / "month=01"
        path.mkdir(parents=True)
        for task, name, value, complete in (
            (parent, "partial", 99, False),
            (child, "retry", 12, True),
            (child, "effective", 10, True),
        ):
            columns = {"cmdCode": "850152", "partnerCode": 840, "primaryValue": value}
            if name != "retry":
                columns["netWgt"] = 1
            pd.DataFrame([columns]).to_parquet(path / f"{name}.parquet", index=False)
            db.add(DataFile(task_id=task.id, file_type="parquet",
                            path=f"/app/data/parquet/year=2024/month=01/{name}.parquet",
                            sha256="example", records=1, complete=complete))

    with TestClient(app) as client:
        response = client.get("/api/v1/comtrade/observations", params={
            "reporter_code": 156, "flow_code": "X", "period_from": "202401", "cmd_code": "850152",
        })
        assert response.is_success, response.text
        result = response.json()
        assert result["total"] == 1 and result["coverage"]["files"] == 1
        row, = result["items"]
        assert row["primary_value"] == 10 and row["flow_code"] == "X"
        assert row["reporter_code"] == 156 and row["period"] == "202401"
        assert client.get(f"/api/v1/comtrade/files/{row['file_id']}/download").is_success


def test_agent_read_key_uses_only_trade_queries(app, monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "test-admin-token")
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", "test-agent-read-token")
    with TestClient(app, headers={"X-API-Key": "test-agent-read-token"}) as client:
        assert client.get("/api/v1/comtrade/reporters").status_code == 200
        assert client.get("/hs-catalog/api/search", params={"q": "8501"}).status_code == 200
        assert client.get("/api/v1/comtrade/hs-catalog", params={"mode": "observed"}).status_code == 200
        assert client.get("/api/v1/comtrade/hs-catalog", params={"mode": "reference"}).status_code == 401
        assert client.post("/api/v1/comtrade/sync/start", json={}).status_code == 401
        assert client.post("/api/v1/comtrade/settings/api-key/reveal", json={}).status_code == 401
        assert client.get("/api/v1/system/config-summary").status_code == 401
        assert client.get("/api/v1/system/config-summary", headers={"X-API-Key": "test-admin-token"}).status_code == 200
