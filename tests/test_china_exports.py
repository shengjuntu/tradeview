"""China trade uses reported totals and preserves the original evidence and gaps."""

import asyncio
import os
import re
import socket
import struct
from pathlib import Path

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from test_trade_analysis_facts import ledger, task, write
from trade_view.comtrade.db.database import SessionLocal
from trade_view.comtrade.db.models import Availability
from trade_view.comtrade.services.export_profile import china_export_mix, china_export_trend
from trade_view.comtrade.services.partner_detail import china_trade_partner
from trade_view.comtrade.services.period_charts import china_trade_concentration, china_trade_seasonality
from trade_view.comtrade.services.regional_trade import regional_trade
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS
from trade_view.comtrade.services.trade_balance import china_trade_balance
from trade_view.comtrade.services.trade_matrix import china_trade_matrix
from trade_view.comtrade.services.structure_trend import china_trade_structure
from trade_view.server.app import create_app


API = "/api/v1/comtrade/china-exports"
LONG_PRODUCT_NAME = (
    "Electrical machinery and equipment and parts thereof; sound recorders and reproducers, "
    "television image and sound recorders and reproducers, and parts and accessories of such articles"
)
NAMES = {"TOTAL": "所有商品", "01": "活动物", "85": "电气设备", "8501": "电动机", "850152": "交流电动机", "850153": "其他电动机", "90": "光学仪器"}
PARTNERS = {0: "World", 842: "美国", 276: "德国", 97: "地区组", 392: "日本",
            251: "法国", 826: "英国", 702: "新加坡", 704: "越南", 626: "东帝汶",
            250: "法国本土", 630: "波多黎各", 840: "美国本土", 841: "美国和波多黎各", 850: "美属维尔京群岛"}


def row(code, partner, value, **extra):
    return {"cmdCode": code, "cmdDesc": NAMES[code], "flowCode": "X", "partnerCode": partner,
            "partnerDesc": PARTNERS.get(partner, str(partner)), "primaryValue": value, "aggrLevel": 0 if code == "TOTAL" else len(code),
            "partner2Code": 0, "customsCode": "C00", "motCode": 0, **extra}


def release(db, period, count, suffix="", edition="H6", reporter=156, last=None):
    item = Availability(dataset_code=f"{reporter}-{edition}-{period}{suffix}", reporter_code=reporter,
                        reporter_desc="China", period=period, classification_code=edition,
                        total_records=count, last_released=last)
    db.add(item)
    db.flush()
    return item


def complete(ledger, period, rows, edition="H6", reporter=156, suffix=""):
    db, _ = ledger
    dataset = release(db, period, len(rows), edition=edition, reporter=reporter, suffix=suffix)
    root = task(db, dataset, dataset.dataset_code, count=len(rows), breakdown_mode="plus")
    return write(ledger, root, rows)


def fixture_rows():
    return [
        row("TOTAL", 0, 1000), row("TOTAL", 842, 300), row("TOTAL", 276, 250),
        row("TOTAL", 97, 900), row("TOTAL", 392, 0), row("01", 0, 100), row("85", 0, 500),
        row("8501", 0, 400), row("850152", 0, 300), row("850153", 0, 60),
        row("850152", 842, 120), row("850152", 276, 100),
        row("850152", 842, 850, motCode=2), row("850152", 392, 0),
        row("TOTAL", 0, 6000, flowCode="M"), row("85", 0, 9000, flowCode="RX"),
    ]


def populate(ledger):
    db, _ = ledger
    file = complete(ledger, "202512", fixture_rows())
    complete(ledger, "202510", [row("TOTAL", 0, 500), row("85", 0, 200), row("850152", 0, 200), row("850152", 842, 0)])
    complete(ledger, "202512", [row("TOTAL", 0, 20000), row("85", 0, 20000)], edition="H5")
    complete(ledger, "202512", [row("TOTAL", 0, 980000), row("85", 0, 980000)], reporter=392)
    dataset = release(db, "202601", 7)
    root = task(db, dataset, dataset.dataset_code, count=3, status="split", breakdown_mode="plus")
    leaf = task(db, dataset, "exports-part", count=3, parent=root, flow_code="X", breakdown_mode="plus")
    task(db, dataset, "imports-pending", count=0, status="pending", parent=root, flow_code="M", breakdown_mode="plus")
    write(ledger, leaf, [row("TOTAL", 0, 1200), row("85", 0, 800), row("TOTAL", 842, 400)])
    db.commit()
    return file


def test_product_composition_drill_and_distinct_hs_editions(ledger):
    db, _ = ledger
    file = populate(ledger)
    whole = china_export_mix(db, page_size=1)
    assert whole["period"] == "202512" and whole["classification_code"] == "H6"
    assert whole["national_value_usd"] == 1000 and whole["total"] == 2
    assert [row["key"] for row in whole["chart"]] == ["85", "01", "unallocated"]
    assert sum(row["value_usd"] for row in whole["chart"]) == 1000
    assert whole["items"][0]["share_pct"] == 50 and whole["items"][0]["file_id"] == file.id
    assert china_export_mix(db, page=2, page_size=1)["items"][0]["key"] == "01"
    narrow = china_export_mix(db, hs_level=6, parent_code="8501")
    assert narrow["scope_value_usd"] == 400
    assert [row["key"] for row in narrow["items"]] == ["850152", "850153"]
    assert narrow["items"][0]["share_pct"] == 30
    assert narrow["items"][0]["scope_share_pct"] == 75
    assert sum(row["value_usd"] for row in narrow["chart"]) == 400
    assert china_export_mix(db, classification_code="H5")["national_value_usd"] == 20000


def test_destinations_and_trends_keep_gaps_true_zero_and_total_dimensions(ledger):
    db, _ = ledger
    populate(ledger)
    all_destinations = china_export_mix(db, group_by="destination")
    assert [point["key"] for point in all_destinations["items"]] == [842, 276, 392]
    assert all_destinations["items"][2]["value_usd"] == 0
    assert all_destinations["items"][0]["share_pct"] == 30
    filtered = china_export_mix(db, group_by="destination", cmd_code="850152")
    assert [r["value_usd"] for r in filtered["items"]] == [120, 100, 0]
    assert filtered["items"][0]["scope_share_pct"] == 40
    assert filtered["items"][0]["share_pct"] == 12
    assert sum(row["value_usd"] for row in filtered["chart"]) == 300
    trend = china_export_trend(db, period_from="202510", period_to="202601",
                               classification_code="H6", cmd_code="850152", partner_code=842)
    assert [row["value_usd"] for row in trend["items"]] == [0, None, 120, None]
    assert [row["share_pct"] for row in trend["items"]] == [0, None, 40, None]
    assert trend["items"][1]["coverage"]["status"] == "no_catalog"
    assert trend["items"][3]["coverage"]["status"] == "incomplete"


def test_partial_observations_and_unreconciled_denominator_cannot_create_pie(ledger):
    db, _ = ledger
    populate(ledger)
    partial = china_export_mix(db, period="202601")
    assert partial["coverage"]["ledger_rows"] == 3 and partial["coverage"]["catalog_rows"] == 7
    assert partial["items"][0]["observed_value_usd"] == 800
    assert partial["items"][0]["value_usd"] is partial["items"][0]["share_pct"] is partial["chart"] is None
    complete(ledger, "202602", [row("TOTAL", 0, 90), row("01", 0, 95)])
    bad = china_export_mix(db, period="202602")
    assert bad["chart"] is None and bad["items"][0]["share_pct"] is None
    assert bad["items"][0]["value_usd"] == 95


