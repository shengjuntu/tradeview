import hashlib
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from test_trade_analysis_facts import release, row, task, write
from trade_view.comtrade.api.research import PREFIX, VERSION_HEADER
from trade_view.comtrade.db.database import SessionLocal
from trade_view.server.app import create_app

READ = {"X-API-Key": "research-reader"}
QUERY = {"source": "un_comtrade", "metric": "trade_value", "reporter_code": 156, "partner_code": 842,
         "flow_code": "X", "classification_code": "H6", "cmd_code": "010121", "period": "202505"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "admin-only")
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", READ["X-API-Key"])
    monkeypatch.delenv("TRADE_VIEW_COMTRADE_URL", raising=False)
    config = tmp_path / "settings.yaml"
    config.write_text(f"paths:\n  data_dir: {tmp_path}/data\n  outputs_dir: {tmp_path}/out\n")
    with TestClient(create_app(str(config))) as test_client:
        yield test_client, tmp_path


def observation(client, **updates):
    query = QUERY | updates
    response = client.get(PREFIX + "/monthly", headers=READ, params=query)
    assert response.status_code == 200, response.text
    expected = query | {"reporter_code": int(query["reporter_code"]), "partner_code": int(query["partner_code"])}
    assert response.json()["query"] == expected
    return response.json()


def archive(db, root, tag, *, reporter, rows, published="2025-06-19"):
    dataset = release(db, tag, total=len(rows), date=published)
    dataset.reporter_code = reporter
    leaf = task(db, dataset, tag, count=len(rows))
    file = write((db, root), leaf, rows)
    file.sha256 = hashlib.sha256(Path(file.path).read_bytes()).hexdigest()
    db.commit()
    return {"file_id": file.id, "task_id": leaf.id, "sha256": file.sha256}


def test_research_capabilities_preserve_existing_read_only_key(client):
    http, _ = client
    old = http.get("/api/v1/comtrade/reporters", headers=READ)
    assert old.status_code == 200
    assert old.headers[VERSION_HEADER] == "1"
    capabilities = http.get(PREFIX + "/capabilities", headers=READ)
    assert capabilities.json() == {"contract_version": 1, "sources": {"un_comtrade": {
        "available": True, "metrics": ["trade_value", "import_share"], "trade_value_reporters": [156],
    }, "gacc": {
        "available": True, "metrics": ["trade_value"], "trade_value_reporters": [156], "currencies": ["CNY", "USD"],
    }}}
    assert capabilities.headers["Cache-Control"] == "no-store"
    assert http.get(PREFIX + "/capabilities").status_code == 401
    assert http.get(PREFIX + "/monthly", params=QUERY).status_code == 401
    assert http.post("/api/v1/comtrade/tasks/generate", headers=READ, json={}).status_code == 401
    for invalid in ({"reporter_code": 392}, {"partner_code": 156}, {"source": "unknown"}, {"classification_code": "HS"},
                    {"period": "202513"}, {"cmd_code": "10121"}, {"metric": "import_share", "flow_code": "X"}):
        assert http.get(PREFIX + "/monthly", headers=READ, params=QUERY | invalid).status_code == 422


def test_research_distinguishes_missing_verified_zero_and_revised_evidence(client):
    http, root = client
    missing = observation(http)
    assert missing["coverage"] | {"reason": None} == {
        "publication": "unknown", "local": "missing", "record": "unknown", "reason": None,
    }
    assert missing["value"] is None and missing["evidence"]["revision"] is None
    with SessionLocal() as db:
        file = archive(db, root, "zero", reporter=156, rows=[row(842, 0, qty=2, qtyUnitAbbr="kg") | {"flowCode": "X"}])
        catalogue_only = release(db, "not-fetched")
        catalogue_only.period = "202504"
        catalogue_only.reporter_code = 156
        db.commit()
    pending = observation(http, period="202504")
    assert pending["coverage"]["publication"] == "published" and pending["coverage"]["local"] == "missing"
    zero = observation(http)
    assert zero["coverage"] == {"publication": "published", "local": "verified", "record": "present", "reason": None}
    assert zero["value"] == 0.0 and zero["unit"] == "USD" and zero["quantity"] == {"value": 2, "unit": "kg"}
    assert zero["evidence"]["files"] == [file]
    assert str(root) not in str(zero)
    assert zero == observation(http)
    absent = observation(http, partner_code=392)
    assert absent["coverage"]["local"] == "verified" and absent["coverage"]["record"] == "absent"
    assert absent["value"] is None and absent["evidence"]["revision"]

    with SessionLocal() as db:
        archive(db, root, "revised", reporter=156, published="2025-07-19",
                rows=[row(842, 2) | {"flowCode": "X"}])
    revised = observation(http)
    assert revised["value"] == 2
    assert revised["evidence"]["published_at"].startswith("2025-07-19")
    assert revised["evidence"]["revision"] != zero["evidence"]["revision"]


def test_research_share_requires_reported_numerator_and_denominator(client):
    http, root = client
    query = {"metric": "import_share", "reporter_code": 842, "partner_code": 156, "flow_code": "M"}
    with SessionLocal() as db:
        file = archive(db, root, "market", reporter=842, rows=[row(0, 200), row(156, 30)])
    share = observation(http, **query)
    assert share["value"] == 15 and share["unit"] == "percent"
    assert share["components"] == {"partner_usd": 30.0, "world_usd": 200.0}
    assert share["evidence"]["files"] == [file]
    with SessionLocal() as db:
        archive(db, root, "market-revised", reporter=842, published="2025-07-19",
                rows=[row(156, 30), row(0, 20)])
    conflict = observation(http, **query)
    assert conflict["coverage"]["record"] == "present" and conflict["coverage"]["reason"]
    assert conflict["value"] is None and conflict["components"] is None


def test_research_capabilities_report_external_collector_as_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "admin-only")
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", READ["X-API-Key"])
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_URL", "http://unused-for-capabilities.invalid")
    config = tmp_path / "settings.yaml"
    config.write_text(f"paths:\n  data_dir: {tmp_path}/data\n  outputs_dir: {tmp_path}/out\n")
    with TestClient(create_app(str(config))) as http:
        capabilities = http.get(PREFIX + "/capabilities", headers=READ).json()
        assert capabilities["sources"]["un_comtrade"]["available"] is False
        assert http.get(PREFIX + "/monthly", headers=READ, params=QUERY).status_code == 409
