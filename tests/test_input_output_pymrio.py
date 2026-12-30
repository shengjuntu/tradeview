from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output.pymrio_adapter import system_for
from trade_view.input_output.raw_preview import preview
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router


EXAMPLES = Path(__file__).resolve().parents[1] / "examples/input-output"


def test_pymrio_builds_standard_matrices_from_validated_national_table(tmp_path):
    store = Store(tmp_path)
    revision = store.install(
        "nbs-2023",
        (EXAMPLES / "NBS-2023-yearbook.zip").read_bytes(),
        "yearbook.zip",
    )["revision"]
    table = store.annual(revision, 2023)
    system, labels = system_for(table, cache_key=(str(store.path), revision, 2023))
    assert system.A.shape == (20, 20)
    assert system.L.shape == (20, 20)
    assert labels["codes"][0] == "S01"
    assert float(system.x.iloc[:, 0].sum()) > 0


def test_standard_matrix_and_raw_manifest_api(tmp_path):
    store = Store(tmp_path)
    revision = store.install(
        "nbs-2023",
        (EXAMPLES / "NBS-2023-yearbook.zip").read_bytes(),
        "yearbook.zip",
    )["revision"]
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        standard = client.get(
            f"{API}/versions/{revision}/2023/standard",
            params={"kind": "L", "row_limit": 2, "column_limit": 2},
        )
        assert standard.status_code == 200, standard.text
        body = standard.json()
        assert body["summary"]["backend"]["name"] == "pymrio"
        assert body["shape"] == [20, 20]
        assert len(body["values"]) == 2

        raw = client.get(f"{API}/versions/{revision}/original/preview")
        assert raw.status_code == 200, raw.text
        assert raw.json()["members"]
        assert raw.json()["rows"] == []


def test_raw_preview_reads_a_bounded_csv_member(tmp_path):
    payload = BytesIO()
    with ZipFile(payload, "w") as archive:
        archive.writestr("table.csv", "a,b\n1,2\n3,4\n5,6\n")
    response = preview(
        "table.zip", payload.getvalue(), member="table.csv", offset=1, limit=1
    )
    assert response["rows"] == [["1", "2"]]


def test_batch_fetch_accepts_multiple_source_years(monkeypatch, tmp_path):
    from trade_view.server.routes import input_output as routes

    calls = []

    def submit(key, request, year=None):
        calls.append((key, year))
        return f"job-{key}-{year}"

    monkeypatch.setattr(routes, "_submit_fetch_job", submit)
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        response = client.post(
            f"{API}/sources/batch/fetch",
            json={"items": [{"key": "icio", "year": 2020}, {"key": "figaro", "year": 2020}]},
        )
    assert response.status_code == 202
    assert response.json()["errors"] == []
    assert calls == [("icio", 2020), ("figaro", 2020)]
