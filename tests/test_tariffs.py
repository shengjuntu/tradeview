"""Tariff series, source boundaries, versioned imports, browser entry points."""

import hashlib
import json
import zipfile
from datetime import date
from io import BytesIO
from urllib.parse import quote

import pytest
from openpyxl import Workbook
from test_trade_research import client as trade_client  # noqa: F401

from trade_view.tariffs import store, wits, wto

API = "/api/v1/tariffs"
DIMS = ("156", "000", "120190", "reported")
ARGS = {"reporter": "156", "partner": "000", "hs_code": "120190"}
HEAD = {"X-API-Key": "admin-only"}
XML = b"""<m:StructureSpecificData xmlns:m="urn:sdmx" xmlns="urn:trn">
<m:DataSet DATASOURCE="TRN"><Series FREQ="A" REPORTER="156" PARTNER="000" PRODUCTCODE="120190" DATATYPE="Reported">
<Obs TIME_PERIOD="2020" OBS_VALUE="3" TARIFFTYPE="MFN" OBS_VALUE_MEASURE="SimpleAverage" NOMENCODE="H5" TOTALNOOFLINES="4" NBR_NA_LINES="0" MIN_RATE="3" MAX_RATE="3"/>
<Obs TIME_PERIOD="2022" OBS_VALUE="0" TARIFFTYPE="MFN" OBS_VALUE_MEASURE="SimpleAverage" NOMENCODE="H6"/>
</Series></m:DataSet></m:StructureSpecificData>"""
CSV = b"""Reporter,Partner,HS6,Implementation Date,Old Rate,New Rate,Change PP,Measure
CHN,USA,10121,2024-01-20,2,0,-2,Example
156,840,010121,20250121,,3,,Another
"""


def options(raw, *, release="2025-02-01", unit="percent"):
    return {
        "sha": hashlib.sha256(raw).hexdigest(),
        "release": release,
        "unit": unit,
        "mapping": wto.mapping_for(CSV.decode().splitlines()[0].split(",")),
    }


def submit(
    client,
    raw=CSV,
    *,
    step="commit",
    file="rates.csv",
    options_=None,
    member="rates.csv",
    headers=None,
):
    h = {
        **HEAD,
        "Content-Type": "application/octet-stream",
        "X-Filename": quote(file),
        "X-Import-Options": json.dumps(options_ or options(raw)),
        **(headers or {}),
    }
    return client.post(
        API + "/wto/" + step, content=raw, params={"member": member}, headers=h
    )


def test_series_values_and_scope():
    rows = wits.parse(XML, *DIMS)
    assert [(r["year"], r["edition"], r["rate"]) for r in rows] == [
        (2020, "H5", 3.0),
        (2022, "H6", 0),
    ]
    assert rows[1]["lines"] is None
    assert "product/010121/year/all" in wits.series_url(
        "156", "000", "010121", "reported"
    )
    assert (
        wits.area("CHN") == "156"
        and wits.area("USA") == "840"
        and wits.area("EUU") == "918"
    )
    assert wits.area("76") == "076"
    for raw in [
        b"<html>blocked</html>",
        b"<!DOCTYPE x><x/>",
        XML.replace(b"2022", b"2020"),
        XML.replace(b"120190", b"999999"),
        XML.replace(b"SimpleAverage", b"Other"),
        XML.replace(b'"3"', b'"Infinity"'),
    ]:
        with pytest.raises(wits.UpstreamError):
            wits.parse(raw, *DIMS)
    with pytest.raises(ValueError):
        wits.series_url("156", "all", "120190", "reported")


def test_cache_idempotence_and_recovery(tmp_path, monkeypatch):
    calls = []
    raw = XML

    def get(*dims):
        calls.append(dims)
        return wits.series_url(*dims), raw, wits.parse(raw, *dims) if raw else []

    monkeypatch.setattr(wits, "retrieve", get)

    def query():
        return store.history(tmp_path, *DIMS, 2019, 2024)

    assert not store.sync(tmp_path, *DIMS)["cached"]
    assert store.sync(tmp_path, *DIMS)["cached"] and len(calls) == 1
    first = query()
    assert len(first["annual"]) == 2
    raw = XML.replace(b"urn:sdmx", b"urn:sdmx2")
    store.sync(tmp_path, *DIMS, force=True)
    assert query()["series"]["batch"] == first["series"]["batch"]
    raw = XML.replace(b'OBS_VALUE="3"', b'OBS_VALUE="4"')
    store.sync(tmp_path, *DIMS, force=True)
    assert (
        query()["annual"][0]["rate"] == 4
        and query()["series"]["batch"] != first["series"]["batch"]
    )
    raw = b"<html/>"
    with pytest.raises(wits.UpstreamError):
        store.sync(tmp_path, *DIMS, force=True)
    assert query()["annual"][0]["rate"] == 4
    raw = b""
    store.sync(tmp_path, *DIMS, force=True)
    assert query()["series"]["empty"] == 1 and query()["annual"][0]["rate"] == 4
    assert not store.history(tmp_path, "156", "840", "120190", "reported", 2019, 2024)[
        "annual"
    ]


