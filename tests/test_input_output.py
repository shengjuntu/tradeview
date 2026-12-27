from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from trade_view.input_output.analysis import import_share, sector
from trade_view.input_output.store import Store
from trade_view.server.routes.input_output import router


def sample():
    return (
        Path(__file__).resolve().parents[1]
        / "examples/input-output/NBS-2023-yearbook.zip"
    ).read_bytes()


def test_printed_table_matches_publisher_and_uses_sheet_axes(tmp_path):
    store = Store(tmp_path)
    rev = store.install("nbs-2023", sample(), "yearbook.zip")["revision"]
    table = store.annual(rev, 2023)
    detail = sector(table, "S09")
    assert (detail["ii"], detail["va"], detail["go"]) == (407628.3, 114338.1, 521966.4)
    supplier = next(r for r in detail["suppliers"] if r["code"] == "S08")
    assert supplier["amount"] == 64845.6
    assert supplier["share"] == pytest.approx(64845.6 / 407628.3)
    assert supplier["coefficient"] == pytest.approx(64845.6 / 521966.4)
    assert next(r for r in detail["buyers"] if r["code"] == "S12")["amount"] == 25785.6
    assert detail["final"]["Total"]["出口"] == 102192.9
    assert detail["import_share"] is None
    assert table["checks"]["max_absolute_difference"] == pytest.approx(0.2)


def test_different_wrappers_and_failed_revision_preserve_verified_table(tmp_path):
    store = Store(tmp_path)

    def repack(damage):
        out = BytesIO()
        with ZipFile(BytesIO(sample())) as z, ZipFile(out, "w", ZIP_DEFLATED) as w:
            for n in reversed(z.namelist()):
                w.writestr(n, z.read(n) + (b"changed" if damage else b""))
        return out.getvalue()

    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda b: store.install("nbs-2023", b, "test.zip"),
                [sample(), repack(False)],
            )
        )
    assert sorted(r["added"] for r in results) == [False, True]
    with pytest.raises(ValueError, match="修订"):
        store.install("nbs-2023", repack(True), "updated.zip")
    assert len(store.catalog()["versions"]) == 1
    assert len(store.annual(results[0]["revision"], 2023)["codes"]) == 20


def test_import_detail_and_trend_use_signed_amounts():
    t = {"matrix": {"Imports": [[8.0, 4], [-2.0, None]]}, "ii": [20, 10]}
    assert import_share(t, 0) == 0.3
    assert import_share(t, 1) is None
    t["ii"][0] = 0
    assert import_share(t, 0) is None


def test_upload_revisions_wrong_region_and_read_original(tmp_path):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.job_manager = SimpleNamespace(list_jobs=lambda **kw: [])
    client = TestClient(app)
    api = "/api/v1/input-output"

    def workbook(total):
        w = Workbook()
        s = w.active
        for r in [
            ["2023年北京地区投入产出表"],
            ["按当年生产者价格计算"],
            ["单位：万元"],
            [None, None, None, "农业", "制造业", "总产出"],
            [None, "部门名称", "代码", "01", "02", "GO"],
            [None, "农业", "01", 2, 3, 10],
            [None, "制造业", "02", 4, total, 12],
            [None, "中间", "TII", 6, 3 + total],
            [None, "增加值", "TVA", 4, 9 - total],
        ]:
            s.append(r)
        b = BytesIO()
        w.save(b)
        return b.getvalue()

    data = workbook(5)
    for key in ("nbs-workbook-2023", "beijing-2023", "beijing-2023"):
        r = client.post(
            api + "/sources/" + key + "/import",
            content=data,
            headers={"X-Filename": "source.xlsx"},
        )
        assert r.status_code == (422 if key.startswith("nbs") else 200)
    new = client.post(api + "/sources/beijing-2023/import", content=workbook(7)).json()
    catalogue = client.get(api).json()
    assert [v["id"] for v in catalogue["versions"]] == [new["revision"], 1]
    assert len(catalogue["imports"]) == 4
    assert client.get(api + "/versions/1/original").content == data
    assert client.get(api + "/versions/1/2023").json()["matrix"][1][1] == 5
    assert (
        client.get(api + f"/versions/{new['revision']}/2023").json()["matrix"][1][1]
        == 7
    )
    assert client.get(api + "/versions/1/2000").status_code == 404


def test_wiod_separates_domestic_imports_and_gross_output_from_final_use(tmp_path):
    book = Workbook()
    notes = book.active
    notes.title = "Notes"
    notes.append(["Country", "China"])
    sheet = book.create_sheet("National IO-tables")
    sheet.append(
        ["Year", "Code", "Description", "Origin", "A", "B", "CONS_h", "EXP", "GO"]
    )
    sheet.append([None, None, None, None, "Primary", "Manufacture", None, None, None])
    for year in (2000, 2001):
        for code, origin, values in [
            ("A", "Domestic", [5, 10, 12, 3, 30]),
            ("B", "Domestic", [9, 6, 7, 8, 30]),
            ("A", "Imports", [8, 4, 1, 0, 0]),
            ("B", "Imports", [-2, 2, 0, 0, 0]),
            ("II_fob", "TOT", [20, 22, None, None, None]),
            ("GO", "TOT", [30, 30, None, None, None]),
            ("VA", "TOT", [10, 8, None, None, None]),
        ]:
            sheet.append([year, code, code, origin, *values])
    archive = BytesIO()
    book.save(archive)
    store = Store(tmp_path)
    rev = store.install("wiod-china", archive.getvalue(), "CHN.xlsx")["revision"]
    t = store.annual(rev, 2000)
    industry = sector(t, "A")
    assert industry["import_share"] == import_share(store.annual(rev, 2001), 0) == 0.3
    assert "GO" not in industry["final"]["Domestic"]
    assert industry["final"]["Domestic"]["EXP"] == 3
    assert industry["suppliers"][0]["cell"] == "National IO-tables · E3 + E5"
