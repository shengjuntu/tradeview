"""No account or network required for policy-history tests."""

import json
from types import SimpleNamespace

import pytest
import requests
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_trade_research import client as trade_client  # noqa: F401

from trade_view.gta import client as api
from trade_view.server.contracts import install_api_contract
from trade_view.server.routes import gta

SAMPLE = {
    "start": "2021-01-01",
    "end": "2023-07-31",
    "hs_code": "010121",
    "implementer": 699,
    "affected": 156,
    "category": "export",
    "page": 2,
    "page_size": 1,
}
KEY = "test-only-credential"
ADMIN = {"X-API-Key": "admin-only"}


def sample():
    return {
        "intervention_id": 100,
        "state_act_id": 7,
        "state_act_title": "Example",
        "intervention_type": "Export tax",
        "intervention_url": "https://other.invalid/",
        "date_announced": "2023-05-11",
        "date_implemented": "2023-06-30",
        "date_published": "2026-11-08",
        "last_edited": "2026-11-08 09:25:21",
        "is_in_force": 0,
        "affected_products": [{"product_id": 10121, "name": "example"}],
        "affected_jurisdictions": [{"id": 156, "name": "China"}],
        "implementing_jurisdictions": [{"id": 699, "name": "India"}],
    }


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    monkeypatch.delenv("TRADE_VIEW_GTA_API_KEY", raising=False)
    monkeypatch.delenv("GTA_API_KEY", raising=False)
    monkeypatch.setattr(gta.settings, "app_secret_key", "test-encryption")
    app = FastAPI()
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    install_api_contract(app)
    app.include_router(gta.router)
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5600)) as cli:
        yield cli


def test_management_only_and_prefixed_html(trade_client, monkeypatch):  # noqa: F811
    http, _ = trade_client
    monkeypatch.setenv("TRADE_VIEW_GTA_API_KEY", KEY)
    assert "/gta/" in http.get("/console").text
    for path in ["/gta/", "/static/gta.js", "/static/gta.css"]:
        r = http.get(path)
        assert r.status_code == 200 and KEY not in r.text
    assert http.get("/api/v1/gta/settings").status_code == 401
    assert (
        http.post("/api/v1/gta/search", headers={"X-API-Key": "research-reader"}, json=SAMPLE).status_code
        == 401
    )
    assert http.get("/api/v1/gta/settings", headers=ADMIN).json()["data"]["mode"] == "environment"
    assert http.put("/api/v1/gta/settings", json={"api_key": KEY}, headers=ADMIN).status_code == 409
    with TestClient(FastAPI(), root_path="/desk") as prefixed:
        prefixed.app.include_router(gta.router)
        assert "/desk/static/gta.js" in prefixed.get("/gta/").text


def test_missing_key_origin_and_secret(offline, tmp_path, monkeypatch):
    monkeypatch.setattr(api, "usage", lambda key: {"tier": "DEMO"})
    assert offline.post("/api/v1/gta/search", json=SAMPLE).status_code == 409
    assert (
        offline.put(
            "/api/v1/gta/settings", json={"api_key": KEY}, headers={"Origin": "https://elsewhere.invalid"}
        ).status_code
        == 403
    )
    assert (
        offline.post("/api/v1/gta/search", json=SAMPLE, headers={"Sec-Fetch-Site": "cross-site"}).status_code
        == 403
    )
    for save in (False, True):
        result = offline.put("/api/v1/gta/settings", json={"api_key": KEY, "persist": save})
        assert result.status_code == 200 and KEY not in result.text
        assert result.json()["data"]["mode"] == ("saved" if save else "memory")
        assert "no-store" in result.headers["Cache-Control"]
        assert (tmp_path / "gta/access.enc").exists() == save
        assert KEY not in offline.get("/api/v1/gta/settings").text
        if save:
            assert KEY not in (tmp_path / "gta/access.enc").read_text()
            monkeypatch.setattr(gta.settings, "app_secret_key", "wrong-passphrase")
            assert offline.get("/api/v1/gta/settings").json()["data"]["mode"] == "unreadable"
        assert offline.request("DELETE", "/api/v1/gta/settings", json={}).json()["data"]["mode"] == "missing"