def test_sankey_uses_all_observed_destinations_when_world_is_missing_or_partial(ledger):
    db, _ = ledger
    populate(ledger)
    partial = china_export_mix(db, group_by="destination", period="202601", classification_code="H6")
    assert partial["chart"] is partial["scope_value_usd"] is partial["items"][0]["scope_share_pct"] is None
    assert partial["flow"] == {
        "mode": "observed", "basis_value_usd": 400, "reason": "coverage_unverified",
        "bands": [{"key": 842, "name": "美国", "value_usd": 400}],
    }
    complete(ledger, "202602", [row("TOTAL", 842, 300), row("TOTAL", 276, 250), row("TOTAL", 97, 900)])
    no_world = china_export_mix(db, group_by="destination", period="202602", page=2, page_size=1)
    assert no_world["items"][0]["key"] == 276
    assert no_world["flow"]["mode"] == "observed" and no_world["flow"]["basis_value_usd"] == 550
    assert no_world["flow"]["reason"] == "world_total_missing"
    assert [band["key"] for band in no_world["flow"]["bands"]] == [842, 276]
    assert no_world["items"][0]["share_pct"] is None
    complete(ledger, "202603", [row("TOTAL", 0, 100), row("TOTAL", 842, 90), row("TOTAL", 276, 20)])
    mismatch = china_export_mix(db, group_by="destination", period="202603")
    assert mismatch["flow"]["reason"] == "world_total_mismatch"
    assert sum(part["value_usd"] for part in mismatch["flow"]["bands"]) == mismatch["flow"]["basis_value_usd"] == 110
    assert mismatch["chart"] is None
    complete(ledger, "202604", [row("TOTAL", 0, 100), row("TOTAL", 842, 0)])
    empty = china_export_mix(db, group_by="destination", period="202604")
    assert empty["flow"]["mode"] == "empty" and empty["items"][0]["value_usd"] == 0
    original = china_export_mix(db, group_by="destination", period="202512")
    assert original["flow"]["mode"] == "world"
    assert original["flow"]["bands"] == original["chart"]
    assert sum(band["value_usd"] for band in original["flow"]["bands"]) == original["scope_value_usd"] == 1000


def _regional_rows(scale=1):
    return [row("TOTAL", partner, value * scale) for partner, value in (
        (0, 1000), (842, 300), (276, 100), (251, 60), (826, 120), (702, 80),
        (704, 45), (626, 20), (97, 900),
    )]


def test_destination_groups_preserve_totals_and_use_monthly_membership(ledger):
    db, _ = ledger
    for period in ("202001", "202002", "202509", "202510"):
        complete(ledger, period, _regional_rows())

    def breakdown(period, grouping, limit=0):
        return china_export_mix(db, group_by="destination", period=period, classification_code="H6",
                                destination_grouping=grouping, flow_limit=limit)

    country = breakdown("202510", "country")
    assert len(country["items"]) == 7
    assert set(band["key"] for band in country["flow"]["bands"]) == {842, 276, 251, 826, 702, 704, 626, "unallocated"}
    assert country["members_by_group"] == {}
    bloc = breakdown("202510", "bloc")
    assert {row["key"]: row["value_usd"] for row in bloc["items"]} == {842: 300, 826: 120, "eu": 160, "asean": 145}
    assert {m["key"] for m in bloc["members_by_group"]["eu"]} == {251, 276}
    assert {m["key"] for m in bloc["members_by_group"]["asean"]} == {626, 702, 704}
    assert all(m["file_id"] and m["task_id"] for m in bloc["members_by_group"]["asean"])
    assert 626 in {item["key"] for item in breakdown("202509", "bloc")["items"]}
    assert 826 in {m["key"] for m in breakdown("202001", "bloc")["members_by_group"]["eu"]}
    assert 826 not in {m["key"] for m in breakdown("202002", "bloc")["members_by_group"]["eu"]}
    eu_only = breakdown("202510", "eu")
    asean_only = breakdown("202510", "asean")
    assert set(eu_only["members_by_group"]) == {"eu"} and 626 in {item["key"] for item in eu_only["items"]}
    assert set(asean_only["members_by_group"]) == {"asean"} and 276 in {item["key"] for item in asean_only["items"]}
    continents = breakdown("202510", "continent")
    assert {row["key"]: row["value_usd"] for row in continents["items"]} == {"americas": 300, "asia": 145, "europe": 280}
    compact = breakdown("202510", "country", limit=2)
    assert [b["key"] for b in compact["flow"]["bands"]] == [842, 826, "other", "unallocated"]
    for result in (country, bloc, eu_only, asean_only, continents, compact):
        assert result["listed_value_usd"] == 725 and result["scope_value_usd"] == 1000
        assert sum(b["value_usd"] for b in result["flow"]["bands"]) == 1000


def test_group_with_unknown_member_amount_keeps_the_observed_subtotal(ledger):
    db, _ = ledger
    complete(ledger, "202511", [row("TOTAL", 0, 100), row("TOTAL", 251, 50), row("TOTAL", 276, None)])
    result = china_export_mix(db, group_by="destination", destination_grouping="bloc", period="202511")
    group = result["items"][0]
    assert group["key"] == "eu" and group["unknown_amounts"] == 1
    assert group["observed_value_usd"] == 50 and group["value_usd"] is group["share_pct"] is None
    assert result["flow"]["bands"][0]["observed_only"] is True


def test_documented_overlapping_customs_areas_are_not_counted_twice(ledger):
    db, _ = ledger
    complete(ledger, "202511", [row("TOTAL", 0, 1000), row("TOTAL", 842, 300), row("TOTAL", 841, 265),
                               row("TOTAL", 840, 240), row("TOTAL", 630, 20), row("TOTAL", 850, 10),
                               row("TOTAL", 251, 100), row("TOTAL", 250, 80)])
    result = china_export_mix(db, group_by="destination", destination_grouping="continent", period="202511")
    assert {r["key"]: r["value_usd"] for r in result["items"]} == {"americas": 300, "europe": 100}
    assert {i["item"]["key"] for i in result["excluded_overlaps"]} == {250, 840, 841, 630, 850}
    assert result["flow"]["mode"] == "world"
    complete(ledger, "202512", [row("TOTAL", 0, 1000), row("TOTAL", 842, 200),
                               row("TOTAL", 840, 240), row("TOTAL", 630, 20)])
    conflict = china_export_mix(db, group_by="destination", destination_grouping="continent", period="202512")
    assert conflict["items"][0]["observed_value_usd"] == 260 and conflict["items"][0]["scope_share_pct"] is None
    assert conflict["flow"]["mode"] == "observed" and conflict["flow"]["reason"] == "overlap_conflict"


def test_revision_replaces_previous_amounts_and_duplicate_totals_stay_unknown(ledger):
    db, _ = ledger
    db.add(Availability(dataset_code="prior", reporter_code=156, period="202512", classification_code="H6",
                        total_records=2, last_released="2026-01-03"))
    db.flush()
    old = db.query(Availability).filter_by(dataset_code="prior").one()
    root = task(db, old, "prior-root", count=2)
    write(ledger, root, [row("TOTAL", 0, 400), row("85", 0, 390)])
    newer = release(db, "202512", 3, suffix="new", last="2026-02-01")
    latest = task(db, newer, "latest-root", count=3)
    write(ledger, latest, [row("TOTAL", 0, 900), row("85", 0, 890), row("85", 0, 890)])
    result = china_export_mix(db, period="202512")
    assert result["coverage"]["status"] == "ambiguous_rows"
    assert result["national_value_usd"] is result["chart"] is None
    assert result["items"] == []


def _import_rows(*entries, scale=1):
    return [row("TOTAL", partner, value * scale, flowCode="M") for partner, value in entries]


def test_all_country_bands_are_independent_of_table_pagination(ledger):
    db, _ = ledger
    excluded = {156, 250, 356, 438, 530, 533, 578, 630, 744, 756, 840, 841, 850}
    partners = sorted(INDIVIDUAL_PARTNERS - excluded)[:110]
    rows = [row("TOTAL", 0, 100000)] + [
        row("TOTAL", partner, 1000 if index < 98 else 50, partnerDesc=f"Partner {partner}")
        for index, partner in enumerate(partners)
    ]
    complete(ledger, "202511", rows)
    default = china_export_mix(db, group_by="destination", page=2, page_size=20)
    assert len(default["items"]) == 20 and default["total"] == 110
    assert {band["key"] for band in default["flow"]["bands"]} == set(partners) | {"unallocated"}
    compact = china_export_mix(db, group_by="destination", tail_pct=5)
    assert compact["total"] == default["total"]
    tail, residual = compact["flow"]["bands"][-2:]
    assert tail == {"key": "other", "name": "其他已列项", "member_count": 16, "value_usd": 4600}
    assert residual["key"] == "unallocated" and residual["value_usd"] == 1400