def test_explicit_empty_and_http_errors(monkeypatch):
    class Response:
        status_code = 404
        data = b"Not Found - NoRecordsFound"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, *args):
            yield self.data

    r = Response()

    def fake(url, **kw):
        assert (
            url.startswith("https://wits.worldbank.org/")
            and kw["allow_redirects"] is False
        )
        return r

    monkeypatch.setattr(wits.requests, "get", fake)
    assert wits.retrieve(*DIMS)[-1] == []
    r.data = b"not found"
    with pytest.raises(wits.UpstreamError):
        wits.retrieve(*DIMS)
    r.status_code = 429
    with pytest.raises(wits.UpstreamError):
        wits.retrieve(*DIMS)


def test_annual_route_and_permission(trade_client, monkeypatch):  # noqa: F811
    c, _tmp = trade_client
    assert c.get("/tariffs/").status_code == 200
    assert "/tariffs/" in c.get("/console").text and "/tariffs/" in c.get("/gta/").text
    assert c.post(API + "/wits", json=ARGS).status_code == 401
    assert (
        c.post(
            API + "/wits",
            json=ARGS,
            headers={**HEAD, "Origin": "https://foreign.invalid"},
        ).status_code
        == 403
    )
    assert (
        c.post(API + "/wits", json=dict(ARGS, hs_code="1234"), headers=HEAD).status_code
        == 422
    )
    monkeypatch.setattr(
        wits, "retrieve", lambda *a: (wits.series_url(*a), XML, wits.parse(XML, *a))
    )
    assert c.post(API + "/wits", json=ARGS, headers=HEAD).status_code == 200
    j = c.get(API + "/history", headers=HEAD, params=dict(ARGS, start=2021)).json()[
        "data"
    ]
    assert j["annual"][0]["year"] == 2022
    assert (
        c.get(
            API + "/history", headers=HEAD, params=dict(ARGS, start=2022, end=2021)
        ).status_code
        == 422
    )
    assert (
        c.get(API + "/catalogue", headers={"X-API-Key": "research-reader"}).status_code
        == 401
    )


def test_previews_reimport_and_batch_dates(trade_client):  # noqa: F811
    c, _ = trade_client
    assert (
        submit(
            c, step="preview", headers={"Origin": "http://third-party.org"}
        ).status_code
        == 403
    )
    data = submit(c, step="preview").json()["data"]
    assert (
        data["mapping"] == options(CSV)["mapping"] and data["sample"][0][2] == "10121"
    )
    assert not c.get(API + "/catalogue", headers=HEAD).json()["data"]["imports"]
    assert submit(c, raw=CSV + b"\n", options_=options(CSV)).status_code == 422
    f = submit(c).json()["data"]
    assert f["count"] == 2 and not f["duplicate"]
    assert submit(c).json()["data"]["duplicate"]
    params = {"hs_code": "010121", "reporter": "CHN", "partner": "USA"}

    def history(**kw):
        return c.get(API + "/history", headers=HEAD, params=dict(params, **kw)).json()[
            "data"
        ]

    hist = history()
    assert (
        hist["actions"][1]["after"] == 0
        and hist["actions"][1]["delta"] == -2
        and hist["actions"][0]["before"] is None
    )
    assert (
        hist["actions"][0]["effective"] == "2025-01-21"
        and hist["actions"][0]["line"] == 3
    )
    earlier = submit(
        c, options_=options(CSV, release="2024-03-01", unit="fraction")
    ).json()["data"]
    assert history()["batch"] == f["batch"]
    assert history(batch=earlier["batch"])["actions"][0]["after"] == 300
    assert history(end=2024)["total"] == 1
    assert history(partner="000")["total"] == 0
    assert (
        c.get(
            API + "/history", headers=HEAD, params=dict(params, batch=400)
        ).status_code
        == 422
    )


def test_file_errors_leave_no_partial_data(trade_client):  # noqa: F811
    c, _ = trade_client
    for raw in (
        CSV + b"CHN,USA,010121,2025-02-30,0,3,3,Text\n",
        CSV + b"wrong,row",
        CSV.replace(b"20250121,,3", b"20250121,,NAN"),
        CSV.replace(b",10121,", b",000000,"),
        CSV.replace(b",3,,Another", b",bad,,Another"),
    ):
        assert submit(c, raw=raw).status_code == 422
    cfg = options(CSV)
    cfg["mapping"]["before"] = cfg["mapping"]["after"]
    assert submit(c, options_=cfg).status_code == 422
    assert not c.get(API + "/catalogue", headers=HEAD).json()["data"]["imports"]