def test_fail_closed_credentials(offline, monkeypatch):
    monkeypatch.setattr(gta.settings, "app_secret_key", "")
    assert offline.put("/api/v1/gta/settings", json={"api_key": KEY, "persist": True}).status_code == 409
    monkeypatch.setattr(api, "usage", lambda key: {"tier": "DEMO"})
    offline.put("/api/v1/gta/settings", json={"api_key": KEY})

    def reject(key):
        raise HTTPException(502, "invalid")

    monkeypatch.setattr(api, "usage", reject)
    assert offline.put("/api/v1/gta/settings", json={"api_key": "bad-test-value"}).status_code == 502
    assert offline.app.state.gta_temporary == KEY
    assert not (offline.app.state.cfg.data_dir / "gta/access.enc").exists()


def test_query_contract(offline, monkeypatch):
    seen = []

    def fetch(key, payload):
        assert key == KEY
        seen.append(payload)
        return [sample()]

    monkeypatch.setattr(api, "_fetch", fetch)
    monkeypatch.setenv("GTA_API_KEY", KEY)
    data = offline.post("/api/v1/gta/search", json=SAMPLE).json()["data"]
    assert data["may_have_more"]
    row = data["items"][0]
    assert row["announced"] == "2023-05-11" and row["published"] == "2026-11-08"
    assert row["url"] == "https://globaltradealert.org/intervention/100"
    assert row["products"] == [{"hs_code": "010121", "name": "example"}] and row["in_force"] is False
    assert row["implementers"][0]["name"] == "印度" and row["affected"][0]["name"] == "中国"
    q = seen[0]
    assert q["offset"] == 1 and q["sorting"] == "-date_announced" and q["limit"] == 1
    assert q["request_data"] == {
        "announcement_period": [SAMPLE["start"], SAMPLE["end"]],
        "implementer": [699],
        "affected": [156],
        "affected_products": [10121],
        "intervention_types": api.TYPES["export"][1],
    }
    assert 35 in q["request_data"]["intervention_types"]
    for invalid in (
        {"start": "2024-01-01"},
        {"hs_code": "12"},
        {"hs_code": 101210},
        {"category": "foo"},
        {"page": 0},
        {"page_size": 51},
        {"implementer": 999999},
        {"api_key": KEY},
    ):
        r = offline.post("/api/v1/gta/search", json=SAMPLE | invalid)
        assert r.status_code == 422 and KEY not in r.text
    assert len(seen) == 1


@pytest.mark.parametrize("code", [400, 401, 403, 429, 500, 302, 200])
def test_private_upstream_errors(monkeypatch, code):
    def get(method, url, **kw):
        assert url == "https://api.globaltradealert.org/api/v2/gta/data/" and method == "POST"
        assert kw["headers"]["Authorization"] == "APIKey " + KEY
        assert kw["allow_redirects"] is False and kw["timeout"]
        r = requests.Response()
        r.status_code = code
        r._content = json.dumps({"detail": KEY}).encode()
        r._content_consumed = True
        return r

    monkeypatch.setattr(api.requests, "request", get)
    with pytest.raises(HTTPException) as err:
        api.search(KEY, api.Search(**SAMPLE))
    assert KEY not in str(err.value) and err.value.status_code == {400: 422, 403: 403, 429: 429}.get(
        code, 502
    )


def test_quotas_envelope_and_empty_pages(monkeypatch):
    window = {"used": 10, "limit": 1000, "remaining": 990}
    account = {"api_keys": [KEY], "usage": {"gta": {"tier": "DEMO", "daily": window, "weekly": window}}}
    monkeypatch.setattr(api, "_fetch", lambda *_: account)
    result = api.usage(KEY)
    assert KEY not in str(result) and result["daily"] == window
    query = api.Search(**SAMPLE)
    monkeypatch.setattr(api, "_fetch", lambda *_: {"results": [sample()], "next": None})
    assert not api.search(KEY, query)["may_have_more"]
    monkeypatch.setattr(api, "_fetch", lambda *_: [])
    assert api.search(KEY, query)["items"] == []
