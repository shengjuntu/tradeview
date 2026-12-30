import copy
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output.linkage_analysis import calculate
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/input-output/NBS-2023-yearbook.zip"


def _store_with_two_years(tmp_path):
    store = Store(tmp_path)
    revision = store.install("nbs-2023", EXAMPLE.read_bytes(), "yearbook.zip")["revision"]
    older = copy.deepcopy(store.annual(revision, 2023))
    older["year"] = 2022
    older["go"][8] -= 1000
    with store.connect() as db:
        db.execute(
            "INSERT INTO annual VALUES(?,?,?)",
            (revision, 2022, gzip.compress(json.dumps(older, ensure_ascii=False).encode())),
        )
    return store, revision


def test_basic_linkage_analysis_returns_normalized_forward_and_backward_indices(tmp_path):
    store, revision = _store_with_two_years(tmp_path)
    result = calculate(store.annual(revision, 2023))
    assert len(result["rows"]) == 20
    assert {"backward_index", "forward_index", "key_sector"} <= result["rows"][0].keys()
    assert result["key_sectors"]


def test_comparison_api_returns_selected_years_and_series(tmp_path):
    store, revision = _store_with_two_years(tmp_path)
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        response = client.get(
            f"{API}/versions/{revision}/comparison",
            params={"years": "2022,2023", "codes": "S09,S08", "metric": "go"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["year"] for row in body["years"]] == [2022, 2023]
    assert [row["code"] for row in body["series"]] == ["S09", "S08"]
    assert len(body["series"][0]["values"]) == 2


def test_linkage_analysis_api_supports_total_basis(tmp_path):
    store, revision = _store_with_two_years(tmp_path)
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        response = client.get(f"{API}/versions/{revision}/2023/linkage-analysis")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["basis"] == "total"
    assert body["rows"][0]["backward_total"] >= 0
