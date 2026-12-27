import io
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.input_output import world
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import router


def chain():
    # China supplies Vietnam, Vietnam supplies Germany. German households buy the final good.
    z = np.array([[0, 12, 0], [0, 0, 20], [0, 0, 0]], dtype=float)
    fd = np.zeros((3, 3, 6))
    fd[0, 0, 0] = 8
    fd[2, 2, 0] = 30
    return world.Accounts(
        "icio",
        ["CHN", "VNM", "DEU"],
        ["I"],
        ["制造"],
        z,
        fd,
        np.array([20.0, 20.0, 30.0]),
        np.array([20.0, 8.0, 10.0]),
        np.zeros(3),
    )


def test_third_country_absorption_and_partner_denominator():
    meta, blocks = world.compile_accounts(chain(), 2020)

    def read(a, b, industry="ALL"):
        return world.bilateral(meta, blocks.__getitem__, a, b, industry)

    assert read("CN", "DE")["intermediate"] == read("CN", "DE")["final_sales"] == 0
    assert read("CN", "DE")["value_added"] == pytest.approx(12)
    result = read("VN", "DE", "I")
    assert result["intermediate"] == 20
    assert result["partners"][0] == {"country": "VN", "amount": 20, "share": 1}
    assert result["value_added"] == pytest.approx(8)
    assert read("DE", "DE")["final"]["HFCE"] == 30
    assert read("DE", "CN")["partners"][0]["share"] is None
    assert sum(read(c, "DE")["value_added"] for c in meta["countries"]) == 30
    with pytest.raises(ValueError):
        read("EU", "DE")
    with pytest.raises(ValueError):
        read("CN", "DE", "missing")
    assert "GB" in world.eu_members(2019) and "GB" not in world.eu_members(2020)


def test_bad_control_totals_and_wrong_year_never_publish(tmp_path, monkeypatch):
    store = Store(tmp_path)
    bad = chain()
    bad.va[1] = 65.0
    monkeypatch.setattr(world, "csv_accounts", lambda *args: bad)
    with pytest.raises(ValueError, match="核对"):
        store.install("icio", b"broken", "2020_SML.csv")
    assert not store.catalog()["versions"]
    monkeypatch.setattr(world, "csv_accounts", lambda *args: chain())
    checkpoints = []

    def cancel():
        checkpoints.append(1)
        if len(checkpoints) == 4:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        store.install("icio", b"good", "2020_SML.csv", 2020, cancel)
    assert store.catalog()["versions"] == []
    v = store.install("icio", b"good", "2020_SML.csv")
    assert not store.install("icio", b"good", "2020_SML.csv")["added"]
    assert store.annual(v["revision"], 2020)["countries"] == ["CN", "VN", "DE"]
    with pytest.raises(ValueError, match="其他年份"):
        store.install("icio", b"good", "2019_SML.csv", 2019)
    with pytest.raises(ValueError):
        store.install("icio", b"other", "2019_SML.csv", 2020)


@pytest.fixture(scope="module")
def figaro(tmp_path_factory):
    path = tmp_path_factory.mktemp("actual_figaro")
    store = Store(path)
    name = "FIGARO-2020.zip"
    file = Path(__file__).resolve().parents[1] / "examples" / "input-output" / name
    rev = store.install("figaro", file.read_bytes(), name, 2020)["revision"]
    return path, rev


def test_official_csv_and_accounting(figaro):
    path, rev = figaro
    s = Store(path)
    m = s.annual(rev, 2020)
    assert m["checks"]["industries"] == 3200 and len(m["eu"]) == 27
    assert m["checks"]["absorption_max"] < 1e-5
    assert m["codes"][m["names"].index("汽车、挂车和半挂车")] == "C29"
    name, raw = s.raw(rev)
    assert name == "matrix_eu-ic-io_ind-by-ind_26ed_2020.csv"
    assert s.install("figaro", raw, name, 2020) == {"added": False, "revision": rev}
    with pytest.raises(ValueError), io.BytesIO() as buf:
        with ZipFile(buf, "w") as z:
            z.writestr("wrong_year.csv", b"data")
        s.install("figaro", buf.getvalue(), "annual.zip")


def test_real_partners_api_and_group_aggregation(figaro):
    path, rev = figaro
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    with TestClient(app) as client:
        root = "/api/v1/input-output"
        base = f"{root}/versions/{rev}/2020"
        q = client.get(
            base + "/partners",
            params={"origin": "CN", "destination": "DE", "sector": "C29"},
        ).json()
        assert q["intermediate"] == pytest.approx(2371.838)
        assert q["final_sales"] == pytest.approx(34875.315)
        assert q["value_added"] == pytest.approx(52997.20355)
        assert next(
            r["share"] for r in q["partners"] if r["country"] == "CN"
        ) == pytest.approx(0.01066108879)
        group = client.get(base + "/partners?origin=CN&destination=EU").json()
        assert group["value_added"] == pytest.approx(210056.96682)
        assert client.get(base + "/industry/C29").status_code == 409
        assert client.get(base + "/partners?origin=XX").status_code == 422
        assert client.get(base + "/partners?sector=c15").status_code == 422
        assert client.post(root + "/sources/figaro/fetch?year=1990").status_code == 422
        assert client.post(root + "/sources/icio/fetch?year=1995").status_code == 422
