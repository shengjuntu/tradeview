from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from trade_view.input_output.linkages import InsufficientData, analyse
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "input-output"


@pytest.fixture
def two_sectors():
    return {
        "codes": ["A", "B"],
        "names": ["原料", "制品"],
        "unit": "百万",
        "matrix": {"Domestic": [[0, 20], [0, 0]], "Imports": [[5, 10], [-1, 0]]},
        "go": [100, 100],
        "final": {"Domestic": {"EXP": [0, 50]}, "Imports": {"EXP": [0, 900]}},
    }


def test_direction_scenario_and_domestic_exports(two_sectors):
    t = two_sectors
    r = analyse(t, "B", 200)
    assert [r[k] for k in ("first", "later", "total", "multiplier")] == pytest.approx(
        [40, 0, 240, 1.2]
    )
    assert [(x["code"], x["total"]) for x in r["industries"]] == [("B", 200), ("A", 40)]
    assert r["exports"] == pytest.approx(
        {"base": 50, "direct": 5, "indirect": 0.4, "total": 5.4, "share": 0.108}
    )
    assert analyse(t, "B", 1)["exports"] == r["exports"]
    assert analyse(t, "A")["exports"]["share"] is None
    del t["matrix"]["Imports"]
    t["import_inputs"] = [4, 10]
    assert analyse(t, "B")["exports"] == r["exports"]
    del t["import_inputs"]
    no_imports = analyse(t, "B")
    assert no_imports["exports"] is None and no_imports["multiplier"] == r["multiplier"]


def test_repeated_supplier_rounds(two_sectors):
    t = two_sectors
    t["matrix"]["Domestic"][1][0] = 50
    r = analyse(t, "B", 90)
    assert [r[k] for k in ("first", "later", "total")] == pytest.approx([18, 12, 120])


def test_missing_and_zero_outputs(two_sectors):
    t = two_sectors
    t["go"][0] = 0
    with pytest.raises(InsufficientData, match="所选行业"):
        analyse(t, "A")
    with pytest.raises(InsufficientData, match="零产出行业"):
        analyse(t, "B")
    t["matrix"]["Domestic"][0][1] = 0
    t["matrix"]["Imports"] = [[0, 10], [0, 0]]
    r = analyse(t, "B")
    assert r["inactive"] == ["A"] and r["exports"]["direct"] == 5
    t["matrix"]["Domestic"][1][1] = 100
    with pytest.raises(InsufficientData, match="稳定"):
        analyse(t, "B")
    t["matrix"]["Domestic"][1][1] = None
    with pytest.raises(InsufficientData, match="缺值"):
        analyse(t, "B")
    with pytest.raises(ValueError, match="最终需求"):
        analyse(t, "B", 0)


def test_official_ons_full_inverse_and_import_content(tmp_path):
    p = EXAMPLES / "ONS-2022-revised.xlsx"
    store = Store(tmp_path)
    rev = store.install("ons-2022", p.read_bytes(), p.name)["revision"]
    t = store.annual(rev, 2022)
    codes = t["codes"]
    w = load_workbook(p, read_only=True, data_only=True)
    try:
        inverse = list(w["Leontief"].values)
        published = np.array(
            [row[2 : 2 + len(codes)] for row in inverse[7 : 7 + len(codes)]],
            dtype=float,
        )
        assert list(inverse[4][2 : 2 + len(codes)]) == codes
        effects = {r[0]: r[3] for r in list(w["Effects"].values)[6:]}
    finally:
        w.close()
    assert len(codes) == 103
    for j, code in enumerate(codes):
        r = analyse(t, code)
        column = {v["code"]: v["total"] for v in r["industries"]}
        np.testing.assert_allclose(
            [column[k] for k in codes], published[:, j], atol=1e-11
        )
        e = r["exports"]
        if e["base"]:
            assert e["share"] == pytest.approx(effects[code], abs=1e-11)


def test_capability_and_parameter_errors_through_http(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    client = TestClient(app)
    s = Store(tmp_path)
    rev = s.install(
        "nbs-2023", (EXAMPLES / "NBS-2023-yearbook.zip").read_bytes(), "nbs.zip"
    )["revision"]
    base = f"{API}/versions/{rev}/2023/industry/"
    assert "国产" in client.get(base + "S09/linkages").json()["reason"]
    assert client.get(base + "S09/linkages?demand=-3").status_code == 422
    assert client.get(base + "unknown/linkages").status_code == 404
    assert (
        client.post(API + "/sources/estat-fr-2022/import", content=b"[]").status_code
        == 422
    )
    assert len(s.catalog()["versions"]) == 1


def test_bea_rectangular_import_use_and_published_reconciliation(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    client = TestClient(app)
    raw = (EXAMPLES / "BEA-imports-1997-2023.xlsx").read_bytes()
    rev = client.post(API + "/sources/bea-import-use/import", content=raw).json()[
        "revision"
    ]
    base = f"{API}/versions/{rev}"
    t = client.get(base + "/2023").json()
    assert t["basis"] == "import_use" and not t["has_domestic"]
    assert (len(t["row_codes"]), len(t["codes"])) == (73, 71)
    assert t["checks"]["published_imports"] == 3548701
    d = client.get(base + "/2023/industry/111CA").json()
    assert (d["listed_total"], d["listed"]) == (20326, 34)
    assert d["products"][0]["cell"] == "2023!C21"
    assert any(r["amount"] is None for r in d["products"])
    assert client.get(base + "/2004").json()["checks"]["partial_subtotals"] == 1
    assert not client.get(base + "/2023/industry/111CA/linkages").json()["available"]
    trend = client.get(base + "/trend/111CA?reference_year=2023").json()
    assert [r["year"] for r in trend] == list(range(1997, 2024))
    assert trend[-1]["listed_total"] == 20326
