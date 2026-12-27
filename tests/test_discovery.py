"""Offline bulk schedule, durable jobs, aggregation and endpoint authorization."""

import hashlib
from datetime import date
from io import BytesIO

import pytest
from test_tariffs import HEAD
from test_trade_research import client as trade_client  # noqa: F401

from trade_view.tariffs import discovery as di
from trade_view.tariffs import discovery_runtime as dr
from trade_view.tariffs import schedules as sc
from trade_view.tariffs import wits, wto

NAMES = b'<w:datasource xmlns:w="test" datasourcecode="TRN"><w:product productcode="120190"><w:productdescription>120190 -- Soy</w:productdescription></w:product></w:datasource>'


def xml(y, codes=None, r="156", ed="H6"):
    rates = codes or {
        "120190": 0 if y == 2023 else 5,
        "120110": 2 if y == 2023 else 3,
        "010121": 1,
    }
    body = "".join(
        f'<Series REPORTER="{r}" FREQ="A" PARTNER="000" DATATYPE="Reported" PRODUCTCODE="{k}"><Obs OBS_VALUE="{v}" TIME_PERIOD="{y}" TARIFFTYPE="MFN" OBS_VALUE_MEASURE="SimpleAverage" NOMENCODE="{ed}" TOTALNOOFLINES="2" /></Series>'
        for k, v in rates.items()
    )
    return f'<m:StructureSpecificData xmlns:m="urn:test"><DataSet DATASOURCE="TRN">{body}</DataSet></m:StructureSpecificData>'.encode()


def run(w):
    for _ in range(20):
        with di.connect(w.root) as db:
            p = di.plan(db)
            if p["status"] != "running":
                return
            p["wait"] = 0
            for v in p["jobs"].values():
                v["retry"] = 0
            di.save(db, p)
        w.step()
    pytest.fail("worker did not finish")


def fetch(url):
    return NAMES if url == sc.PRODUCTS else xml(int(url.split("/year/")[1][:4]))


def test_compare_never_interpolates():
    a = xml(2022, {"120190": 3, "120110": 2, "110111": 4, "120120": "NA"})
    b = xml(2023, {"120190": 0, "120110": 2.0000009, "110112": 4, "120120": 0})
    rows, meta = sc.compare("156", 2023, a, b)
    assert [r["delta"] for r in rows] == [-3]
    assert meta["rounding"] == 1 and meta["unmatched"] == 2 and meta["missing"] == 1
    assert sc.compare("156", 2023, a, xml(2023, ed="H5"))[0] == []
    for bad in [
        b"<html/>",
        b"",
        xml(2024),
        xml(2023, r="392"),
        xml(2023).replace(b"120110", b"120190"),
    ]:
        with pytest.raises(wits.UpstreamError):
            sc.parse(bad, "156", 2023)


def test_queue_idempotent_replay_and_scope(tmp_path):
    w = dr.DiscoveryWorker(tmp_path, fetch)
    dr.control(tmp_path, "start", "custom", ["CHN", "156"], year=2023, period=7)
    with pytest.raises(ValueError):
        dr.control(tmp_path, "start", "all")
    run(w)
    feed = di.report(tmp_path)
    assert feed["plan"]["status"] == "scheduled" and feed["total"] == 1
    x = feed["items"][0]
    assert x["size"] == 2 and x["sample"]["name"] == "Soy" and x["peak"] == 5
    assert di.report(tmp_path, hs="120110")["items"][0]["sample"]["hs"] == "120110"
    assert di.report(tmp_path, direction=1)["total"] == 0
    assert di.report(tmp_path, minimum=5.1)["total"] == 0
    assert di.detail(tmp_path, x["id"])["total"] == 2
    w.fetch = lambda _: pytest.fail("cache miss")
    dr.control(tmp_path, "start", "custom", ["156"], year=2023)
    run(w)
    y = di.report(tmp_path)["items"][0]
    assert x["id"] == y["id"] and x["first"] == y["first"]
    dr.control(tmp_path, "start", "local")
    run(w)
    assert not di.report(tmp_path)["items"]


def test_pause_late_reply_and_global_plan(tmp_path):
    w = dr.DiscoveryWorker(tmp_path, fetch)
    dr.control(tmp_path, "start", "all")
    token, code, _, job = w._claim()
    assert w._claim() is None
    dr.control(tmp_path, "pause")
    w._finish(token, code, job, ([], {}))
    d = di.report(tmp_path)
    assert d["plan"]["status"] == "paused" and not d["coverage"]
    assert len(d["plan"]["codes"]) == len(dr.CODES)
    dr.control(tmp_path, "resume")
    assert w._claim() is not None