def test_imports_roll_up_same_hs_edition_and_expose_missing_months(ledger):
    db, _ = ledger
    complete(ledger, "202411", _import_rows((0, 200), (842, 100), (392, 0)))
    complete(ledger, "202412", _import_rows((0, 300), (842, 130), (392, 0)) + [row("TOTAL", 0, 8000)])
    complete(ledger, "202501", _import_rows((0, 400), (842, 140), (276, 90), (392, 0)))
    complete(ledger, "202502", [row("TOTAL", 0, 10000), row("TOTAL", 842, 9000)])
    complete(ledger, "202503", _import_rows((0, 1500), (842, 1400)), edition="H5")
    args = {"group_by":"destination", "flow_code":"M", "classification_code":"H6"}
    total = china_export_mix(db, **args, months=3)
    assert (total["period_from"], total["period_to"]) == ("202411", "202501")
    assert total["basis"] == "reporter_imports" and total["flow"]["mode"] == "world"
    assert total["scope_value_usd"] == total["national_value_usd"] == 900
    assert total["coverage"]["months_verified"] == total["coverage"]["months_world_verified"] == 3
    assert [entry["period"] for entry in total["denominator_evidence_by_month"]] == ["202411", "202412", "202501"]
    united_states, germany, japan = total["items"]
    assert united_states["value_usd"] == 370 and united_states["scope_share_pct"] == pytest.approx(100 * 370 / 900)
    assert germany["observed_value_usd"] == 90 and germany["value_usd"] is germany["share_pct"] is None
    assert japan["value_usd"] == 0 and japan["observed_months"] == 3
    assert {b["key"]:b.get("observed_only") for b in total["flow"]["bands"]}[276] is True

    missing = china_export_mix(db, **args, period="202501", months=6)
    assert (missing["period_from"], missing["period_to"]) == ("202408", "202501")
    assert missing["coverage"]["months_verified"] == missing["coverage"]["months_observed"] == 3
    assert missing["coverage"]["by_month"][0]["status"] == "no_catalog"
    assert missing["scope_value_usd"] is None and missing["flow"]["mode"] == "observed"
    assert [b["key"] for b in missing["flow"]["bands"]] == [842, 276]

    trend = china_export_trend(db, period_from="202412", period_to="202502", classification_code="H6",
                               flow_code="M", partner_code=842)
    assert [row["value_usd"] for row in trend["items"]] == [130, 140, None]


def test_multi_month_totals_check_each_month_and_regroup_before_sum(ledger):
    db, _ = ledger
    for period in ("201912", "202001", "202002"):
        complete(ledger, period, _regional_rows())
    result = china_export_mix(db, group_by="destination", period="202002", classification_code="H6",
                              months=3, destination_grouping="bloc")
    assert result["flow"]["mode"] == "world" and result["scope_value_usd"] == 3000
    by_key = {r["key"]:r for r in result["items"]}
    assert by_key["eu"]["value_usd"] == 720
    assert by_key[826]["observed_value_usd"] == 120
    assert {m["key"]:m["observed_value_usd"] for m in result["members_by_group"]["eu"]}[826] == 240
    complete(ledger, "202003", [row("TOTAL", 0, 100), row("TOTAL", 842, 150)])
    conflict = china_export_mix(db, group_by="destination", period="202003", classification_code="H6", months=3)
    assert conflict["coverage"]["by_month"][-1]["totals_consistent"] is False
    assert conflict["flow"]["reason"] == "world_total_mismatch"
    assert conflict["chart"] is None and all(item["share_pct"] is None for item in conflict["items"])


def test_catalogue_entry_without_tasks_reports_unavailable_month(ledger):
    db, _ = ledger
    release(db, "202601", 12)
    result = china_export_mix(db, group_by="destination", period="202601", classification_code="H6", flow_code="M")
    assert result["coverage"]["status"] == "not_collected"
    assert result["flow"]["mode"] == "empty"


def test_balance_pairs_same_months_and_preserves_zero_and_missing_sides(ledger):
    db, _ = ledger
    complete(ledger, "202501", _import_rows((0, 600), (842, 200), (276, 140), (392, 0)) +
             [row("TOTAL", key, value) for key, value in ((0, 1000), (842, 300), (276, 100), (392, 0), (826, 20))])
    complete(ledger, "202502", _import_rows((0, 1000), (842, 100), (276, 100), (392, 10), (826, 0)) +
             [row("TOTAL", key, value) for key, value in ((0, 800), (842, 200), (276, 40), (392, 0), (826, 10))])
    complete(ledger, "202503", _import_rows((0, 10000), (842, 9000)))
    complete(ledger, "202502", _import_rows((0, 700)), edition="H5")

    single = china_trade_balance(db, period="202501")
    assert single["world"]["balance_status"] == "surplus" and single["world"]["balance_usd"] == 400
    first = {row["key"]:row for row in single["items"]}
    assert first[392]["balance_usd"] == 0 and first[392]["balance_status"] == "balanced"
    assert first[826]["balance_usd"] is None and first[826]["imports"] is None

    result = china_trade_balance(db, months=2)
    assert (result["period_from"], result["period_to"], result["classification_code"]) == ("202501", "202502", "H6")
    assert result["world"]["exports"]["value_usd"] == 1800
    assert result["world"]["imports"]["value_usd"] == 1600
    assert result["world"]["balance_usd"] == 200
    items = {row["key"]:row for row in result["items"]}
    assert items[842]["balance_usd"] == 200
    assert items[276]["balance_usd"] == -100 and items[276]["balance_status"] == "deficit"
    assert items[392]["balance_usd"] == -10 and items[392]["exports"]["value_usd"] == 0
    assert items[826]["balance_usd"] is None and items[826]["imports"]["observed_months"] == 1
    for direction in ("imports", "exports"):
        summary = result["world"][direction]
        assert all(row["file_id"] for row in summary["by_month"])
        assert sum(row[direction + "_usd"] or 0 for row in result["plot"]) == summary["value_usd"]

    incomplete = china_trade_balance(db, period="202503", months=2)
    assert incomplete["world"]["balance_usd"] is None
    assert incomplete["world"]["exports"]["chart_value_usd"] == 250
    assert incomplete["world"]["exports"]["by_month"][-1]["status"] == "missing_world_total"
    assert incomplete["world"]["imports"]["months_verified"] == 2
    assert china_trade_balance(db, period="202502")["world"]["balance_status"] == "deficit"


def test_group_balances_require_matching_monthly_member_sets_and_scope(ledger):
    db, _ = ledger
    fx = [
        row("TOTAL", 0, 600, flowCode="M"), row("TOTAL", 0, 1000), row("85", 0, 350, flowCode="M"),
        row("85", 0, 400), row("85", 276, 100), row("85", 251, 40), row("85", 251, 200, flowCode="M"),
    ]
    complete(ledger, "202501", fx)
    complete(ledger, "202502", fx + [row("85", 276, 80, flowCode="M")])
    exact = china_trade_balance(db, period="202502", cmd_code="85", destination_grouping="bloc")
    assert exact["world"]["balance_usd"] == 50 and exact["items"][0]["balance_usd"] == -140
    monthly = china_trade_balance(db, period="202502", months=2, cmd_code="85", destination_grouping="bloc")
    assert monthly["world"]["balance_usd"] == 100
    item = monthly["items"][0]
    assert item["key"] == "eu" and item["balance_reason"] == "member_mismatch" and item["balance_usd"] is None
    assert item["exports"]["observed_value_usd"] == 280 and item["imports"]["observed_value_usd"] == 480


def test_balance_shared_tail_and_reported_world_zero(ledger):
    db, _ = ledger
    complete(ledger, "202501", _import_rows((0, 1000), (842, 600), (276, 60), (392, 10), (826, 15)) +
             [row("TOTAL", key, value) for key, value in ((0, 1000), (842, 700), (276, 20), (392, 20), (826, 15))])
    result = china_trade_balance(db, period="202501", tail_pct=5)
    assert [row["key"] for row in result["plot"]] == [842, 276, "other", "unallocated"]
    assert result["plot"][2]["member_count"] == 2
    assert (result["plot"][2]["imports_usd"], result["plot"][2]["exports_usd"]) == (25, 35)
    assert len(result["items"]) == 4
    complete(ledger, "202502", _import_rows((0, 0), (842, 0)) + [row("TOTAL", 0, 100)])
    zero = china_trade_balance(db, period="202502")
    assert zero["world"]["balance_usd"] == 100
    assert zero["world"]["imports"]["mode"] == "world" and zero["world"]["imports"]["value_usd"] == 0
    assert zero["plot"] == [{"key":"unallocated", "name":"未分列差额", "imports_usd":0, "exports_usd":100}]


