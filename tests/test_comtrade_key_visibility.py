import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from trade_view.comtrade.api import routes
from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import Base, get_db
from trade_view.comtrade.db.models import Setting
from trade_view.server.contracts import install_api_contract
from trade_view.server.routes import comtrade as external


API = "/api/v1/comtrade"
SAVE = API + "/settings/api-key"
SHOW = SAVE + "/reveal"
LOCAL = "http://192.168.0.234:8718"
TOKEN = "fixture-subscription-123"
CIPHER = "comtrade_api_key_enc"


@pytest.fixture
def embedded(monkeypatch):
    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    monkeypatch.setattr(settings, "app_secret_key", "fixture-encryption-passphrase")
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    app = FastAPI()
    install_api_contract(app)
    app.include_router(routes.router, prefix=API)
    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database
    try:
        yield app, sessions
    finally:
        engine.dispose()


def test_saved_key_visible_only_on_deliberate_action(embedded, monkeypatch):
    app, sessions = embedded
    with TestClient(app, base_url=LOCAL, client=("192.168.0.117", 12345)) as client:
        def status():
            return client.get(API + "/settings").json()
        assert status()["api_key_state"] == "missing"
        assert client.post(SHOW, json={}).status_code == 404
        save = client.post(SAVE, json={"api_key": TOKEN})
        assert save.status_code == 200 and TOKEN not in save.text
        assert status()["api_key_configured"] and status()["api_key_state"] == "saved"
        assert TOKEN not in client.get(API + "/settings").text
        for mask in ("••••••••", "        "):
            assert client.post(SAVE, json={"api_key": mask}).status_code == 422
        with sessions() as db:
            assert TOKEN not in db.get(Setting, CIPHER).value
        reveal = client.post(SHOW, json={}, headers={"Origin": LOCAL})
        assert reveal.json() == {"api_key": TOKEN}
        assert "no-store" in reveal.headers["cache-control"]
        assert client.get(SHOW).status_code == 405
        monkeypatch.setattr(settings, "app_secret_key", "another-encryption-passphrase")
        assert status()["api_key_state"] == "unreadable"
        assert status()["api_key_configured"]
        problem = client.post(SHOW, json={})
        assert problem.status_code == 409 and TOKEN not in problem.text
        assert client.post(SAVE, json={"api_key": "new-fixture-key"}).status_code == 200
        assert client.post(SHOW, json={}).json() == {"api_key": "new-fixture-key"}


def test_reveal_respects_management_boundary(embedded, monkeypatch):
    app, _ = embedded
    with TestClient(app, base_url=LOCAL, client=("127.0.0.1", 12345)) as client:
        client.post(SAVE, json={"api_key": TOKEN}).raise_for_status()
        for headers in ({"Origin": "https://unrelated.example"},
                        {"Sec-Fetch-Site": "cross-site"},
                        {"X-Forwarded-For": "93.184.216.34, 10.12.0.1"},
                        {"Forwarded": 'for=93.184.216.34;host="example.org"'},
                        {"X-Real-IP": "93.184.216.34"},
                        {"X-Forwarded-Host": "example.org"}):
            r = client.post(SHOW, json={}, headers=headers)
            assert r.status_code == 403 and TOKEN not in r.text
        assert client.post(SHOW, data={"show": "true"}).status_code == 415
    with TestClient(app, base_url="https://console.example.com", client=("93.184.216.34", 12345)) as client:
        assert client.post(SHOW, json={}, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
        monkeypatch.setenv("TRADE_VIEW_API_KEY", "management-test-key")
        assert client.post(SHOW, json={}).status_code == 401
        assert client.post(SHOW, json={}, headers={"X-API-Key": "management-test-key"}).json() == {"api_key": TOKEN}


def test_external_capability_and_errors_never_echo_keys(monkeypatch):
    app = FastAPI()
    install_api_contract(app)
    app.include_router(external.router, prefix=API)
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "management-test-key")
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_URL", "http://collector.example")
    upstream = {"api_key_configured": True, "api_key": TOKEN}
    requests = []
    reply_status = 200
    real_client = httpx.AsyncClient

    def serve(req):
        requests.append(req)
        if req.url.path.endswith("/settings"):
            return httpx.Response(200, json=upstream)
        return httpx.Response(reply_status, json={"api_key": TOKEN, "detail": "bad " + TOKEN})

    monkeypatch.setattr(external.httpx, "AsyncClient", lambda **kw: real_client(
        **kw, transport=httpx.MockTransport(serve)))
    with TestClient(app, base_url=LOCAL, headers={"X-API-Key": "management-test-key"}) as client:
        info = client.get(API + "/settings")
        assert not info.json()["api_key_reveal_supported"] and TOKEN not in info.text
        assert client.post(SHOW, json={}).status_code == 409
        assert all(req.url.path == "/api/settings" for req in requests)
        upstream["api_key_reveal_supported"] = True
        r = client.post(SHOW, json={"other": "ignored"}, params={"extra": "ignored"})
        assert r.json() == {"api_key": TOKEN} and "no-store" in r.headers["cache-control"]
        assert requests[-1].url.path == "/api/settings/api-key/reveal"
        assert requests[-1].content == b"{}" and not requests[-1].url.query
        assert all("x-api-key" not in req.headers for req in requests)
        reply_status = 403
        r = client.post(SHOW, json={})
        assert r.status_code == 403 and TOKEN not in r.text
        r = client.post(SAVE, json={"api_key": TOKEN})
        assert r.status_code == 403 and TOKEN not in r.text


def test_control_actions_reject_cross_origin_without_requiring_cli_body(monkeypatch):
    from trade_view.comtrade.api import continuous
    from trade_view.server.routes import comtrade_external_sync

    for router in (continuous.router, comtrade_external_sync.router):
        app = FastAPI()
        app.include_router(router, prefix=API)
        with TestClient(app, base_url=LOCAL) as client:
            for command in ("start", "pause"):
                url = API + "/sync/" + command
                assert client.post(url, data={}, headers={"Origin": "https://foreign.example"}).status_code == 403
                assert client.post(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403

    calls = []
    real_client = httpx.AsyncClient
    def remote(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"enabled": False, "phase": "paused"})
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_URL", "http://collector.example")
    monkeypatch.setattr(comtrade_external_sync.httpx, "AsyncClient", lambda **kw: real_client(
        **kw, transport=httpx.MockTransport(remote)))
    with TestClient(app, base_url=LOCAL) as client:
        assert client.post(API + "/sync/pause").is_success
    assert calls == ["/api/sync/pause"]