def test_outage_keeps_previous_index_and_recovers(tmp_path):
    w = dr.DiscoveryWorker(tmp_path, fetch)
    dr.control(tmp_path, "start", "custom", ["156"], year=2023)
    run(w)

    def bad(_):
        raise sc.SlowDown("限流")

    w.fetch = bad
    dr.control(tmp_path, "start", "custom", ["156"], year=2024)
    run(w)
    d = di.report(tmp_path)
    assert d["plan"]["failed"] == {"156": "限流"} and d["items"][0]["previous_run"]
    dr.control(tmp_path, "retry")
    w.fetch = lambda _: None
    run(w)
    assert di.report(tmp_path)["plan"]["missing"] == ["156"]


def test_auto_fallback_to_pair(tmp_path):
    y = date.today().year - 1

    def auto(url):
        if url == sc.PRODUCTS:
            return NAMES
        t = int(url.split("/year/")[1][:4])
        return None if t in [y, y - 2] else xml(t)

    w = dr.DiscoveryWorker(tmp_path, auto)
    dr.control(tmp_path, "start", "custom", ["156"])
    run(w)
    assert di.report(tmp_path)["coverage"]["156"]["year"] == y - 3


def batch(root, release, lines):
    raw = (
        "reporter,partner,hs6,date,old,new,delta,measure,reference\n"
        + "\n".join(lines)
        + "\n"
    ).encode()
    opts = {
        "sha": hashlib.sha256(raw).hexdigest(),
        "unit": "percent",
        "release": release,
        "mapping": {
            k: i
            for i, k in enumerate(
                [
                    "reporter",
                    "partner",
                    "hs",
                    "effective",
                    "before",
                    "after",
                    "delta",
                    "measure",
                    "reference",
                ]
            )
        },
    }
    return wto.commit(root, BytesIO(raw), "x.csv", "x.csv", 1, opts["sha"], opts)


def test_wto_multiple_releases_and_conflicts(tmp_path):
    lines = [f"USA,CHN,{120100 + n},2025-02-01,2,5,3,QA,Ref" for n in range(180)]
    batch(
        tmp_path,
        "2025-01-01",
        lines + lines[:1] + ["USA,CHN,110111,2025-01-02,3,9,9,Conflict,Ref"],
    )
    batch(tmp_path, "2025-01-02", ["USA,CHN,120101,2025-02-01,2,0,-2,QA,Ref"])
    dr.control(tmp_path, "start")
    run(dr.DiscoveryWorker(tmp_path))
    d = di.report(tmp_path, china=True, order="size")
    assert (
        d["total"] == 2 and d["items"][0]["size"] == 179 and d["items"][1]["size"] == 1
    )
    assert (
        d["coverage"]["wto"]["skipped"] == 1 and d["coverage"]["wto"]["duplicates"] == 1
    )
    detail = di.detail(tmp_path, d["items"][0]["id"], 4)
    assert len(detail["items"]) == 29 and detail["items"][0]["sha"]
    assert di.report(tmp_path, source="WITS")["total"] == 0


def test_discovery_control_is_protected(trade_client):  # noqa: F811
    http, _ = trade_client
    url = "/api/v1/tariffs/discovery"
    assert http.get(url).status_code == 401
    assert (
        http.post(
            url,
            headers=HEAD | {"Origin": "https://bad.invalid"},
            json={"action": "start"},
        ).status_code
        == 403
    )
    assert http.get(url, headers=HEAD).json()["data"]["plan"]["status"] == "idle"
    assert (
        http.post(
            url,
            headers=HEAD,
            json={"action": "start", "mode": "custom", "codes": ["XYZ"]},
        ).status_code
        == 422
    )
    assert (
        http.post(
            url, headers=HEAD, json={"action": "start", "mode": "local"}
        ).status_code
        == 200
    )


def test_soon_filter_returns_future_wto_only(tmp_path):
    batch(
        tmp_path,
        "2025-01-01",
        [
            "USA,CHN,120101,2098-02-01,2,0,-2,QA,Ref",
            "USA,CHN,120101,2097-01-01,2,7,5,QA,Ref",
            "USA,CHN,120102,2020-01-01,2,0,-2,QA,Ref",
        ],
    )
    dr.control(tmp_path, "start")
    run(dr.DiscoveryWorker(tmp_path))
    d = di.report(tmp_path, order="soon")
    assert d["total"] == 2 and d["items"][0]["day"] == "2097-01-01"
