import io
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output import export_value, world
from trade_view.input_output.store import Store
from trade_view.server.jobs import JobManager, SQLiteJobDatabase
from trade_view.server.routes.input_output import router


def loop():
    return world.Accounts(
        "icio",
        ["CHN", "DEU"],
        ["S"],
        ["产业"],
        np.array([[0.0, 4.0], [2.0, 0.0]]),
        np.array([[4.0, 2.0], [2.0, 4.0]])[:, :, None],
        np.array([10.0, 8.0]),
        np.array([8.0, 4.0]),
        np.zeros(2),
    )


def read(t, exporter="CN", partner="ALL", sector="ALL"):
    meta, _ = world.compile_accounts(t, 2020)
    block = export_value.compile_exports(t)[meta["countries"].index(exporter)]
    return export_value.result(meta, block, exporter, partner, sector)


def test_round_trip_known_values():
    # Two economies, one sector. B11=10/9; A12=1/2, A21=1/5.
    r = read(loop())
    assert (r["intermediate_exports"], r["final_exports"]) == (4, 2)
    assert [c["amount"] for c in r["components"]] == pytest.approx(
        [16 / 9, 16 / 9, 56 / 45, 2 / 9, 2 / 9, 24 / 45, 2 / 9, 0]
    )
    assert r["difference"] == pytest.approx(0)
    assert sum(c["per_100"] for c in r["components"]) == pytest.approx(100)


def test_three_country_chain_tax_and_no_exports():
    # CN supplies 12 to VN, VN supplies 20 to DE. Germany purchases its final output locally.
    z = np.array([[0, 12, 0], [0, 0, 20], [0, 0, 0]], dtype=float)
    fd = np.diag([8.0, 0.0, 30.0])[:, :, None]
    t = world.Accounts(
        "icio",
        ["CHN", "VNM", "DEU"],
        ["S"],
        ["产业"],
        z,
        fd,
        np.array([20.0, 20.0, 30.0]),
        np.array([15.0, 8.0, 10.0]),
        np.array([5.0, 0.0, 0.0]),
    )

    def amounts(r):
        return {c["code"]: c["amount"] for c in r["components"]}

    cn, vn = amounts(read(t)), amounts(read(t, "VN", "DE"))
    assert (cn["domestic_intermediate"], cn["valuation"]) == pytest.approx((9, 3))
    assert (
        vn["domestic_intermediate"],
        vn["foreign_intermediate"],
        vn["valuation"],
    ) == pytest.approx((8, 9, 3))
    assert all(c["per_100"] is None for c in read(t, "DE")["components"])
    with pytest.raises(ValueError):
        read(t, "CN", "CN")


def test_cached_upgrade_atomicity_and_real_job(tmp_path, monkeypatch):
    database = Store(tmp_path)
    monkeypatch.setattr(world, "csv_accounts", lambda *args: loop())
    rev = database.install("icio", b"archived", "2020_SML.csv")["revision"]
    meta = database.annual(rev, 2020)
    # Reopen an older installation which lacks the additive cache table.
    with database.connect() as db:
        db.execute("DROP TABLE export_block")
    database = Store(tmp_path)
    calls = 0

    def interrupt():
        nonlocal calls
        calls += 1
        if calls == 6:
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        database.build_exports(rev, 2020, meta, interrupt)
    assert database.export_block(rev, 2020, "CN") is None
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    manager = JobManager(SQLiteJobDatabase(tmp_path / "jobs.sqlite"))
    app.state.job_manager = manager
    base = f"/api/v1/input-output/versions/{rev}/2020/export-content"
    try:
        with TestClient(app) as client:
            assert client.get(base).json()["state"] == "unprepared"
            assert client.get(base + "?partner=CN").status_code == 422
            job = client.post(base + "/build").json()["job_id"]
            for _ in range(100):
                if manager.get_job(job)["status"] == "success":
                    break
                time.sleep(0.05)
            assert manager.get_job(job)["status"] == "success"
            assert (
                client.get(base + "?partner=DE&sector=S").json()["gross_exports"] == 6
            )
            assert client.post(base + "/build").json() == {"state": "ready"}
            assert client.get(base.replace("/2020/", "/2016/")).status_code == 404
    finally:
        manager.shutdown()


def test_official_export_rows_and_partner_industry_totals(tmp_path):
    source = (
        Path(__file__).resolve().parents[1] / "examples/input-output/FIGARO-2020.zip"
    )
    database = Store(tmp_path)
    rev = database.install("figaro", source.read_bytes(), source.name)["revision"]
    meta = database.annual(rev, 2020)
    database.build_exports(rev, 2020, meta)
    block = database.export_block(rev, 2020, "CN")

    def pick(partner, sector):
        return export_value.result(meta, block, "CN", partner, sector)

    china = pick("ALL", "ALL")
    frame = pd.read_csv(io.BytesIO(database.raw(rev)[1]), index_col=0)
    exports = frame.loc[
        frame.index.str.startswith("CN_"), ~frame.columns.str.startswith("CN_")
    ]
    assert china["gross_exports"] == pytest.approx(exports.to_numpy().sum())
    # Independently calculated in version 5.28 by the final-demand method.
    with database.connect() as conn:
        previous = conn.execute(
            "SELECT data FROM world_block WHERE revision=? AND year=2020 AND country='CN'",
            (rev,),
        ).fetchone()[0]
    with np.load(io.BytesIO(previous)) as data:
        absorbed_abroad = data["v"][:, np.array(meta["countries"]) != "CN"].sum()
    assert sum(c["amount"] for c in china["components"][:2]) == pytest.approx(
        absorbed_abroad, abs=1e-6, rel=0
    )
    cars = pick("ALL", "C29")
    assert cars["gross_exports"] == pytest.approx(exports.loc["CN_C29"].sum())
    assert cars["difference"] == pytest.approx(0, abs=1e-7)
    assert cars["gross_exports"] == pytest.approx(87495.464)

    def values(r):
        return np.array([c["amount"] for c in r["components"]])

    for rset, total in (
        ([pick(c, "C29") for c in meta["countries"] if c != "CN"], cars),
        ([pick(c, "C29") for c in meta["eu"]], pick("EU", "C29")),
        ([pick("ALL", i) for i in meta["codes"]], china),
    ):
        assert all(r["balanced"] for r in rset)
        np.testing.assert_allclose(
            sum(values(r) for r in rset), values(total), rtol=1e-11
        )
