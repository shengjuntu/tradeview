import copy
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/input-output/NBS-2023-yearbook.zip"


def _csv_for(table, scale=1):
    lines = ["sector_code,sector_name,indicator,unit,value"]
    for index, code in enumerate(table["codes"]):
        lines.append(f"{code},{table['names'][index]},co2,kg CO2e per output,{(index + 1) * scale}")
        lines.append(f"{code},{table['names'][index]},water,m3 per output,{(index + 1) * scale * 2}")
    return "\n".join(lines).encode()


def _store_with_two_years(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    current = store.annual(revision, 2023)
    older = copy.deepcopy(current)
    older["year"] = 2022
    older["go"][8] -= 1000
    with store.connect() as db:
        db.execute(
            "INSERT INTO annual(revision,year,data) VALUES(?,?,?)",
            (revision, 2022, gzip.compress(json.dumps(older, ensure_ascii=False).encode())),
        )
    source = store.create_satellite_source(
        "Example satellite accounts",
        "TradeView test",
        "2026 edition",
        "https://example.com/satellite",
        "Synthetic regression account",
    )
    store.install_satellite(revision, 2022, _csv_for(older, 1.1), "satellite-2022.csv", source["id"])
    store.install_satellite(revision, 2023, _csv_for(current, 1.0), "satellite-2023.csv", source["id"])
    return store, revision, source


def _app(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    return app


def test_satellite_source_registry_binds_account_metadata(tmp_path):
    store, revision, source = _store_with_two_years(tmp_path)
    account, meta = store.satellite(revision, 2023)
    assert account["rows"]
    assert meta["source"]["id"] == source["id"]
    app = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get(f"{API}/satellite/sources")
    assert response.status_code == 200
    assert response.json()["sources"][0]["provider"] == "TradeView test"


def test_environmental_comparison_export_is_csv(tmp_path):
    _, revision, _ = _store_with_two_years(tmp_path)
    app = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get(
            f"{API}/versions/{revision}/environmental-comparison/export",
            params={"indicator": "co2", "years": "2022,2023", "sector": "S09"},
        )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    text = response.content.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("indicator,indicator_unit")
    assert "2022" in text and "2023" in text
    assert "total" in text.splitlines()[0]


def test_environmental_decomposition_shapley_components_reconcile(tmp_path):
    _, revision, _ = _store_with_two_years(tmp_path)
    app = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get(
            f"{API}/versions/{revision}/environmental-decomposition",
            params={
                "indicator": "co2",
                "year_a": 2022,
                "year_b": 2023,
                "sector": "S09",
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert {item["code"] for item in body["components"]} == {
        "environmental_intensity",
        "technology",
        "final_demand",
    }
    assert body["total"]["change"] == pytest.approx(
        sum(item["total"] for item in body["components"])
    )
    assert body["total"]["residual"] == pytest.approx(0)
    assert body["embodied"]["change"] == pytest.approx(
        sum(item["embodied"] for item in body["components"])
    )
