from hashlib import sha256
import json

from fastapi.testclient import TestClient

from trade_view.comtrade.services.hs_reference import REFERENCE_BASE
from trade_view.hs_catalog.database import init_db, upsert_codes, use_data_dir
from trade_view.hs_catalog.reference_resolution import resolve
from trade_view.hs_catalog.service import STANDARD_CHAPTERS
from trade_view.server.app import create_app
from trade_view.server.routes.hs_reference import PATH


READER = {"X-API-Key": "reader-test"}
ADMIN = {"X-API-Key": "admin-test"}


def catalogue(edition="H6", extra=()):
    rows = [
        {"id": code, "text": f"{code} - Chapter {code}"}
        for code in sorted(STANDARD_CHAPTERS)
    ]
    rows += [
        {"id": "0101", "text": "0101 - Horses, asses, mules and hinnies; live"},
        {"id": "010121", "text": "010121 - - Pure-bred breeding animals"},
        *extra,
    ]
    return json.dumps({"classCode": edition, "more": False, "results": rows}).encode()


def config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(f"paths:\n  data_dir: {tmp_path}/data\n", encoding="utf-8")
    return path


def fetch(catalog_dir, cache_dir, *, edition="H6", code="010121"):
    return resolve(catalog_dir, cache_dir, edition=edition, code=code)


def test_official_exact_api_uses_original_code_and_read_key(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "admin-test")
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", "reader-test")
    monkeypatch.delenv("HS_CATALOG_HOME", raising=False)
    monkeypatch.delenv("TRADE_VIEW_COMTRADE_DATA_DIR", raising=False)
    cache = tmp_path / "data" / "comtrade" / "reference"
    cache.mkdir(parents=True)
    raw = catalogue()
    (cache / "H6.json").write_bytes(raw)
    app = create_app(str(config(tmp_path)))
    client = TestClient(app)
    params = {"edition": "H6", "code": "010121"}

    assert client.get(PATH, params=params).status_code == 401
    assert client.post(PATH, params=params, headers=READER).status_code == 401
    assert client.post(PATH, params=params, headers=ADMIN).status_code == 405
    response = client.get(PATH, params=params, headers=READER)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "contract_version": 1, "scheme": "HS", "edition": "H6", "edition_year": 2022, "code": "010121",
        "status": "exact", "reference": {
            "description": "Pure-bred breeding animals",
            "source_url": REFERENCE_BASE + "/H6.json", "sha256": sha256(raw).hexdigest(),
        },
    }
    assert client.get(PATH, params={**params, "code": "010199"}, headers=READER).json()["status"] == "not_found"
    assert client.get(PATH, params={**params, "code": "01012100"}, headers=READER).status_code == 422
    assert client.get(PATH, params={**params, "code": "999999"}, headers=READER).status_code == 422
    native = client.get(PATH, params={"edition": "CNHS2025", "code": "01012100"}, headers=READER).json()
    assert (native["scheme"], native["edition_year"], native["status"], native["reference"]) == (
        "CNHS", 2025, "unsupported_national", None,
    )
    assert client.get(PATH, params={**params, "edition": "../H6"}, headers=READER).status_code == 422


def test_absent_or_incomplete_catalogue_is_not_reported_as_absent_code(tmp_path):
    catalog = tmp_path / "catalog"
    cache = tmp_path / "reference"
    assert fetch(catalog, cache)["status"] == "catalog_unavailable"
    assert not catalog.exists() and not cache.exists()

    cache.mkdir()
    partial = {"classCode": "H6", "more": False, "results": [
        {"id": "010121", "text": "Incomplete local selection"},
    ]}
    (cache / "H6.json").write_text(json.dumps(partial), encoding="utf-8")
    assert fetch(catalog, cache)["status"] == "catalog_unavailable"
    (cache / "H6.json").write_bytes(catalogue("H5"))
    assert fetch(catalog, cache)["status"] == "catalog_unavailable"


def test_conflicting_exact_descriptions_are_ambiguous_and_cache_updates(tmp_path):
    catalog = tmp_path / "catalog"
    cache = tmp_path / "reference"
    cache.mkdir()
    path = cache / "H6.json"
    path.write_bytes(catalogue())
    assert fetch(catalog, cache)["status"] == "exact"
    path.write_bytes(catalogue(extra=({"id": "010121", "text": "Conflicting description"},)))
    result = fetch(catalog, cache)
    assert result["status"] == "ambiguous" and result["reference"] is None


def test_built_catalogue_requires_official_archived_bytes(tmp_path):
    cache = tmp_path / "reference"
    archive = tmp_path / "raw" / "H6"
    archive.mkdir(parents=True)
    raw = catalogue()
    checksum = sha256(raw).hexdigest()
    source_url = REFERENCE_BASE + "/H6.json"
    rows = [("H6", "010121", 6, "Locally supplied HS description", None, 1)]
    with use_data_dir(tmp_path):
        init_db()
        upsert_codes("H6", rows, metadata=("HS 2022", "upload:my.json", "2025-01-01", checksum))
    unverified = fetch(tmp_path, cache)
    assert unverified["status"] == "unverified_catalog"
    assert unverified["reference"] == {
        "description": "Locally supplied HS description", "source_url": None, "sha256": None,
    }

    snapshot = archive / f"{checksum}.json"
    snapshot.write_bytes(raw)
    with use_data_dir(tmp_path):
        upsert_codes("H6", rows, metadata=("HS 2022", source_url, "2025-01-01", checksum))
    verified = fetch(tmp_path, cache)
    assert verified["status"] == "exact"
    assert verified["reference"]["description"] == "Pure-bred breeding animals"
    assert verified["reference"]["sha256"] == checksum

    snapshot.write_bytes(catalogue(extra=({"id": "010121", "text": "Tampered"},)))
    assert fetch(tmp_path, cache)["status"] == "unverified_catalog"
