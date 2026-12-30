from pathlib import Path
from types import SimpleNamespace
import gzip
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output.satellite import SatelliteAccountError, parse
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/input-output/NBS-2023-yearbook.zip"


def _csv_for(table):
    lines = ["sector_code,sector_name,indicator,unit,value"]
    for index, code in enumerate(table["codes"]):
        lines.append(f"{code},{table['names'][index]},co2,kg CO2e per output,{index + 1}")
        lines.append(f"{code},{table['names'][index]},water,m3 per output,{(index + 1) * 2}")
    return "\n".join(lines).encode()


def test_satellite_account_is_bound_to_io_revision(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    table = store.annual(revision, 2023)
    result = store.install_satellite(revision, 2023, _csv_for(table), "satellite.csv")
    assert result["added"] is True
    assert set(result["indicators"]) == {"co2", "water"}
    account, meta = store.satellite(revision, 2023)
    assert meta["id"] == result["satellite_id"]
    assert len(account["rows"]) == 40
    assert store.install_satellite(revision, 2023, _csv_for(table), "satellite.csv")["added"] is False


def test_satellite_parser_rejects_unknown_sector(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    table = store.annual(revision, 2023)
    with pytest.raises(SatelliteAccountError, match="不属于当前"):
        parse("bad.csv", b"sector_code,indicator,value\nXX,co2,1\n", table)


def test_environmental_footprint_endpoint_returns_direct_and_embodied_values(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    table = store.annual(revision, 2023)
    store.install_satellite(revision, 2023, _csv_for(table), "satellite.csv")
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        catalog = client.get(f"{API}/versions/{revision}/2023/satellite")
        response = client.get(
            f"{API}/versions/{revision}/2023/environmental-footprint",
            params={"indicator": "co2", "sector": "S09", "demand": 1},
        )
    assert catalog.status_code == 200
    assert catalog.json()["accounts"][0]["indicators"]["co2"]["unit"] == "kg CO2e per output"
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] > body["direct"] > 0
    assert body["embodied"] == pytest.approx(body["total"] - body["direct"])


def test_satellite_template_and_validation_endpoint(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    table = store.annual(revision, 2023)
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        template = client.get(f"{API}/versions/{revision}/2023/satellite/template")
        validation = client.post(
            f"{API}/versions/{revision}/2023/satellite/validate",
            content=_csv_for(table),
            headers={"X-Filename": "satellite.csv"},
        )
        incomplete = client.post(
            f"{API}/versions/{revision}/2023/satellite/validate",
            content=b"sector_code,indicator,value\nS01,co2,1\n",
            headers={"X-Filename": "incomplete.csv"},
        )
    assert template.status_code == 200
    assert template.headers["content-type"].startswith("text/csv")
    assert template.content.startswith(b"\xef\xbb\xbfsector_code,sector_name")
    assert validation.status_code == 200
    assert validation.json()["valid"] is True
    assert validation.json()["expected_rows_per_indicator"] == len(table["codes"])
    assert incomplete.status_code == 200
    assert incomplete.json()["valid"] is False
    assert incomplete.json()["missing"]["co2"]


def test_environmental_comparison_returns_multi_year_series(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    table = store.annual(revision, 2023)
    store.install_satellite(revision, 2023, _csv_for(table), "satellite-2023.csv")
    older = dict(table)
    older["year"] = 2022
    with store.connect() as db:
        db.execute(
            "INSERT INTO annual(revision,year,data) VALUES(?,?,?)",
            (revision, 2022, gzip.compress(json.dumps(older, ensure_ascii=False).encode())),
        )
    store.install_satellite(revision, 2022, _csv_for(older), "satellite-2022.csv")
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        response = client.get(
            f"{API}/versions/{revision}/environmental-comparison",
            params={"indicator": "co2", "years": "2022,2023", "sector": "S09"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["year"] for row in body["years"]] == [2022, 2023]
    assert all(row["compatible"] for row in body["years"])
    total = next(series for series in body["series"] if series["code"] == "total")
    assert len(total["values"]) == 2
    assert all(value is not None and value > 0 for value in total["values"])