def test_archive_selection_and_xlsx(tmp_path):
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("old.csv", CSV)
        z.writestr("dir/new.tsv", CSV.replace(b",", b"\t"))
    assert wto.preview(buf, "data.zip", "", 1, "sha")["choose"]
    got = wto.preview(buf, "data.zip", "dir/new.tsv", 1, "sha")
    assert len(got["members"]) == 2 and got["sample"][1][2] == "010121"
    with pytest.raises(ValueError):
        wto.preview(buf, "data.zip", "missing.csv", 1, "sha")
    dst = BytesIO()
    book = Workbook()
    sheet = book.active
    sheet.append(["note"])
    sheet.append(CSV.decode().splitlines()[0].split(","))
    sheet.append(["CHN", "USA", 10121, date(2020, 2, 29), 0, 0.03, 0.03, "test"])
    book.save(dst)
    opt = options(dst.getvalue(), unit="fraction")
    got = wto.preview(dst, "rates.xlsx", "", 2, opt["sha"])
    assert got["sample"][0][3] == "2020-02-29"
    wto.commit(tmp_path, dst, "rates.xlsx", got["member"], 2, opt["sha"], opt)
    result = store.history(tmp_path, "156", "840", "010121", "reported", 2010, 2020)
    assert result["actions"][0]["after"] == 3


def test_units_and_leading_zero():
    assert wto._number("0", "fraction") == 0
    assert wto._number("3.5%", "percent") == 3.5
    assert wto._number("-0.02", "fraction", True) == -2
    with pytest.raises(ValueError):
        wto._number("3.5%", "fraction")
    with pytest.raises(ValueError):
        wto._number("3%", "fraction", True)


def test_monitor_preserves_wto_when_wits_unavailable(trade_client, monkeypatch):  # noqa: F811
    http, _ = trade_client
    args = {"reporter": "CHN", "partner": "USA", "hs_code": "010121"}

    def offline(*a):
        raise wits.UpstreamError("upstream unavailable")

    monkeypatch.setattr(wits, "retrieve", offline)
    assert http.post(API + "/monitor", json=args).status_code == 401
    assert (
        http.post(
            API + "/monitor",
            json=args,
            headers={**HEAD, "Origin": "https://unrelated.invalid"},
        ).status_code
        == 403
    )
    assert submit(http).status_code == 200
    snap = http.post(API + "/monitor", json=args, headers=HEAD).json()["data"]
    assert snap["wits_error"] and not snap["annual"]
    assert snap["wto"]["sha"] == options(CSV)["sha"]
    assert [x["after"] for x in snap["actions"]] == [0, 3]
    assert snap["reporter"] == "156" and snap["partner"] == "840"
    offline_snap = http.post(
        API + "/monitor", json={**args, "mode": "local"}, headers=HEAD
    ).json()["data"]
    assert (
        offline_snap["wits_error"] == "" and offline_snap["actions"] == snap["actions"]
    )
    assert (
        http.post(
            API + "/monitor", json={**args, "partner": "156"}, headers=HEAD
        ).status_code
        == 422
    )


def test_monitor_false_zero_and_cache(trade_client, monkeypatch):  # noqa: F811
    http, _ = trade_client

    def supply(*args):
        return wits.series_url(*args), XML, wits.parse(XML, *args)

    monkeypatch.setattr(wits, "retrieve", supply)
    data = http.post(API + "/monitor", json=ARGS, headers=HEAD).json()["data"]
    assert [a["rate"] for a in data["annual"]] == [3, 0] and data["wits"]["sha"]
    monkeypatch.setattr(wits, "retrieve", lambda *args: ("", b"", []))
    assert http.post(API + "/monitor", json=ARGS, headers=HEAD).json()["data"] == data
    empty = http.post(
        API + "/monitor", json={**ARGS, "mode": "force"}, headers=HEAD
    ).json()["data"]
    assert not empty["annual"] and empty["wits"]["empty"]


def test_monitor_context_uses_exact_hs_iso_and_world_separately(trade_client):  # noqa: F811
    from test_trade_analysis_facts import release, row, task, write

    from trade_view.comtrade.db.database import SessionLocal

    http, root = trade_client
    with SessionLocal() as db:
        dataset = release(db, total=3)
        dataset.reporter_iso = "USA"
        leaf = task(db, dataset, "context", count=3)
        write((db, root), leaf, [row(0, 110), row(156, 60), row(392, 50)])
        db.commit()
    repo = http.app.state.company_graph_engine.repo
    repo.conn.execute("INSERT INTO company_node(symbol,name) VALUES('XYZ','测试公司')")
    repo.conn.execute(
        "INSERT INTO company_product_edge(edge_id,symbol,product_name) VALUES('01','XYZ','测试商品')"
    )
    params = {
        "reporter": "840",
        "hs_code": "010121",
        "product": "测试商品",
        "edition": "H6",
        "day": "2025-06-01",
    }
    assert http.get(API + "/context", params=params).status_code == 401
    data = http.get(API + "/context", params=params, headers=HEAD).json()["data"]
    assert data["companies"][0]["symbol"] == "XYZ"
    t = data["trade"]
    assert t["usd"] == 110 and t["reporter_code"] == 842 and t["months"] == 1
    assert [x["usd"] for x in t["suppliers"]] == [60, 50] and len(t["evidence"]) == 1
    for change in [
        {"edition": "H5"},
        {"reporter": "156"},
        {"day": "2025-05-01"},
        {"edition": ""},
    ]:
        t = http.get(API + "/context", params=params | change, headers=HEAD).json()[
            "data"
        ]["trade"]
        assert "reason" in t and not t.get("usd")
