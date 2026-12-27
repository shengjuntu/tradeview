from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from trade_view.input_output import dosm
from trade_view.input_output.linkages import analyse
from trade_view.server.routes.input_output import API, router


@pytest.fixture
def grids(monkeypatch):
    # Independent industries: output 100, local 25, imports 10, value added 65.
    sheets = {k: [[0.0] * 137 for _ in range(140)] for k in dosm.SHEETS}
    d, m, c, inv = sheets.values()
    for g in sheets.values():
        for i, (name, _) in enumerate(dosm.LABELS, 2):
            g[0][i] = name
            g[1][i] = g[i][0] = i - 1
            g[i][126 if g is inv else 135] = name
    for g, local, export in ((d, 25, 75), (m, 10, 5)):
        g[1][126:135] = range(125, 134)
        g[0][127:131] = [
            "Private Consumption",
            "Government Consumption",
            "Gross Fixed Capital Formation",
            "Changes in Inventories",
        ]
        g[0][132] = "Exports"
        for i in range(2, 126):
            g[i][i] = g[i][126] = g[126][i] = local
            g[i][132:135] = [export, export, local + export]
    for i, name in zip(
        (130, 131, 132, 133, 139),
        (
            "Imported Commodities",
            "Taxes on Products",
            "Subsidies on Products",
            "Gross Value Added",
            "TOTAL OUTPUT",
        ),
    ):
        d[i][135] = name
    for i in range(2, 126):
        d[130][i], d[133][i], d[139][i] = 10, 65, 100
        c[i][i] = 0.25
        inv[i][i] = inv[126][i] = 4 / 3

    def rows(book, name):
        if name.startswith("List Table"):
            year = book.active["A1"].value
            menu = [[None] * 3 for _ in range(23)]
            menu[1][year - 2021] = f"List of Input-Output Tables {year}:"
            for i, origin in ((19, "Domestic Production"), (22, "Imports")):
                menu[i][2] = (
                    f"{origin} at Basic Prices, Commodity by Commodity (RM’000), {year}"
                )
            return menu
        return sheets[name]

    monkeypatch.setattr(dosm, "rows", rows)
    return list(sheets.values())


def workbook(year):
    book = Workbook()
    book.active["A1"] = year
    return book


def test_import_matrix_is_not_domestic_or_reexported(grids):
    result = analyse(dosm.malaysia(workbook(2022), 2022)[2022], "74", 1)
    assert result["multiplier"] == pytest.approx(4 / 3)
    assert result["benchmark"]["difference"] == pytest.approx(0)
    assert result["benchmark"]["cells_per_matrix"] == 15376
    assert result["exports"]["base"] == 75
    assert result["exports"]["direct"] == pytest.approx(7.5)
    assert result["exports"]["indirect"] == pytest.approx(2.5)


@pytest.mark.parametrize(
    "sheet,row,col,value,reason",
    [
        (3, 2, 2, 1.3, "T9"),
        (2, 2, 2, 0.3, "T8"),
        (1, 2, 2, 12, "列合计"),
        (3, 126, 2, 0, "T9 列合计"),
        (0, 130, 2, 11, "T7"),
        (0, 2, 132, None, "空值"),
        (1, 1, 2, 3, "顺序"),
        (0, 0, 132, "wrong", "最终用途"),
        (1, 0, 127, "Government Consumption", "最终用途"),
        (0, 133, 2, 80, "总产出"),
    ],
)
def test_bad_accounts_are_rejected(grids, sheet, row, col, value, reason):
    grids[sheet][row][col] = value
    with pytest.raises(ValueError, match=reason):
        dosm.malaysia(workbook(2022), 2022)


def test_dosm_annual_api(tmp_path, grids):
    app = FastAPI()
    app.include_router(router)
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    endpoint = f"{API}/sources/dosm-malaysia/import"
    with TestClient(app) as c:
        for i, year in enumerate((2022, 2021), 1):
            b = BytesIO()
            workbook(year).save(b)
            r = c.post(endpoint, params={"year": year}, content=b.getvalue())
            assert r.status_code == 200, r.text
            assert r.json()["revision"] == i
        for year in (2022, 2023):
            assert (
                c.post(
                    endpoint, params={"year": year}, content=b.getvalue()
                ).status_code
                == 422
            )
        r = c.get(f"{API}/versions/1/trend/74?reference_year=2022")
        assert [(d["year"], d["revision"]) for d in r.json()] == [(2021, 2), (2022, 1)]
        assert all(d["export_share"] == pytest.approx(10 / 75) for d in r.json())
        r = c.get(f"{API}/versions/1/2022/industry/74/linkages?demand=1000")
        assert r.json()["benchmark"]["published_multiplier"] == pytest.approx(4 / 3)


def test_selected_year_download_uses_single_official_file(monkeypatch):
    import httpx

    from trade_view.input_output import store

    urls = []

    def respond(request):
        urls.append(str(request.url))
        return httpx.Response(200, content=b"test-book")

    client = httpx.Client
    monkeypatch.setattr(
        store.httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    source = store.SOURCES["dosm-malaysia"]
    for year, ident in [(2021, 7705), (2022, 21662)]:
        data, name = store.download(source, lambda *_: None, year)
        assert data == b"test-book"
        assert name == f"DOSM-Malaysia-{year}.xlsx"
        assert (
            urls[-1]
            == f"https://www.dosm.gov.my/portal-main/release-document-log?release_document_id={ident}"
        )
    assert len(urls) == 2