def _bilateral_products(scale=1, baseline=False):
    current = (("85", 180, 60), ("01", 25, 0), ("8501", 140, 45), ("850152", 100, 35),
               ("850153", 40, 10), ("90", 50, None))
    prior = (("85", 140, 65), ("01", 10, 5), ("8501", 110, 50), ("850152", 80, 42),
             ("850153", 30, 8), ("90", 40, 20))
    return [row(code, 842, amount * scale, flowCode=flow) for code, exports, imports in (prior if baseline else current)
            for flow, amount in (("X", exports), ("M", imports)) if amount is not None]


def test_partner_monthly_coverage_and_hs_contributions(ledger):
    db, _ = ledger
    complete(ledger, "202509", _regional_rows() + _import_rows((0, 200), (842, 110)) + _bilateral_products())
    complete(ledger, "202409", _import_rows((0, 500), (842, 130))
             + [row("TOTAL", 0, 800), row("TOTAL", 842, 250)] + _bilateral_products(baseline=True))
    complete(ledger, "202508", _import_rows((0, 500), (842, 100)), edition="H5")
    args = {"period":"202509", "classification_code":"H6", "partner":842}
    result = china_trade_partner(db, **args)
    assert result["partner_name"] == "美国" and result["hs_level"] == 2
    trend = result["trend"]
    assert trend["current"][0]["balance_usd"] == 190
    assert trend["baseline"][0]["balance_usd"] == 120 and trend["change_usd"] == 70
    assert all(trend["current"][0][side]["evidence"][0]["file_id"] for side in ("exports", "imports"))
    by_code = {item["key"]:item for item in result["items"]}
    assert by_code["85"]["contribution_usd"] == 45
    assert by_code["01"]["contribution_usd"] == 20 and by_code["01"]["current"]["imports"]["value_usd"] == 0
    assert by_code["90"]["contribution_usd"] is None and by_code["90"]["current"]["imports"]["value_usd"] is None
    assert result["product_totals"]["unallocated_change_usd"] == 5
    assert result["composition"]["exports"] == {
        "basis": "verified_total", "basis_value_usd": 300, "unallocated_usd": 45,
    }
    child = china_trade_partner(db, **args, product_prefix="85")
    assert child["hs_level"] == 4 and child["product_totals"]["change_usd"] == 45
    assert [(item["key"], item["contribution_usd"]) for item in child["items"]] == [("8501", 35)]
    leaf = china_trade_partner(db, **args, cmd_code="8501")
    assert leaf["hs_level"] == 6 and leaf["trend"]["current"][0]["balance_usd"] == 95
    assert [item["contribution_usd"] for item in leaf["items"]] == [27, 8]
    protected = china_trade_partner(db, **args, months=3)
    assert protected["trend"]["current"][1]["imports"]["status"] == "no_catalog"
    assert protected["trend"]["change_usd"] is None
    assert protected["composition"]["exports"]["basis"] == "observed_subtotal"
    assert all(item["contribution_usd"] is None for item in protected["items"])


def test_partner_group_must_compare_matching_members_and_consistent_child_amounts(ledger):
    db, _ = ledger
    rows = []
    for key in (826, 276):
        rows.extend([row("TOTAL", key, 100), row("TOTAL", key, 40, flowCode="M"),
                     row("85", key, 80), row("85", key, 35, flowCode="M")])
    complete(ledger, "202002", rows + [row("8501", 276, 90), row("8501", 276, 30, flowCode="M")])
    complete(ledger, "201902", rows + [row("8501", 276, 65), row("8501", 276, 30, flowCode="M")])
    region = china_trade_partner(db, partner="eu", period="202002", classification_code="H6", destination_grouping="bloc")
    assert region["trend"]["current"][0]["balance_usd"] == 60
    assert region["trend"]["baseline"][0]["balance_usd"] == 120
    assert not region["comparable_members"] and region["trend"]["change_usd"] is None
    assert region["items"][0]["contribution_usd"] is None
    country = china_trade_partner(db, partner=276, period="202002", classification_code="H6", product_prefix="85")
    assert country["trend"]["change_usd"] == 0
    assert country["composition"]["exports"]["basis"] == "observed_subtotal"
    assert country["items"][0]["current"]["exports"]["observed_value_usd"] == 90
    assert country["items"][0]["contribution_usd"] is None


def test_trade_matrix_coherent_cells_and_hs_levels(ledger):
    db, _ = ledger
    complete(ledger, "202509", _bilateral_products() + [row("01", 276, 10), row("01", 276, 10, flowCode="M")])
    complete(ledger, "202409", _bilateral_products(baseline=True))
    args = {"period":"202509", "classification_code":"H6"}
    result = china_trade_matrix(db, **args)
    assert [row["code"] for row in result["products"]] == ["85", "90", "01"]
    assert [col["key"] for col in result["partners"]] == [842, 276]
    cells = {(cell["product_code"], cell["partner_key"]):cell for cell in result["cells"]}
    us = cells["85", 842]
    assert (us["trade_usd"], us["delta_usd"], us["balance_usd"]) == (240, 35, 120)
    assert (cells["01", 842]["trade_usd"], cells["01", 842]["observed_imports_usd"]) == (25, 0)
    assert cells["01", 276]["balance_usd"] == 0 and cells["01", 276]["delta_usd"] is None
    assert cells["90", 842]["trade_usd"] is None and cells["90", 842]["observed_exports_usd"] == 50
    assert cells["90", 842]["covered_current"] == 0
    assert len(china_trade_matrix(db, **args, limit=1)["cells"]) == 1
    assert [row["code"] for row in china_trade_matrix(db, **args, cmd_code="85")["products"]] == ["8501"]
    assert [row["code"] for row in china_trade_matrix(db, **args, cmd_code="8501")["products"]] == ["850152", "850153"]
    assert [row["code"] for row in china_trade_matrix(db, **args, cmd_code="850152")["products"]] == ["850152"]
    gap = china_trade_matrix(db, **args, months=3)
    assert gap["cells"][0]["covered_current"] == 1 and gap["cells"][0]["trade_usd"] is None


def test_trade_matrix_region_coverage_blocks_false_year_on_year_change(ledger):
    db, _ = ledger
    rows = [row("85", code, value, flowCode=flow) for code in (276, 826)
            for flow, value in (("M", 10), ("X", 25))]
    complete(ledger, "202002", rows)
    complete(ledger, "201902", rows)
    matrix = china_trade_matrix(db, period="202002", classification_code="H6", destination_grouping="bloc")
    cell = next(item for item in matrix["cells"] if item["partner_key"] == "eu")
    assert cell["trade_usd"] == 35 and cell["balance_usd"] == 15
    assert cell["covered_baseline"] == 1 and cell["delta_usd"] is None


def test_structure_trend_fixed_ranks_world_residual_zero_and_gaps(ledger):
    db, _ = ledger
    complete(ledger, "202505", [
        row("TOTAL", 0, 1000), row("85", 0, 700), row("01", 0, 200), row("90", 0, 50),
        row("85", 842, 9999), row("8501", 0, 500), row("850152", 0, 400),
        *_import_rows((0, 100)), row("85", 0, 50, flowCode="M"), row("8501", 0, 40, flowCode="M"),
        row("850152", 0, 30, flowCode="M"),
    ])
    complete(ledger, "202506", [row("TOTAL", 0, 500), row("01", 0, 250)], edition="H5")
    complete(ledger, "202507", [row("TOTAL", 0, 1200), row("01", 0, 300), row("90", 0, 250)])
    complete(ledger, "202508", [row("TOTAL", 0, 100), row("85", 0, 101)])
    complete(ledger, "202509", [row("TOTAL", 0, 0), row("01", 0, 0)])

    result = china_trade_structure(db, period="202509", classification_code="H6", months=5, limit=2)
    assert result["verified_months"] == 3
    assert [item["key"] for item in result["series"]] == ["85", "01", "other", "unallocated"]
    may, june, july, august, september = result["items"]
    assert may["values_usd"] == {"85":700, "01":200, "other":50, "unallocated":50}
    assert may["file_id"] and june["status"] == "no_catalog" and june["total_usd"] is None
    assert all(value is None for value in june["values_usd"].values())
    assert july["values_usd"] == {"85":None, "01":300, "other":250, "unallocated":650}
    assert august["status"] == "inconsistent" and august["observed_total_usd"] == 100
    assert september["total_usd"] == 0 and september["values_usd"]["01"] == 0
    assert september["values_usd"]["85"] is None
    for row_data in result["items"]:
        if row_data["total_usd"] is not None:
            assert sum(value or 0 for value in row_data["values_usd"].values()) == row_data["total_usd"]

    fixed = {"period":"202505", "classification_code":"H6", "months":1, "flow_code":"M"}
    heading = china_trade_structure(db, **fixed, scope_code="85")
    assert heading["hs_level"] == 4 and heading["items"][0]["values_usd"] == {"8501":40, "unallocated":10}
    leaf = china_trade_structure(db, **fixed, scope_code="850152")
    assert leaf["items"][0]["values_usd"] == {"850152":30}
    with pytest.raises(ValueError):
        china_trade_structure(db, **fixed, scope_code="85", hs_level=2)


