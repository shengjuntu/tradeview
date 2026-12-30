import copy
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output import world
from trade_view.input_output.advanced import footprint, structural_decomposition
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/input-output/NBS-2023-yearbook.zip"


def _national_store(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    current = store.annual(revision, 2023)
    older = copy.deepcopy(current)
    older["year"] = 2022
    older["go"][8] -= 1000
    with store.connect() as db:
        db.execute(
            "INSERT INTO annual VALUES(?,?,?)",
            (revision, 2022, gzip.compress(json.dumps(older, ensure_ascii=False).encode())),
        )
    return store, revision, older, current


def test_national_footprint_and_sda_are_additive(tmp_path):
    store, revision, older, current = _national_store(tmp_path)
    result = footprint(store, revision, 2023, current, sector="S09", demand=1)
    assert result["gross_output"] > 1
    assert result["imported_inputs"] == pytest.approx(0)
    decomposition = structural_decomposition(
        store,
        revision,
        older,
        2022,
        current,
        revision,
        2023,
        sector="S09",
        metric="output",
    )
    assert decomposition["change"] == pytest.approx(
        sum(decomposition["components"].values())
    )
    assert decomposition["residual"] == pytest.approx(0)


def test_advanced_endpoints_return_footprint_and_decomposition(tmp_path):
    store, revision, _, _ = _national_store(tmp_path)
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        footprint_response = client.get(
            f"{API}/versions/{revision}/2023/footprint",
            params={"sector": "S09", "demand": 1},
        )
        sda_response = client.get(
            f"{API}/versions/{revision}/structure-decomposition",
            params={"year_a": 2022, "year_b": 2023, "sector": "S09"},
        )
    assert footprint_response.status_code == 200, footprint_response.text
    assert footprint_response.json()["gross_output"] > 1
    assert sda_response.status_code == 200, sda_response.text
    assert sda_response.json()["residual"] == pytest.approx(0)


def test_mrio_footprint_endpoint_uses_archived_accounts(tmp_path, monkeypatch):
    accounts = world.Accounts(
        "icio",
        ["CHN", "DEU"],
        ["I"],
        ["制造"],
        # China supplies Germany's final demand through one intermediate link.
        z=np.array([[0.0, 4.0], [0.0, 0.0]]),
        final=np.array([[[0.0], [0.0]], [[0.0], [6.0]]]),
        output=np.array([4.0, 6.0]),
        va=np.array([4.0, 2.0]),
        taxes=np.zeros(2),
    )
    monkeypatch.setattr(world, "csv_accounts", lambda *args: accounts)
    store = Store(tmp_path)
    revision = store.install("icio", b"synthetic", "2020_SML.csv", 2020)["revision"]
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        response = client.get(
            f"{API}/versions/{revision}/2020/footprint",
            params={"country": "DE", "sector": "I", "demand": 1},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["foreign_output"] == pytest.approx(4)
    assert body["foreign_output_share"] == pytest.approx(4 / 10)
