"""Release-specific checks, including controls independent of the import path."""

import csv
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output import nbs, store
from trade_view.input_output.analysis import matrix, sector, validate
from trade_view.input_output.linkages import InsufficientData, analyse
from trade_view.server.routes.input_output import API, router

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/input-output"


def test_release_all_reference_tables():
    assert store.SOURCES[nbs.SOURCE].years == (
        2002,
        2005,
        2007,
        2010,
        2012,
        2015,
        2017,
        2020,
        2023,
    )
    assert store.default_year(nbs.SOURCE) == 2023
    with (EXAMPLES / "China-IOT-2002-2023.csv").open(encoding="utf-8-sig") as src:
        entries = {(int(r["统计年"]), r["组内编号"]): r for r in csv.DictReader(src)}
    assert len(entries) == 156
    compared = matched = missing = cells = 0
    for year in store.SOURCES[nbs.SOURCE].years:
        t = nbs.compile_table(year)
        validate(t)
        v = t["verification"]
        for field in ("complete", "direct"):
            if field in v:
                ref = v[field]
                compared += ref["compared"]
                matched += ref["passed"]
                missing += ref["missing"]
        cells += v.get("split_cells", 0)
        assert bool(v["warnings"]) == (year == 2015)
        for k in t["codes"]:
            r = entries[year, k]
            assert sector(t, k)["go"] == pytest.approx(float(r["总产出"]))
            if year < 2017:
                with pytest.raises(InsufficientData):
                    analyse(t, k)
                assert not r["国内产出乘数"]
            else:
                result = analyse(t, k)
                assert result["multiplier"] == pytest.approx(float(r["国内产出乘数"]))
                if (year, k) == (2023, "S18"):
                    assert result["exports"] is None
                    assert not r["进口投入占国产品出口比例"]
                else:
                    assert result["exports"]["share"] == pytest.approx(
                        float(r["进口投入占国产品出口比例"])
                    )
    assert (compared, matched, missing, cells) == (3211, 3210, 835, 978)


@pytest.mark.parametrize("year", [2017, 2020, 2023])
def test_final_demand_reconstructs_published_output(year):
    t = nbs.compile_table(year)
    n = len(t["codes"])
    # Published domestic final-use totals, distinct from industry outputs.
    f = np.array(nbs.EDITIONS[str(year)]["split"], float)[:n, n + 5]
    predicted = {c: 0 for c in t["codes"]}
    for k, demand in zip(t["codes"], f, strict=True):
        # Final demand may be negative after inventory drawdowns.
        for row in analyse(t, k)["industries"]:
            predicted[row["code"]] += demand * row["total"]
    assert np.max(np.abs(np.array(list(predicted.values())) - t["go"])) < 0.5
    assert t["verification"]["split_gap"] == 0.1


def test_independent_2023_transcription(tmp_path):
    db = store.Store(tmp_path)
    rev = db.install(
        "nbs-2023", (EXAMPLES / "NBS-2023-yearbook.zip").read_bytes(), "base.zip"
    )["revision"]
    old = db.annual(rev, 2023)
    new = nbs.compile_table(2023)
    for k in ("names", "go", "ii", "va"):
        assert old[k] == new[k]
    np.testing.assert_allclose(
        matrix(new), np.array(matrix(old), float), atol=0.100001, rtol=0
    )
    assert analyse(new, "S09")["exports"]["share"] == pytest.approx(0.227463703)


def test_anomaly_policy_and_missing_cells(monkeypatch):
    t = nbs.compile_table(2015)
    assert t["verification"]["warnings"][0]["published"] == 0.042517
    assert t["verification"]["warnings"][0]["computed"] == 0.329049
    assert nbs.compile_table(2002)["verification"]["direct"]["missing"] == 248
    r = nbs.EDITIONS["2015"]
    modified = [row[:] for row in r["direct"]]
    modified[0][0] = 42
    monkeypatch.setitem(r, "direct", modified)
    with pytest.raises(ValueError, match="直接消耗系数"):
        nbs.compile_table(2015)


def test_year_upload_provenance_and_trend(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    url = API + "/sources/nbs-history/import"
    with TestClient(app) as c:
        description = c.get(API).json()["sources"][nbs.SOURCE]
        assert description["year_info"]["2017"]["split"]
        assert not description["year_info"]["2005"]["split"]
        for index, y in enumerate([2023, 2017, 2020, 2015], 1):
            record = nbs.EDITIONS[str(y)]
            parts = [u.encode() for u in record["urls"]]
            body = nbs.bundle(y, parts)

            def submit(payload, year=y):
                return c.post(url, params={"year": year}, content=payload)

            assert submit(body).status_code == 422
            monkeypatch.setitem(
                record, "sha256", [sha256(b).hexdigest() for b in parts]
            )
            assert submit(body).json() == {"revision": index, "added": True}
            alternate = BytesIO()
            with ZipFile(alternate, "w") as archive:
                for name, b in reversed(
                    list(zip(nbs.filenames(y), parts, strict=True))
                ):
                    archive.writestr(name, b)
            assert not submit(alternate.getvalue()).json()["added"]
            assert submit(body, 2018).status_code == 422
            assert submit(b"bad-zip").status_code == 422
            assert submit(nbs.bundle(y, [b"tamper", *parts[1:]])).status_code == 422
        assert len(c.get(API).json()["versions"]) == 4
        v = c.get(API + "/versions/1/2023").json()
        assert v["verification"]["split_cells"] == 400
        assert v["verification"]["reported"]["Imports"][12][0] is None
        trend = c.get(API + "/versions/3/trend/S09?reference_year=2020").json()
        assert [x["year"] for x in trend] == [2017, 2020]
        assert [x["export_share"] for x in trend] == pytest.approx(
            [0.265736185, 0.257912915]
        )
        assert (
            c.get(API + "/versions/4/2015/industry/S09/linkages").json()["available"]
            is False
        )


def test_download_member_order_and_oecd_refusal(monkeypatch):
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if request.url.host == "webfs-sti.oecd.org":
            return httpx.Response(403)
        return httpx.Response(200, content=str(request.url).encode())

    client = httpx.Client
    monkeypatch.setattr(
        store.httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    progress = []
    body, name = store.download(
        store.SOURCES[nbs.SOURCE], lambda a, _: progress.append(a), 2017
    )
    assert calls == nbs.EDITIONS["2017"]["urls"]
    assert calls[-1].endswith("/2020/html/C0321.jpg")
    assert progress == sorted(progress)
    assert name == "NBS-2017.zip"
    with ZipFile(BytesIO(body)) as z:
        assert z.namelist() == nbs.filenames(2017)
    with pytest.raises(ValueError, match="2020-2024_EXT.zip"):
        store.download(store.SOURCES["icio-cn-2026"], lambda *_: None, 2024)