def test_waterfall_links_two_balances_and_includes_other_and_unallocated(ledger, monkeypatch):
    db, _ = ledger
    codes = ("01","27","29","39","61","73","84","85")
    changes = (60,-15,50,-10,40,-5,30,-2)
    for code in codes:
        monkeypatch.setitem(NAMES, code, code)
    for period, outbound, inbound, current in (("202409",400,600,False),("202509",800,500,True)):
        records = [row("TOTAL",842,outbound),row("TOTAL",842,inbound,flowCode="M")]
        for code,delta in zip(codes,changes):
            records.extend([row(code,842,30+(delta if current else 0)),row(code,842,40,flowCode="M")])
        complete(ledger,period,records)
    args = {"partner":842, "period":"202509", "classification_code":"H6"}
    result = china_trade_partner(db, **args)
    waterfall = result["waterfall"]
    assert waterfall["change_usd"] == 500
    rows = waterfall["steps"]
    assert rows[0]["to_usd"] == -200 and rows[-1]["to_usd"] == 300
    assert [step["value_usd"] for step in rows[1:7]] == [60,50,40,30,-15,-10]
    assert rows[-3]["key"] == "other" and rows[-3]["value_usd"] == -7 and rows[-3]["count"] == 2
    assert rows[-2]["value_usd"] == 352
    assert rows[-2]["to_usd"] == rows[-1]["value_usd"]
    assert all(previous["to_usd"] == nxt["from_usd"] for previous,nxt in zip(rows, rows[1:-1]))
    assert china_trade_partner(db, **args, months=3)["waterfall"] is None


def test_concentration_uses_reconciled_countries_and_preserves_lower_bounds(ledger):
    db, _ = ledger
    code = "850152"
    weights = [(842, 30), (276, 25), (392, 20), (826, 15), (702, 10)]
    exact_file = complete(ledger, "202501", [row(code, 0, 100), row(code, 840, 21), row(code, 97, 300)]
                          + [row(code, key, value) for key, value in weights]
                          + [row(code, 0, 40, flowCode="M"), row(code, 842, 40, flowCode="M")])
    complete(ledger, "202502", [row(code, 0, 100)] + [row(code, key, value) for key, value in weights[:3]])
    complete(ledger, "202503", [row(code, 0, 0), row(code, 842, 0)])
    complete(ledger, "202504", [row(code, 0, 20), row(code, 842, 21)])
    complete(ledger, "202505", [row(code, 0, 19)], edition="H5")
    args = {"classification_code": "H6", "cmd_code": code}
    data = china_trade_concentration(db, **args, period="202505", months=5, limit=2)
    exact, bound, zero, conflict, missing = data["items"]
    assert exact["file_id"] == exact_file.id
    assert exact["top3"] == {"share_pct": 75, "lower_bound_pct": 75}
    assert exact["top5"]["share_pct"] == 100 and exact["unallocated_usd"] == 0
    assert [item["partner_code"] for item in exact["partners"]] == [842, 276]
    assert exact["partner_count"] == 5 and exact["partners"][0]["share_pct"] == 30
    assert bound["top3"] == {"share_pct": None, "lower_bound_pct": 75}
    assert bound["top5"]["lower_bound_pct"] == 75 and bound["unallocated_usd"] == 25
    assert zero["world_usd"] == 0 and zero["status"] == "zero_total" and zero["top5"]["lower_bound_pct"] is None
    assert conflict["status"] == "inconsistent" and conflict["partners"][0]["share_pct"] is None
    assert missing["status"] == "no_catalog"
    imports = china_trade_concentration(db, **args, period="202501", months=1, flow_code="M")["items"][0]
    assert imports["top3"]["share_pct"] == imports["top5"]["share_pct"] == 100


def test_seasonality_aligns_calendar_months_and_checks_both_years(ledger):
    db, _ = ledger
    product = "850152"
    existing = complete(ledger, "202301", [row(product, 0, 50), row(product, 842, 50)])
    current = complete(ledger, "202401", [row(product, 0, 100), row(product, 842, 100)])
    complete(ledger, "202402", [row(product, 0, 0), row(product, 842, 0)])
    complete(ledger, "202403", [row(product, 0, 12)])
    incomplete = release(db, "202404", 3)
    task(db, incomplete, "seasonal-pending", count=0, status="pending", breakdown_mode="plus")
    complete(ledger, "202405", [row(product, 0, 20), row(product, 842, 20)], edition="H5")
    complete(ledger, "202406", [row("TOTAL", 0, 10), row(product, 0, 11), row(product, 842, 11)])
    complete(ledger, "202501", [row(product, 0, 0), row(product, 842, 0)])
    complete(ledger, "202502", [row(product, 0, 20), row(product, 842, 20)])
    complete(ledger, "202503", [row(product, 0, 99), row(product, 842, 99)])
    args = {"period": "202502", "classification_code": "H6", "cmd_code": product, "years": 2}
    result = china_trade_seasonality(db, **args, partner_code=842)
    assert result["period_from"] == "202401" and len(result["items"]) == 14
    months = {row["period"]: row for row in result["items"]}
    assert months["202401"]["yoy_pct"] == 100
    assert months["202401"]["file_id"] == current.id and months["202401"]["baseline"]["file_id"] == existing.id
    assert months["202403"]["status"] == "missing_amount"
    assert months["202404"]["value_usd"] is None and months["202405"]["status"] == "no_catalog"
    assert months["202406"]["status"] == "inconsistent" and months["202406"]["observed_value_usd"] == 11
    assert months["202501"]["value_usd"] == 0 and months["202501"]["yoy_pct"] == -100
    assert months["202502"]["yoy_status"] == "zero_baseline" and months["202502"]["yoy_pct"] is None
    world = china_trade_seasonality(db, **args)
    assert next(row for row in world["items"] if row["period"] == "202403")["value_usd"] == 12


def test_regional_trade_keeps_directions_unknowns_and_explicit_zero(ledger):
    db, _ = ledger
    total = "TOTAL"
    china = complete(ledger, "202508", [row(total, 0, 200), row(total, 842, 60), row(total, 840, 55),
                                        row(total, 276, 10), row(total, 842, 999, flowCode="M")])
    complete(ledger, "202509", [row(total, 0, 110), row(total, 842, 0), row(total, 276, 80)])
    complete(ledger, "202509", [row(total, 0, 200), row(total, 156, 35)], reporter=842)
    complete(ledger, "202509", [row(total, 0, 120), row(total, 156, 80)], reporter=276)
    complete(ledger, "202509", [row(total, 0, 2), row(total, 156, 10)], reporter=392)
    complete(ledger, "202508", [row(total, 0, 200), row(total, 156, 200)], reporter=842, edition="H5")
    base = {"end_period": "202509", "months": 2, "regions": ("china", "us", "eu", "japan")}
    response = regional_trade(db, **base)
    edges = {(edge["origin"], edge["destination"]): edge for edge in response["edges"]}
    assert len(edges) == 12
    outgoing = edges["china", "us"]
    assert outgoing["coverage_status"] == "verified" and outgoing["observed_pairs"] == outgoing["expected_pairs"] == 2
    assert outgoing["value_usd"] == 60
    incoming = edges["us", "china"]
    assert incoming["coverage_status"] == "partial" and incoming["value_usd"] is None
    assert incoming["observed_value_usd"] == 35 and incoming["observed_pairs"] == 1
    assert edges["eu", "china"]["observed_value_usd"] == 80 and edges["eu", "china"]["expected_pairs"] > 40
    assert edges["japan", "china"]["observed_value_usd"] is None
    detail = regional_trade(db, **base, origin="china", destination="us")["edges"][0]
    assert {k: v for k, v in detail.items() if k != "by_month"} == outgoing
    first, last = detail["by_month"]
    assert first["reporters"][0]["file_ids"] == [china.id]
    assert last["value_usd"] == 0
    assert regional_trade(db, regions=base["regions"])["period_to"] == "202509"
    with pytest.raises(ValueError):
        regional_trade(db, regions=("china", "china"))
    with pytest.raises(ValueError):
        regional_trade(db, **base, origin="china")


