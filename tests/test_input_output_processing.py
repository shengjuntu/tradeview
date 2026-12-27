from contextlib import closing
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output import processing as p
from trade_view.input_output import world
from trade_view.input_output.catalog import SOURCES, WORLD_FILES
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import API, router


def test_source_coverage_and_identities():
    files = WORLD_FILES[p.SOURCE]
    assert list(SOURCES[p.SOURCE].years) == list(range(1995, 2019))
    assert len({f["bundle"] for f in files.values()}) == 5
    assert len({bytes.fromhex(f["sha256"]) for f in files.values()}) == 24
    assert all(f["name"] == f"ICIO2021_{y}.csv" for y, f in files.items())
    assert len(p.CODES) == len(set(p.LABEL_IDS)) == 45
    assert len(p.AREAS) == 67
    assert all(k in world.SECTOR_NAMES for k in p.LABEL_IDS)


@pytest.fixture()
def grouped(monkeypatch):
    # A complete one-industry fixture. Domestic CN1 supplies 40 to CN2.
    areas = ["DEU", "MEX", "CHN"]
    producers = areas + ["MX1", "MX2", "CN1", "CN2"]
    for k, v in (
        ("CODES", ["26"]),
        ("LABEL_IDS", ["C26"]),
        ("AREAS", areas),
        ("PRODUCERS", producers),
    ):
        monkeypatch.setattr(p, k, v)
    codes = [k + "_26" for k in producers]
    df = pd.DataFrame(
        0.0,
        index=codes + [k + "_TAXSUB" for k in areas] + ["VALU", "OUTPUT"],
        columns=codes
        + [k + "_" + f for k in areas for f in world.FINAL["icio"]]
        + ["TOTAL"],
    )
    df.loc["DEU_26", ["CN1_26", "CN2_26"]] = 20
    df.loc["CN1_26", ["CN2_26", "DEU_HFCE"]] = [40, 60]
    df.loc["CN2_26", ["MX1_26", "MX2_26", "MEX_HFCE"]] = [50, 20, 10]
    df.loc[["MX1_26", "MX2_26"], "MEX_HFCE"] = [50, 20]
    df.loc["VALU", ["DEU_26", "CN1_26", "CN2_26"]] = [40, 75, 18]
    df.loc["CHN_TAXSUB", ["CN1_26", "CN2_26"]] = [5, 2]
    df["TOTAL"] = df.sum(axis=1)
    df.loc["OUTPUT"] = df.sum()
    files = WORLD_FILES[p.SOURCE]
    bodies = {}
    out = BytesIO()
    with ZipFile(out, "w") as z:
        for y in range(2015, 2019):
            b = df.to_csv().encode() + b"\n" * (y - 2015)
            entry = files[str(y)]
            monkeypatch.setitem(entry, "sha256", sha256(b).hexdigest())
            bodies[y] = b
            z.writestr(entry["name"], b)
    return out.getvalue(), bodies


def test_domestic_supply_is_not_an_export(grouped):
    meta = p._parse(grouped[1][2018], 2018)
    r = p.report(meta)
    assert r["cn1"]["exports"] == 60
    assert r["cn2"]["exports"] == 80
    assert r["processing_share"] == pytest.approx(80 / 140)
    assert r["cn2"]["direct"] == 20
    assert r["cn2"]["indirect"] == pytest.approx(8)
    assert r["cn2"]["value_added"] == pytest.approx(48)
    assert r["cn2"]["taxes"] == pytest.approx(4)
    assert r["total"]["import_share"] == pytest.approx(40 / 140)
    assert r["total"]["residual"] == pytest.approx(0)
    assert r["sectors"][0]["share"] == r["processing_share"]
    eu = p.report(meta, "26", "EU")
    assert eu["members"] == ["DE"]
    assert eu["total"]["exports"] == 60
    assert eu["cn2"]["import_share"] is None
    mx = p.report(meta, "26", "MX")
    assert mx["total"]["intermediate"] == 70
    assert mx["total"]["final"] == 10
    assert mx["cn1"]["import_share"] is None


def test_reject_double_counting_and_invalid_annual_data(grouped):
    df = pd.read_csv(BytesIO(grouped[1][2018]), index_col=0)
    df.loc["CHN_26", "CHN_26"] = 1
    with pytest.raises(ValueError, match="总产出"):
        p._parse(df.to_csv().encode(), 2018)
    df.loc["OUTPUT", "CHN_26"] = df.loc["CHN_26", "TOTAL"] = 1
    with pytest.raises(ValueError, match="重复计量"):
        p._parse(df.to_csv().encode(), 2018)
    with pytest.raises(ValueError, match="完整"):
        p._parse(df.drop(index="CN2_26").to_csv().encode(), 2018)


def test_coefficient_guards():
    zero = np.zeros(1)
    one = np.ones(1)
    m = np.eye(1)
    assert not p.coefficients(m * 0, zero, zero, zero, zero).any()
    with pytest.raises(ValueError, match="不可解"):
        p.coefficients(m, zero, zero, zero, one)
    with pytest.raises(ValueError, match="零产出"):
        p.coefficients(m, zero, zero, zero, zero)
    with pytest.raises(ValueError, match="还原产出"):
        p.coefficients(m * 0, zero, zero, zero, one)


