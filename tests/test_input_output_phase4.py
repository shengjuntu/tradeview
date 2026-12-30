from pathlib import Path
from types import SimpleNamespace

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
