"""Statistical invariants and HTTP contracts for a shared product/import analysis."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from trade_view.comtrade.api.analysis import router
from trade_view.comtrade.db.database import Base, get_db
from trade_view.comtrade.db.models import Availability, CollectionTask
from trade_view.comtrade.services import trade_analysis as stats


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def row(code, period, values, status="verified"):
    return {"reporter_code": code, "reporter_desc": f"Market {code}", "period": period,
            "status": status, "reason": None if status == "verified" else "文件缺失",
            "partners": {partner: {"partner_code": partner, "partner_desc": f"Source {partner}",
                                   "primary_value": value, "file_id": idx, "task_id": idx + 100}
                         for idx, (partner, value) in enumerate(values.items(), start=1)}}


def stub(monkeypatch, rows):
    def read(db, *, classification_code, cmd_code, period_from, period_to, reporter_code):
        assert classification_code == "H6" and cmd_code == "010121"
        return sorted((r for r in rows if period_from <= r["period"] <= period_to
                       and reporter_code in (None, r["reporter_code"])), key=lambda r: (r["reporter_code"], r["period"]))
    monkeypatch.setattr(stats, "iter_monthly_facts", read)


def analyze(db, **kwargs):
    return stats.analyze_trade(db, cmd_code="010121", end_period="202512", **kwargs)


def test_market_growth_and_supplier_effects_and_evidence(db, monkeypatch):
    months = [f"{year}{month:02}" for year in (2024, 2025) for month in range(1, 13)]
    rows = [row(842, month, {0: 1000, 156: 200, 276: 600, 97: 1300, 899: 200}) for month in months[:12]]
    rows += [row(842, month, {0: 1200, 156: 216, 276: 900, 97: 1300, 899: 100}) for month in months[12:]]
    rows += [row(124, month, {0: 1000, 156: None}) for month in months[:-1]]
    stub(monkeypatch, rows)
    ranks = analyze(db)
    assert ranks["coverage"] == {"total_markets": 2, "comparable_markets": 1}
    assert analyze(db, page=2, page_size=1)["items"][0]["reporter_code"] == 124
    assert analyze(db, comparable_only=True)["total"] == 1
    detail = analyze(db, reporter_code=842)
    market = detail["market"]
    assert market == ranks["items"][0]
    assert market["current_usd"] == 14400 and market["base_usd"] == 12000
    assert market["share_pct"] == 18 and market["base_share_pct"] == 20
    assert market["growth_pct"] == 20 and market["share_change_pp"] == -2
    assert detail["effects"] == {"market_effect_usd": 480, "share_effect_usd": -288, "partner_delta_usd": 192}
    assert [r["partner_code"] for r in detail["suppliers"]] == [276, 156]
    assert detail["trend"][-1]["partner_file_id"] == 2 and detail["trend"][-1]["world_task_id"] == 101
    assert detail["flow_available"] and detail["latest_flow_available"]
    missing = analyze(db, reporter_code=124)
    assert missing["market"]["latest_observed_period"] == "202511"
    assert missing["market"]["covered_current"] == 11 and missing["market"]["current_usd"] is None
    assert missing["trend"][-1]["status"] == "no_catalog" and missing["trend"][-1]["world_file_id"] is None


def test_comparable_zero_missing_partner_and_impossible_totals(db, monkeypatch):
    stub(monkeypatch, [row(156, "202412", {0: 0, 156: 0}), row(156, "202512", {0: 100, 156: 30}),
                       row(276, "202412", {0: 10}), row(276, "202512", {0: 4, 156: 2, 276: 3}),
                       row(392, "202512", {0: 2, 156: None})])
    zero, conflict, sparse = [analyze(db, months=1, reporter_code=code) for code in (156, 276, 392)]
    assert zero["market"]["delta_usd"] == 100 and zero["market"]["growth_pct"] is None
    assert zero["market"]["base_share_pct"] is None and zero["effects"]["market_effect_usd"] is None
    assert zero["market"]["partner_base_usd"] == 0
    assert conflict["market"]["partner_base_usd"] is None and conflict["market"]["share_pct"] is None
    assert not conflict["flow_available"] and not conflict["latest_flow_available"]
    assert conflict["trend"][-1]["share_pct"] is None and conflict["suppliers"][0]["share_pct"] is None
    assert sparse["market"]["partner_covered_current"] == 0 and not sparse["flow_available"]
    assert sparse["trend"][-1]["partner_file_id"] == 2


def test_market_scatter_covers_all_pages_and_preserves_unknown_share(db, monkeypatch):
    stub(monkeypatch, [row(156, "202412", {0: 0}), row(156, "202512", {0: 500}),
                       row(276, "202412", {0: 50}), row(276, "202512", {0: 0}),
                       row(392, "202412", {0: 25, 156: 0}), row(392, "202512", {0: 50, 156: 0}),
                       row(840, "202412", {0: 40, 156: 10}), row(840, "202512", {0: 40, 156: 10}),
                       row(826, "202512", {0: 1000})])
    result = analyze(db, months=1, page_size=1, include_scatter=True)
    assert len(result["items"]) == 1
    points = {item["reporter_code"]: item for item in result["scatter"]}
    assert set(points) == {276, 392, 840}
    assert points[276]["current_usd"] == 0 and points[276]["growth_pct"] == -100
    assert points[276]["share_pct"] is None and points[392]["share_pct"] == 0
    assert points[840]["share_pct"] == 25 and points[840]["growth_pct"] == 0


def test_automatic_window_keeps_last_common_verified_endpoint(db):
    for period in ("202410", "202510", "202511", "202512"):
        available = Availability(dataset_code=f"pub-{period}", reporter_code=842, period=period,
                                 classification_code="H6", total_records=1)
        db.add(available)
        db.add(CollectionTask(task_key=period, reporter_code=842, period=period,
                              availability_dataset_code=available.dataset_code, classification_code="H6",
                              expected_records=1, returned_records=0 if period == "202512" else 1,
                              status="pending" if period == "202512" else "completed"))
    db.commit()
    assert stats._default_end(db, "H6", 1) == "202510"
    assert stats._default_end(db, "H6", 12) == "202511"
    assert stats._default_end(db, "H5", 1) is None


def test_route_limits_empty_catalog_and_external_mode(db):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/comtrade")
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        url = "/api/v1/comtrade/analysis/markets"
        for query in ({"cmd_code": "0*"}, {"cmd_code": "010121", "months": "2"},
                      {"cmd_code": "010121", "classification_code": "HS"},
                      {"cmd_code": "010121", "end_period": "202513"}, {"cmd_code": "01", "page_size": "101"}):
            assert client.get(url, params=query).status_code == 422
        res = client.get(url, params={"cmd_code": "010121", "months": 1}).json()
        assert res["cmd_code"] == "010121" and res["items"] == [] and res["window"]["end_period"] is None
        detail = client.get(url.replace("markets", "market/842"), params={"cmd_code": "01", "end_period": "202512", "months": 1}).json()
        assert detail["market"]["covered_current"] == 0 and len(detail["trend"]) == 2
        for code in (97, 975, 999):
            assert client.get(url, params={"cmd_code": "01", "partner_code": code}).status_code == 422
            assert client.get(url.replace("markets", f"market/{code}"), params={"cmd_code": "01"}).status_code == 422
        for code in (840, 842, 251):
            assert client.get(url.replace("markets", f"market/{code}"), params={"cmd_code": "01", "partner_code": code}).is_success
        app.state.comtrade_external = True
        assert client.get(url, params={"cmd_code": "01"}).status_code == 409

def test_un_customs_codes_kept_and_groups_stay_out_of_rankings(db, monkeypatch):
    values = {0: 300, 251: 100, 842: 80, 757: 60, 97: 400, 899: 30}
    stub(monkeypatch, [row(code, "202512", values) for code in (0, 97, 975, 251, 842, 757)])
    ranks = analyze(db, months=1)
    assert {r["reporter_code"] for r in ranks["items"]} == {251, 842, 757}
    view = analyze(db, months=1, reporter_code=842)
    assert [s["partner_code"] for s in view["latest_suppliers"]] == [251, 842, 757]
    assert view["flow_available"]
