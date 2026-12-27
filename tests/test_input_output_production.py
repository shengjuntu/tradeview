import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output import production, world
from trade_view.input_output.store import Store
from trade_view.server.jobs import JobManager, SQLiteJobDatabase
from trade_view.server.routes.input_output import router


def toy(z, final, sectors=1):
    z = np.asarray(z, dtype=float)
    countries = ["CHN", "DEU", "VNM", "USA"][: len(z) // sectors]
    codes = [f"i{i}" for i in range(sectors)]
    demand = np.asarray(final, dtype=float)[:, :, None]
    output = z.sum(1) + demand.sum((1, 2))
    return world.Accounts(
        "icio",
        countries,
        codes,
        codes,
        z,
        demand,
        output,
        output - z.sum(0),
        np.zeros_like(output),
    )


def test_tree_with_final_exports_and_unequal_forward_backward_lengths():
    # 2 units from country A enter B, which supplies its own households and C.
    # B's own VA going to C passes through B,C,D. B's final production uses A,B.
    z = np.diag([2.0, 3.0, 5.0], 1)
    t = toy(z, np.diag([0.0, 2.0, 0.0, 6.0]))
    a, b, c, d = production.calculate(t)
    assert a["forward"]["total"] == pytest.approx((2 * 2 + 3 * 4) / 5)
    assert b["forward"]["total"] == pytest.approx((2 + 3 * 3) / 5)
    assert b["forward"]["gvc"] == pytest.approx(3)
    assert b["forward"]["abroad"] == pytest.approx(2)
    assert b["backward"]["gvc"] == pytest.approx(2)
    assert b["position"] == pytest.approx(1.5)
    assert c["backward"]["gvc"] is None
    assert d["position"] is None
    direct = toy([[0, 0], [0, 0]], [[1, 4], [0, 1]])
    selling = production.calculate(direct)[0]
    assert selling["forward"]["total"] == 1
    assert selling["forward"]["total_abroad"] == 0
    assert selling["forward"]["gvc"] is None
    assert selling["position"] is None


def test_return_home_and_inactive_sectors():
    z = np.zeros((6, 6))
    # CN1 -> CN2 -> DE1 -> CN3. Two crossings but just one stage abroad.
    z[0, 1] = z[1, 3] = z[3, 2] = 10
    fd = np.zeros((6, 2))
    fd[2, 0] = 10
    rows = production.calculate(toy(z, fd, 3))
    f, b = rows[0]["forward"], rows[2]["backward"]
    for r in (f, b):
        assert (r["gvc"], r["home"], r["abroad"], r["crossings"]) == (4, 3, 1, 2)
    assert (f["before"], f["after"]) == (2, 2)
    assert (b["before"], b["after"]) == (3, 1)
    assert rows[-1]["forward"]["reason"] == "行业总产出为零"


def test_repeated_two_country_loop_and_invalid_system():
    t = toy([[0, 4], [4, 0]], np.diag([4.0, 4.0]))
    for r in production.calculate(t):
        assert r["position"] == pytest.approx(1)
        for side in ["forward", "backward"]:
            d = r[side]
            assert d["total"] == pytest.approx(2)
            assert d["gvc"] == pytest.approx(3)
            assert d["crossings"] == pytest.approx(2)
            assert d["abroad"] == pytest.approx(4 / 3)
    with pytest.raises(ValueError, match="不可解"):
        production.calculate(toy([[0, 4], [4, 0]], np.zeros((2, 2))))


def test_cache_migration_retry_and_incompatible_revisions(tmp_path, monkeypatch):
    s = Store(tmp_path)
    t = toy([[0, 4], [4, 0]], np.diag([4.0, 4.0]))
    monkeypatch.setattr(world, "csv_accounts", lambda *args: t)
    v = s.install("icio", b"old", "2020_SML.csv", 2020)["revision"]
    m = s.annual(v, 2020)
    s.build_exports(v, 2020, m)
    original = s.export_block(v, 2020, "CN")
    with closing(s.connect()) as db, db:
        db.execute("DROP TABLE production_length")
    s = Store(tmp_path)
    count = 0

    def cancel():
        nonlocal count
        count += 1
        if count == 6:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        s.build_lengths(v, 2020, m, cancel)
    assert not s.has_lengths(v, 2020)
    s.build_lengths(v, 2020, m)
    assert s.export_block(v, 2020, "CN") == original
    s.install("icio", b"revised", "2020_SML.csv", 2020)
    t.sectors = ["another sector"]
    s.install("icio", b"other", "2019_SML.csv", 2019)
    series = s.length_series(m, "CN", "i0")
    assert [r["state"] for r in series] == ["incompatible", "ready", "unprepared"]
    assert series[1]["position"] == pytest.approx(1)
    assert series[1]["sha"] != series[2]["sha"]
    with pytest.raises(ValueError):
        s.length_series(m, "EU", "i0")


def test_official_lengths_api_and_persistence(tmp_path):
    s = Store(tmp_path)
    files = Path(__file__).resolve().parents[1] / "examples/input-output"
    raw = files / "FIGARO-2020.zip"
    rev = s.install("figaro", raw.read_bytes(), raw.name)["revision"]
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    manager = JobManager(SQLiteJobDatabase(tmp_path / "jobs.sqlite"))
    app.state.job_manager = manager
    base = f"/api/v1/input-output/versions/{rev}/2020/production-length"
    try:
        with TestClient(app) as client:
            q = base + "?country=CN&sector=C29"
            assert client.get(q).json()["series"][0]["state"] == "unprepared"
            assert client.get(base + "?country=CN&sector=XX").status_code == 422
            assert client.get(q.replace("/2020/", "/1991/")).status_code == 404
            job = client.post(base + "/build").json()["job_id"]
            assert client.post(base + "/build").json().get("job_id", job) == job
            for _ in range(600):
                if manager.get_job(job)["terminal"]:
                    break
                time.sleep(0.05)
            assert manager.get_job(job)["status"] == "success"
            assert client.post(base + "/build").json() == {"state": "ready"}
            r = client.get(q).json()["series"][0]
            assert r["forward"]["total"] == pytest.approx(1.75909027)
            assert r["backward"]["gvc"] == pytest.approx(4.84844118)
            assert r["position"] == pytest.approx(0.75575134)
            assert r["forward"]["abroad"] == pytest.approx(1.7643721)
            assert (
                client.get(base + "?country=DE&sector=C29").json()["series"][0]["state"]
                == "ready"
            )
            old = files / "CHN_NIOT_nov16.xlsx"
            domestic = s.install("wiod-china", old.read_bytes(), old.name)["revision"]
            assert (
                client.post(
                    f"/api/v1/input-output/versions/{domestic}/2014/production-length/build"
                ).status_code
                == 409
            )
    finally:
        manager.shutdown()