def test_regional_trade_groups_members_by_reporting_month(ledger):
    db, _ = ledger
    cross = dict(regions=("china","asean"),origin="china",destination="asean")
    for period in ("202509","202510"):
        complete(ledger, period, [row("TOTAL", 0, 200), row("TOTAL", 702, 10), row("TOTAL", 626, 90)])
    result = regional_trade(db, **cross, end_period="202510", months=2)["edges"][0]
    before, after = result["by_month"]
    assert before["observed_value_usd"] == 10 and before["observed_pairs"] == 1
    assert after["observed_value_usd"] == 100 and after["observed_pairs"] == 2
    assert after["expected_pairs"] == before["expected_pairs"] + 1
    cross = dict(regions=("china","eu"),origin="china",destination="eu")
    for period in ("202001","202002"):
        complete(ledger, period, [row("TOTAL", 0, 200), row("TOTAL", 826, 150), row("TOTAL", 276, 20)])
    result = regional_trade(db, **cross, end_period="202002", months=2)["edges"][0]
    assert [entry["observed_value_usd"] for entry in result["by_month"]] == [170,20]


def _check_browser(url, executable):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=executable)
        for width in (1440, 390):
            page = browser.new_page(viewport={"width": width, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(url + "/console#comtrade")
            page.locator("#connection-button").click()
            page.locator("#api-key-input").fill("management")
            page.locator("#save-connection").click()
            page.locator("#ct-show-china").click()
            expect(page.locator("#ce-summary")).to_contain_text("2025-12")
            expect(page.locator("#ce-chart .ce-pie")).to_be_visible()
            row = page.locator("#ce-rows tr").filter(has_text="电气设备")
            expect(row).to_contain_text("50%")
            row.get_by_role("button", name="展开下级").click()
            page.locator("#ce-rows tr").filter(has_text="电动机").get_by_role("button", name="展开下级").click()
            page.locator("#ce-rows").get_by_role("button", name="交流电动机", exact=True).click()
            expect(page.locator("#ce-trend-chart svg")).to_be_visible()
            expect(page.locator("#ce-trend-status")).to_contain_text("缺报")
            page.locator("#ce-trend-measure").select_option("share_pct")
            expect(page.locator("#ce-trend-chart svg")).to_have_attribute("aria-label", "月度出口占比折线图")
            page.locator("#ce-concentration summary").click()
            concentration = page.locator("#ce-concentration-chart svg")
            expect(concentration).to_be_visible()
            expect(page.locator("#ce-concentration-facts")).to_contain_text("≥73.3%")
            assert concentration.evaluate(
                "svg => svg.getBoundingClientRect().right <= svg.closest('details').getBoundingClientRect().right + 1"
            )
            expect(page.locator("#ce-concentration-rows")).to_contain_text("美国 (842)")
            concentration.locator("rect[data-period='202511']").press("Enter")
            expect(page.locator("#ce-concentration-title")).to_contain_text("2025-11")
            expect(page.locator("#ce-concentration-facts")).to_contain_text("本地目录中没有")
            page.locator("#ce-trend-months").select_option("6")
            expect(concentration.locator("rect[data-period]")).to_have_count(6)
            page.locator("#ce-trend-months").select_option("12")
            page.locator("#ce-seasonality summary").click()
            page.locator("#ce-seasonality-metric").select_option("yoy_pct")
            dec = page.locator("#ce-seasonality-rows button[data-period='202512']")
            expect(dec).to_have_text("+50%")
            dec.press("Enter")
            expect(page.locator("#ce-seasonality-facts")).to_contain_text("上年同期 200 美元")
            expect(page.locator("#ce-seasonality-rows button[data-period='202511']")).to_have_attribute(
                "data-status", "current_unavailable")
            page.locator("#ce-seasonality-years").select_option("2")
            expect(page.locator("#ce-seasonality-rows tr")).to_have_count(2)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.locator("#ce-go-destinations").click()
            expect(page.locator("#ce-chart svg")).to_be_visible()
            expect(page.locator("#ce-chart-title")).to_have_text("出口目的地桑基图")
            expect(page.locator("#ce-chart .ce-sankey")).to_contain_text("全球出口额")
            node = page.locator("#ce-chart .ce-sankey-label").filter(has_text="美国")
            expect(node).to_contain_text("<1 亿美元 · 40%")
            expect(node).to_have_attribute("title", "美国 · 120 美元")
            node.focus()
            expect(page.locator("#ce-chart .ce-flow-emphasis")).to_have_count(1)
            expect(page.locator("#ce-chart .ce-flow-dim")).to_have_count(2)
            node.press("Enter")
            expect(page.locator("#ce-trend-chart svg")).to_be_visible()
            page.go_back()
            expect(page.locator("#ce-rows tr").filter(has_text="美国")).to_contain_text("40%")
            page.locator("#ce-rows").get_by_role("button", name="美国 (842)").click()
            expect(page.locator("#ce-trend-chart svg")).to_be_visible()
            expect(page.locator("#ce-concentration")).to_be_hidden()
            expect(page.locator("#ce-seasonality-status")).to_contain_text("所选伙伴")
            expect(dec).to_have_text("+20%")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.go_back()
            page.go_back()
            expect(page.locator("#ce-go-markets")).to_be_visible()
            page.locator("#ce-go-markets").click()
            expect(page.locator("#ta-code")).to_have_value("850152")
            page.goto(url + "/console?trade_view=china&ce_group=destination&ce_month=202601&ce_edition=H6#comtrade")
            expect(page.locator("#ce-chart svg")).to_be_visible()
            expect(page.locator("#ce-chart .ce-sankey")).to_contain_text("已观测小计")
            expect(page.locator("#ce-chart .ce-sankey-label")).to_have_text("美国<1 亿美元")
            expect(page.locator("#ce-chart-note")).to_contain_text("该月尚未采齐")
            expect(page.locator("#ce-chart")).not_to_contain_text("%")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.goto(url + "/console?trade_view=china&ce_group=destination&ce_month=202509&ce_edition=H6#comtrade")
            expect(page.locator("#ce-chart .ce-sankey-label").filter(has_text="美国")).to_contain_text("300 亿美元")
            page.locator("#ce-destination-grouping").select_option("bloc")
            expect(page.locator("#ce-chart .ce-sankey-label").filter(has_text="欧盟")).to_contain_text("160 亿美元")
            expect(page.locator("#ce-chart .ce-sankey-label").filter(has_text="东盟")).to_contain_text("125 亿美元")
            expect(page.locator("#ce-chart .ce-sankey-label").filter(has_text="东帝汶")).to_be_visible()
            page.locator("#ce-chart .ce-sankey-label").filter(has_text="欧盟").click()
            expect(page.locator("#ce-member-title")).to_have_text("欧盟 · 组成地区")
            expect(page.locator("#ce-member-rows")).to_contain_text("法国 (251)")
            page.locator("#ce-destination-grouping").select_option("continent")
            expect(page.locator("#ce-chart .ce-sankey-label").filter(has_text="欧洲")).to_contain_text("280 亿美元")
            page.locator("#ce-amount-precision").select_option("2")
            expect(page.locator("#ce-chart .ce-sankey-label").filter(has_text="欧洲")).to_contain_text("280.00 亿美元")
            with page.expect_download() as exported:
                page.locator("#ce-download-png").click()
            download = exported.value
            assert download.suggested_filename == "tradeview-china-exports-202509-all-continent.png"
            blob = Path(download.path()).read_bytes()
            assert blob[:8] == b"\x89PNG\r\n\x1a\n"
            png_width, png_height = struct.unpack(">II", blob[16:24])
            assert png_width >= 1800 and png_height > 400 and len(blob) > 5000
            page.locator("#ce-destination-grouping").select_option("country")
            page.locator("#ce-direction").select_option("M")
            page.locator("#ce-month-count").select_option("3")
            expect(page.locator("#ce-chart-title")).to_have_text("进口来源桑基图")
            expect(page.locator("#ce-summary")).to_contain_text("2025-07 至 2025-09")
            expect(page.locator("#ce-summary")).to_contain_text("核验 2/3 月")
            page.locator("#ce-month-coverage summary").click()
            expect(page.locator("#ce-month-coverage-rows")).to_contain_text("2025-07 · 本地目录中没有")
            sankey = page.locator("#ce-chart .ce-sankey-import")
            expect(sankey.locator("svg")).to_have_attribute("aria-label", "中国进口来源桑基图，从来源地流向中国")
            assert sankey.locator(".ce-sankey-destinations").bounding_box()["x"] < sankey.locator(".ce-sankey-source").bounding_box()["x"]
            expect(sankey.locator(".ce-sankey-label")).to_have_count(4)
            page.locator("#ce-flow-tail").select_option("5")
            expect(sankey.locator(".ce-sankey-label")).to_have_count(3)
            expect(page.locator("#ce-chart-note")).to_contain_text("末尾 2 项累计")
            expect(page.locator("#ce-rows tr")).to_have_count(4)
            with page.expect_download() as exported:
                page.locator("#ce-download-png").click()
            download = exported.value
            assert download.suggested_filename == "tradeview-china-imports-202507-202509-all-country.png"
            assert Path(download.path()).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
            sankey.locator(".ce-sankey-label").filter(has_text="美国").click()
            expect(page.locator("#ce-trend-title")).to_contain_text("月度进口趋势")
            expect(page.locator("#ce-trend-chart svg")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.locator("#ce-direction").select_option("B")
            expect(page.locator("#ce-chart-title")).to_have_text("双向桑基图")
            expect(page.locator(".ce-balance-tile-balance")).to_contain_text("待核验")
            expect(page.locator("#ce-summary")).to_contain_text("进口核验 2/3 月")
            expect(page.locator("#ce-summary")).to_contain_text("出口核验 1/3 月")
            page.locator("#ce-month-count").select_option("1")
            expect(page.locator(".ce-balance-tile-balance")).to_contain_text("顺差 800.00 亿美元")
            graphs = page.locator(".ce-balance-ribbons svg")
            left = graphs.nth(0).locator("path[data-key='842']")
            right = graphs.nth(1).locator("path[data-key='842']")
            assert float(right.get_attribute("data-thickness")) / float(left.get_attribute("data-thickness")) == pytest.approx(300 / 110)
            page.locator(".ce-balance-labels").first.locator("button[data-key='842']").click()
            expect(left).to_have_class("ce-flow-band ce-flow-link ce-flow-emphasis")
            expect(right).to_have_class("ce-flow-band ce-flow-link ce-flow-emphasis")
            expect(page.locator(".ce-balance-selection")).to_contain_text("顺差 190.00 亿美元")
            expect(page.locator("#ce-partner-heading")).to_have_text("美国 · 进出口详情")
            expect(page.locator("#ce-partner-window")).to_contain_text("上年同期 2024-09")
            expect(page.locator("#ce-partner-coverage")).to_contain_text("同比变动 +70.00 亿美元")
            expect(page.locator("#ce-partner-bars svg rect")).to_have_count(2)
            page.locator("#ce-partner-baseline").uncheck()
            expect(page.locator("#ce-partner-bars svg rect")).to_have_count(1)
            page.locator("#ce-partner-baseline").check()
            expect(page.locator("#ce-partner-treemap button[data-product='85']")).to_be_visible()
            expect(page.locator("#ce-partner-contribution-rows tr[data-product='85']")).to_contain_text("+4,500,000,000")
            expect(page.locator("#ce-waterfall-summary")).to_contain_text("同比变动 +7,000,000,000 美元")
            assert page.locator("#ce-waterfall svg").evaluate(
                "svg => svg.viewBox.baseVal.width === svg.parentElement.clientWidth"
            )
            step = page.locator("#ce-waterfall rect[data-step='85']")
            expect(step).to_have_attribute("data-from", "12000000000")
            expect(step).to_have_attribute("data-to", "16500000000")
            page.locator("#ce-waterfall g").filter(has=page.locator("rect[data-step='85']")).press("Enter")
            expect(page.locator("#ce-partner-treemap button[data-product='8501']")).to_be_visible()
            page.go_back()
            expect(page.locator("#ce-partner-treemap button[data-product='85']")).to_be_visible()
            page.locator("#ce-partner-products-imports").click()
            expect(page.locator("#ce-partner-product-note")).to_contain_text("进口构成")
            expect(page.locator("#ce-partner-treemap button[data-product='01']")).to_have_count(0)
            page.locator("#ce-partner-treemap button[data-product='85']").click()
            expect(page.locator("#ce-partner-treemap button[data-product='8501']")).to_be_visible()
            page.locator("#ce-partner-treemap button[data-product='8501']").click()
            expect(page.locator("#ce-partner-treemap button[data-product='850152']")).to_be_visible()
            expect(page.locator("#ce-partner-contribution-rows tr[data-product='850152']")).to_contain_text("+2,700,000,000")
            page.go_back()
            expect(page.locator("#ce-partner-treemap button[data-product='8501']")).to_be_visible()
            page.locator("#ce-partner-close").click()
            expect(page.locator("#ce-partner-detail")).to_be_hidden()
            page.locator("#ce-balance-rows").get_by_role("button", name="美国", exact=True).click()
            expect(page.locator("#ce-partner-treemap button[data-product='85']")).to_be_visible()
            page.locator("#ce-partner-month-detail summary").click()
            expect(page.locator("#ce-partner-month-rows")).to_contain_text("上年同期 · 2024-09")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            expect(page.locator("#ce-balance-rows .is-surplus").first).to_be_visible()
            expect(page.locator("#ce-balance-rows .is-deficit").first).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            with page.expect_download() as exported:
                page.locator("#ce-download-png").click()
            download = exported.value
            assert download.suggested_filename == "tradeview-china-balance-202509-all-country.png"
            assert Path(download.path()).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
            page.locator("#ce-structure-jump").click()
            expect(page.locator("#ce-structure-status")).to_contain_text("核验")
            expect(page.locator("#ce-structure-chart svg")).to_have_attribute("aria-label", "商品金额堆叠面积图")
            expect(page.locator("#ce-structure-chart polygon[data-series='85']")).to_have_count(1)
            expect(page.locator("#ce-structure-chart rect[data-gap='202507']")).to_be_visible()
            page.locator("#ce-structure-mode").select_option("share")
            expect(page.locator("#ce-structure-chart svg")).to_have_attribute("aria-label", "商品结构占比堆叠面积图")
            page.locator("#ce-structure-flow").select_option("M")
            expect(page.locator("#ce-structure-status")).to_contain_text("全球进口")
            expect(page.locator("#ce-structure-chart polygon[data-series='85']")).to_have_count(1)
            page.locator("#ce-structure-evidence summary").click()
            expect(page.locator("#ce-structure-rows")).to_contain_text("2025-09")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.locator("#ce-structure-panel > summary").click()
            page.locator("#ce-jump-matrix").click()
            heat = page.locator("#ce-matrix-rows button[data-code='85'][data-partner='842']")
            expect(heat).to_be_visible()
            expect(heat).to_have_attribute("aria-label", re.compile(r"贸易额 24,000,000,000 美元"))
            page.locator("#ce-matrix-metric").select_option("delta_usd")
            expect(heat).to_have_attribute("aria-label", re.compile(r"同比增减额 3,500,000,000 美元"))
            expect(page.locator("#ce-matrix-rows button[data-code='90'][data-partner='842']")).to_have_text("—")
            page.locator("#ce-matrix-metric").select_option("balance_usd")
            expect(heat).to_have_attribute("aria-label", re.compile(r"贸易差额 12,000,000,000 美元"))
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            heat.click()
            expect(page.locator("#ce-partner-heading")).to_contain_text("美国 · 进出口详情")
            expect(page.locator("#ce-partner-window")).to_contain_text("HS 85")
            expect(page.locator("#ce-partner-treemap button[data-product='8501']")).to_be_visible()
            page.locator("#ce-direction").select_option("X")
            expect(page.locator("#ce-chart-title")).to_have_text("出口目的地桑基图")
            expect(page.locator("#ce-balance")).to_be_hidden()
            expect(page.locator("#ce-matrix-panel")).to_be_hidden()
            page.goto(url + "/console?trade_view=analysis&end_period=202509#comtrade")
            page.locator("#ta-regional > summary").click()
            chord = page.locator("#rt-chart svg")
            expect(chord).to_be_visible()
            expect(chord.locator("path[data-flow='china-us']")).to_have_attribute("aria-label",re.compile("300 亿美元"))
            expect(chord.locator("path[data-flow='us-china']")).to_have_attribute("aria-label",re.compile("70 亿美元"))
            expect(chord.locator("path[data-flow='china-eu']")).to_have_class("rt-chord partial")
            chord.locator("path[data-flow='china-us']").press("Enter")
            expect(page.locator("#rt-detail-title")).to_have_text("中国 → 美国")
            expect(page.locator("#rt-detail-months")).to_contain_text("Parquet #")
            expect(page.locator("#rt-coverage")).to_contain_text("报告方月份")
            expect(page.locator("#rt-table button[data-flow='eu-us']").locator("xpath=../..")).to_contain_text("无可用数据")
            page.locator("#rt-form input[value='eu']").uncheck()
            page.locator("#rt-form input[value='asean']").uncheck()
            page.locator("#rt-form button[type='submit']").click()
            expect(page.locator("#rt-table tr")).to_have_count(2)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.goto(url + "/console?trade_view=china&ce_month=202312&ce_edition=H6#comtrade")
            for flow, title in (("X", "出口商品占比"), ("M", "进口商品占比")):
                page.locator("#ce-direction").select_option(flow)
                expect(page.locator("#ce-chart-title")).to_have_text(title)
                pie = page.locator("#ce-chart .ce-pie")
                legend = page.locator("#ce-chart .ce-legend")
                expect(legend.get_by_role("button", name=LONG_PRODUCT_NAME)).to_be_visible()
                card_bounds = page.locator("#ce-chart-zone").bounding_box()
                table_bounds = page.locator("#ce-ranked").bounding_box()
                for locator in (pie, legend):
                    bounds = locator.bounding_box()
                    assert bounds["x"] >= card_bounds["x"]
                    assert bounds["x"] + bounds["width"] <= card_bounds["x"] + card_bounds["width"] + 1
                    assert bounds["x"] + bounds["width"] <= table_bounds["x"] or (
                        bounds["y"] + bounds["height"] <= table_bounds["y"]
                    )
                assert legend.locator("button").evaluate_all(
                    "buttons => buttons.every(button => button.scrollWidth <= button.clientWidth + 1)"
                )
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors, errors
            page.close()
        browser.close()


async def _browse(app, executable):
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, log_level="warning"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        service = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            for _ in range(500):
                if server.started:
                    break
                await asyncio.sleep(.01)
            assert server.started
            await asyncio.to_thread(_check_browser, url, executable)
        finally:
            server.should_exit = True
            await service


def test_http_mcp_and_optional_chromium_share_export_results(tmp_path, monkeypatch):
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(f"paths:\n  data_dir: {tmp_path}/data\n  outputs_dir: {tmp_path}/out\n")
    monkeypatch.setenv("TRADE_VIEW_API_KEY", "management")
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", "read-export")
    monkeypatch.delenv("TRADE_VIEW_COMTRADE_URL", raising=False)
    app = create_app(str(cfg))

    async def verify():
        async with app.router.lifespan_context(app):
            with SessionLocal() as db:
                populate((db, tmp_path))
                complete((db, tmp_path), "202412", [row("850152", 0, 200), row("850152", 842, 100)])
                scale = 100000000
                complete((db, tmp_path), "202508", _import_rows((0, 200), (842, 100), (276, 90), (392, 2), (826, 1),
                                                              scale=scale))
                complete((db, tmp_path), "202509", _regional_rows(scale) + [row("TOTAL", 392, 0)] +
                         _import_rows((0, 200), (842, 110), (276, 85), (392, 2), (826, 1), scale=scale) +
                         _bilateral_products(scale) + [row("85", 0, 500*scale), row("01", 0, 200*scale),
                                                       row("85", 0, 160*scale, flowCode="M")])
                complete((db, tmp_path), "202409", _import_rows((0, 500), (842, 130), scale=scale)
                         + [row("TOTAL", 0, 800*scale), row("TOTAL", 842, 250*scale)] + _bilateral_products(scale, baseline=True))
                complete((db, tmp_path), "202312", [
                    item for flow in ("X", "M") for item in (
                        row("TOTAL", 0, 500*scale, flowCode=flow),
                        row("85", 0, 300*scale, cmdDesc=LONG_PRODUCT_NAME, flowCode=flow),
                        row("90", 0, 150*scale, cmdDesc="X"*210, flowCode=flow),
                    )
                ])
                complete((db, tmp_path), "202509", [row("TOTAL", 0, 300*scale), row("TOTAL", 156, 70*scale)], reporter=842)
                db.commit()
            url = "http://127.0.0.1"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=url,
                                         headers={"Authorization": "Bearer read-export"}) as client:
                async with streamable_http_client(url + "/mcp", http_client=client) as (read, send, _):
                    async with ClientSession(read, send) as agent:
                        await agent.initialize()
                        tools = {item.name: item for item in (await agent.list_tools()).tools}
                        args = {"period": "202512", "classification_code": "H6"}
                        fixtures = [
                            ("china_trade_concentration", "/concentration", {**args, "cmd_code": "850152", "months": 6}, {}),
                            ("china_trade_seasonality", "/seasonality", {**args, "cmd_code": "850152", "partner_code": 842}, {}),
                            ("china_trade_structure", "/structure-trend", {**args, "period":"202509",
                                                                           "months":6, "hs_level":2}, {}),
                            ("china_trade_matrix", "/matrix", {**args, "period":"202509", "limit":6}, {}),
                            ("china_trade_partner", "/partner", {**args, "period":"202509", "partner":842,
                                                               "product_prefix":"85"}, {}),
                            ("china_trade_balance", "/balance", {**args, "period": "202509", "months": 3,
                                                                "tail_pct": 5}, {}),
                            ("china_export_products", "/mix", {**args, "hs_level": 6, "parent_code": "8501"}, {}),
                            ("china_export_destinations", "/mix", {**args, "cmd_code": "850152"}, {"group_by": "destination"}),
                            ("china_export_destinations", "/mix", {**args, "period": "202509", "destination_grouping": "bloc",
                                                                  "flow_limit": 0}, {"group_by": "destination"}),
                            ("china_export_destinations", "/mix", {**args, "period": "202509", "flow_code": "M",
                                                                  "months": 3, "tail_pct": 5}, {"group_by": "destination"}),
                            ("china_export_trend", "/trend", {"period_from": "202508", "period_to": "202509",
                                                               "classification_code": "H6", "flow_code": "M", "partner_code": 842}, {}),
                            ("china_export_trend", "/trend", {"period_from": "202510", "period_to": "202512",
                                                              "classification_code": "H6", "cmd_code": "850152", "partner_code": 842}, {}),
                        ]
                        for name, path, supplied, rest in fixtures:
                            assert tools[name].annotations.readOnlyHint
                            expected = await client.get(API + path, params={**supplied, **rest}, headers={"X-API-Key": "read-export"})
                            assert expected.status_code == 200, expected.text
                            result = await agent.call_tool(name, supplied)
                            assert not result.isError and result.structuredContent == expected.json()
                        regional_params = {"regions": ["china", "us"], "end_period": "202509",
                                           "origin": "us", "destination": "china"}
                        expected = await client.get("/api/v1/comtrade/analysis/regional-trade",
                                                    params={**regional_params, "regions": "china,us"},
                                                    headers={"X-API-Key": "read-export"})
                        actual = await agent.call_tool("regional_trade_flows", regional_params)
                        assert tools["regional_trade_flows"].annotations.readOnlyHint and expected.status_code == 200
                        assert not actual.isError and actual.structuredContent == expected.json()
                        assert actual.structuredContent["edges"][0]["value_usd"] == 70*scale
                assert (await client.get(API + "/mix")).status_code == 401
                assert (await client.get(API + "/partner", params={"period":"202509", "classification_code":"H6", "partner":"eu"},
                                         headers={"X-API-Key":"read-export"})).status_code == 422
                assert (await client.get(API + "/mix", params={"hs_level": 3},
                                         headers={"X-API-Key": "read-export"})).status_code == 422
            executable = os.getenv("TRADE_VIEW_TEST_CHROMIUM")
            if executable:
                await _browse(app, executable)

    asyncio.run(verify())
