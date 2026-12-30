from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/input-output/NBS-2023-yearbook.zip"


def _csv_for(table):
    lines = ["sector_code,sector_name,indicator,unit,value"]
    for index, code in enumerate(table["codes"]):
        lines.append(
            f"{code},{table['names'][index]},co2,kg CO2e per output,{index + 1}"
        )
        lines.append(
            f"{code},{table['names'][index]},water,m3 per output,{(index + 1) * 2}"
        )
    return "\n".join(lines).encode()


def _app(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    return app


def _installed_store(tmp_path, *, register_source):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    table = store.annual(revision, 2023)
    source = None
    if register_source:
        source = store.create_satellite_source(
            "Example satellite accounts",
            "TradeView test",
            "2026 edition",
            "https://example.com/satellite",
            "Synthetic regression account",
        )
    result = store.install_satellite(
        revision,
        2023,
        _csv_for(table),
        "satellite.csv",
        source["id"] if source else None,
    )
    return revision, source, result


def test_satellite_audit_reports_coverage_and_registered_source(tmp_path):
    revision, source, _ = _installed_store(tmp_path, register_source=True)
    with TestClient(_app(tmp_path)) as client:
        response = client.get(f"{API}/versions/{revision}/2023/satellite/audit")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid"] is True
    assert body["ready"] is True
    assert body["source_registered"] is True
    assert body["source"]["id"] == source["id"]
    assert body["expected_rows_per_indicator"] == 20
    assert {item["indicator"] for item in body["indicators"]} == {"co2", "water"}
    assert all(item["coverage"] == pytest.approx(1) for item in body["indicators"])
    assert all(item["missing_rows"] == 0 for item in body["indicators"])


def test_satellite_audit_keeps_legacy_account_usable_but_marks_missing_source(tmp_path):
    revision, _, _ = _installed_store(tmp_path, register_source=False)
    with TestClient(_app(tmp_path)) as client:
        response = client.get(f"{API}/versions/{revision}/2023/satellite/audit")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid"] is True
    assert body["ready"] is False
    assert body["source_registered"] is False
    assert "来源" in body["message"]


def test_environmental_footprint_rows_include_rank_and_cumulative_share(tmp_path):
    revision, _, _ = _installed_store(tmp_path, register_source=True)
    with TestClient(_app(tmp_path)) as client:
        response = client.get(
            f"{API}/versions/{revision}/2023/environmental-footprint",
            params={"indicator": "co2", "sector": "S09", "demand": 1},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    rows = body["rows"]
    assert rows
    assert [row["rank"] for row in rows] == list(range(1, len(rows) + 1))
    assert rows[0]["share"] >= rows[-1]["share"]
    assert rows[-1]["cumulative_share"] == pytest.approx(1)
    assert sum(row["share"] for row in rows) == pytest.approx(1)