def test_batch_is_atomic_and_years_are_pinned(tmp_path, grouped):
    s = Store(tmp_path)
    raw, annual = grouped
    calls = 0

    def cancel():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("cancel")

    with pytest.raises(RuntimeError, match="cancel"):
        s.install(p.SOURCE, raw, "bundle.zip", checkpoint=cancel)
    with pytest.raises(ValueError, match="校验值"):
        s.install(p.SOURCE, annual[2015], "ICIO2021_2018.csv")
    with pytest.raises(ValueError, match="完整"):
        s.install(p.SOURCE, raw, "bundle.zip", 2009)
    with closing(s.connect()) as db:
        for table in ("annual", "revision"):
            assert db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0
    first = s.install(p.SOURCE, raw, "bundle.zip")
    assert s.install(p.SOURCE, raw, "bundle.zip", 2015) == {
        "revision": first["revision"],
        "added": False,
    }
    new = s.install(p.SOURCE, annual[2018], "ICIO2021_2018.csv")["revision"]
    series = s.processing_report(new, s.annual(new, 2018), "26", "MX")["series"]
    assert [r["year"] for r in series] == list(range(2015, 2019))
    assert series[-1]["revision"] == new
    assert all(r["exports"] == 80 for r in series)


def test_processing_api_filters_and_boundaries(tmp_path, grouped):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    with TestClient(app) as c:
        r = c.post(
            f"{API}/sources/{p.SOURCE}/import",
            content=grouped[0],
            headers={"X-Filename": "bundle.zip"},
        )
        assert r.status_code == 200, r.text
        rev = r.json()["revision"]
        url = f"{API}/versions/{rev}"
        assert c.get(url + "/original").content == grouped[0]
        assert "amounts" not in c.get(url + "/2018").json()
        path = url + "/2018/processing"
        assert c.get(path + "?sector=26&partner=MX").json()["total"]["exports"] == 80
        for query in ["?partner=CN", "?sector=29"]:
            assert c.get(path + query).status_code == 422
        assert c.get(url + "/2018/industry/26").status_code == 409
        assert c.post(url + "/2018/production-length/build").status_code == 409
        assert c.get(url + "/2018/export-content").status_code == 409


@pytest.fixture
def extended(monkeypatch, grouped):
    monkeypatch.setattr(
        p, "SCHEMA", {"areas": ["A2_X", "MEX", "CHN"], "codes": ["C26"]}
    )
    data = grouped[1][2018].replace(b"DEU_", b"A2_X_").replace(b"_26", b"_C26")
    old = pd.read_csv(BytesIO(data), index_col=0)
    df = old.iloc[:7].copy()
    df.loc["TLS"] = old.iloc[7:10].sum()
    df.loc["VA"] = old.loc["VALU"]
    df.loc["OUT"] = old.loc["OUTPUT"]
    return df.rename(columns={"TOTAL": "OUT"})


def test_extended_series_isolated_and_region_codes(tmp_path, grouped, extended):
    store = Store(tmp_path)
    store.install(p.SOURCE, grouped[0], "bundle.zip", 2018)
    data = extended.to_csv().encode()
    rev = store.install(p.EXTENDED, data, "2024_EXT.csv", 2024)["revision"]
    t = store.annual(rev, 2024)
    assert t["member_sha"] == sha256(data).hexdigest()
    r = store.processing_report(rev, t, "C26", "ALL")
    assert [v["year"] for v in r["series"]] == [2024]
    assert r["processing_share"] == pytest.approx(80 / 140)
    assert p.report(t, "C26", "A2_X")["cn1"]["exports"] == 60
    assert p.report(t, "C26", "MX")["cn2"]["exports"] == 80


def test_extended_reject_missing_duplicate_or_wrong_year(extended):
    raw = extended.to_csv().encode()
    with pytest.raises(ValueError, match="年份"):
        p.read_extended(raw, "2023_EXT.csv", 2024, None)
    with pytest.raises(ValueError, match="官方目录"):
        p.read_extended(raw.replace(b"\nTLS,", b"\nTAX,"), "2024.csv", 2024, None)
    with pytest.raises(ValueError, match="完整"):
        p.read_extended(raw.replace(b"40.0,", b",", 1), "2024.csv", 2024, None)
    with pytest.raises(ValueError, match="缺少中国"):
        p.read_extended((extended * 0).to_csv().encode(), "2024.csv", 2024, None)
    z = BytesIO()
    with ZipFile(z, "w") as archive:
        for i in range(2020, 2025):
            archive.writestr(f"{i}.csv", raw)
    with pytest.raises(ValueError, match="相同"):
        p.read_extended(z.getvalue(), "bundle.zip", 2024, None)


def test_extended_published_coordinates():
    assert len(p.SCHEMA["areas"]) == 96
    assert len(set(p.SCHEMA["codes"])) == 50
    assert set(p.SCHEMA["codes"]).issubset(world.SECTOR_NAMES)
    assert "A2_X" in p.SCHEMA["areas"] and "C17_18" in p.SCHEMA["codes"]
    assert SOURCES[p.EXTENDED].years == tuple(range(1995, 2025))
    assert WORLD_FILES[p.EXTENDED]["2024"]["bundle"] == "2020-2024_EXT.zip"
    assert len({world.ISO.get(k, k) for k in p.SCHEMA["areas"]}) == 96
