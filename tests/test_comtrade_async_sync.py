import threading

from fastapi.testclient import TestClient

from test_server_integration import app, wait_job
from trade_view.comtrade.services.comtrade_client import ComtradeClient
from trade_view.server.routes import comtrade_sync

BASE = "/api/v1/comtrade"
JOBS = BASE + "/metadata/availability/sync/jobs"
ENTRY = {"datasetCode": "694-201602-H3", "reporterCode": 694, "period": 201602,
         "classificationCode": "H3", "classificationSearchCode": "HS", "totalRecords": 875}


def test_sync_returns_while_downloading_deduplicates_and_recovers_state(app, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def get_availability(self, classification):
        calls.append(classification)
        entered.set()
        assert release.wait(10), "POST blocked on the upstream download"
        return {"data": [ENTRY]}

    monkeypatch.setattr(ComtradeClient, "get_availability", get_availability)
    with TestClient(app) as client:
        assert client.get(JOBS).json() == {"job": None}
        try:
            submitted = client.post(JOBS, json={})
            assert submitted.status_code == 202
            job_id = submitted.json()["job_id"]
            assert entered.wait(3)
            assert client.post(JOBS, json={}).json()["job_id"] == job_id
            current = client.get(JOBS).json()["job"]
            assert current["job_id"] == job_id and current["status"] == "running"
            assert "下载" in current["message"]
            assert client.get(BASE + "/availability").json()["total"] == 0
        finally:
            release.set()
        assert wait_job(client, job_id)["status"] == "success"
        latest = client.get(JOBS).json()["job"]
        assert latest["result"]["received"] == latest["result"]["inserted"] == 1
        assert latest["progress_total"] == latest["progress_current"] == 1
        assert calls == ["HS"]

        monkeypatch.setattr(ComtradeClient, "get_availability", lambda *_: {"count": 0, "data": []})
        failed = client.post(JOBS, json={}).json()["job_id"]
        assert failed != job_id
        assert wait_job(client, failed)["status"] == "failed"
        latest = client.get(JOBS).json()["job"]
        assert latest["job_id"] == failed and "目录" in latest["message"]
        assert client.get(BASE + "/availability").json()["total"] == 1


def test_cancel_while_downloading_keeps_catalog_unchanged(app, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def get_availability(self, classification):
        entered.set()
        assert release.wait(10)
        return {"data": [ENTRY]}

    monkeypatch.setattr(ComtradeClient, "get_availability", get_availability)
    with TestClient(app) as client:
        try:
            job_id = client.post(JOBS, json={}).json()["job_id"]
            assert entered.wait(3)
            assert client.post("/api/v1/jobs/" + job_id + "/cancel").is_success
        finally:
            release.set()
        assert wait_job(client, job_id)["status"] == "cancelled"
        assert client.get(BASE + "/availability").json()["total"] == 0


def test_remote_sync_stays_in_background(app, monkeypatch):
    urls = []

    def sync_remote(url):
        urls.append(url)
        return {"inserted": 2, "updated": 3}

    monkeypatch.setattr(comtrade_sync, "_sync_remote", sync_remote)
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_URL", "http://fixture-collector/")
    app.state.comtrade_external = True
    with TestClient(app) as client:
        job_id = client.post(JOBS, json={}).json()["job_id"]
        assert wait_job(client, job_id)["result"] == {"inserted": 2, "updated": 3}
        assert urls == ["http://fixture-collector"]


def test_proxy_dashboard_identifies_external_scheduler(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from trade_view.server.routes import comtrade

    test_app = FastAPI()
    test_app.include_router(comtrade.router, prefix=BASE)
    real_client = httpx.AsyncClient
    seen = []

    def upstream(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"worker_running": True, "api_calls_today": 4})

    monkeypatch.setattr(comtrade.httpx, "AsyncClient", lambda **kw: real_client(
        **kw, transport=httpx.MockTransport(upstream)))
    with TestClient(test_app) as client:
        result = client.get(BASE + "/dashboard").json()
    assert seen == ["/api/dashboard"]
    assert result == {"collector_mode": "external", "worker_running": True, "api_calls_today": 4}
