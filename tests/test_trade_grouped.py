import hashlib

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trade_view.comtrade.api import statistics
from trade_view.comtrade.db.database import Base, get_db
from trade_view.comtrade.db.models import Availability, CollectionTask, DataFile


@pytest.fixture
def query(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/collector.db")
    Base.metadata.create_all(engine)

    def publish(db, reporter, period, cells, classification="H6"):
        dataset_code = f"{reporter}-{period}-{classification}"
        release = Availability(dataset_code=dataset_code, reporter_code=reporter, reporter_desc=str(reporter),
                               period=period, classification_code=classification, total_records=len(cells) or 20)
        db.add(release)
        if not cells:  # Known catalogue, but collection has not completed.
            return
        task = CollectionTask(task_key=dataset_code, reporter_code=reporter, period=period,
                              availability_dataset_code=dataset_code, classification_code=classification,
                              status="completed", expected_records=len(cells), returned_records=len(cells))
        db.add(task)
        db.flush()
        path = tmp_path / f"{task.id}.parquet"
        pq.write_table(pa.Table.from_pylist([dict(cmdCode="010121", flowCode=flow, partnerCode=pc,
            primaryValue=amount, partnerDesc=f"P{pc}") for pc, flow, amount in cells]), path)
        task.file_path = str(path.with_suffix(".json"))
        db.add(DataFile(task_id=task.id, file_type="parquet", path=str(path), records=len(cells),
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest(), complete=True))

    with Session(engine) as db:
        publish(db, 842, "202401", [(0, "M", 120), (156, "M", 50), (392, "M", 0), (490, "M", 2), (899, "M", 8), (0, "X", 31)])
        publish(db, 842, "202402", [(0, "M", 80), (156, "M", None), (0, "X", 29)])
        publish(db, 124, "202401", [(0, "M", 60), (156, "M", 10)])
        publish(db, 124, "202402", [])
        publish(db, 97, "202401", [(0, "M", 999999)])
        publish(db, 842, "202401", [(0, "M", 888888)], classification="H5")
        for code in (200, 251, 280, 757):
            publish(db, code, "199001", [(0, "M", 120), (code, "M", 75)], classification="H0")
        db.commit()

    app = FastAPI()
    app.include_router(statistics.router, prefix="/api/v1/comtrade")

    def dep():
        with Session(engine) as db:
            yield db
    app.dependency_overrides[get_db] = dep
    with TestClient(app) as client:
        def get(**opts):
            return client.get("/api/v1/comtrade/statistics", params={
                "hs_code": "010121", "hs_version": "H6", "period_from": "202401", "period_to": "202402", **opts})
        yield get
    engine.dispose()


def test_period_groups_separate_world_members_editions_and_partial_samples(query):
    res = query().json()
    first, second = res["items"]
    assert res["coverage"]["reporter_codes"] == [124,842]
    assert res["coverage"]["excluded_reporter_codes"] == [97]
    assert (first["value_usd"], first["observed_reporter_months"]) == (180,2)
    assert {r["partner_code"] for r in first["evidence_sample"]} == {0}
    assert first["evidence_sample"][0]["file_id"] > 0
    assert (second["status"], second["value_usd"], second["observed_value_usd"]) == ("partial", None, 80)
    assert res["coverage"]["verified_reporter_months"] == 3


def test_months_missing_from_directory_or_products_return_unknown(query):
    data = query(reporter_code=842, period_to="202403", partner_code=156).json()
    assert data["coverage"]["missing_catalog_reporter_months"] == 1
    jan, feb, mar = data["items"]
    assert jan["value_usd"] == 50
    assert [feb["verified_reporter_months"], mar["verified_reporter_months"]] == [1,0]
    assert all(row["observed_value_usd"] is None for row in (feb,mar))
    blank = query(reporter_code=156).json()
    assert blank["coverage"]["expected_reporter_months"] == 2
    assert all(row["status"] == "unavailable" for row in blank["items"])
    assert query(hs_code="010120").json()["items"][0]["value_usd"] is None


def test_partner_groups_keep_true_zero_without_adding_world(query):
    data = query(reporter_code=842, period_to="202401", group_by="partner").json()
    assert [(v["key"],v["value_usd"]) for v in data["items"]] == [(156,50),(392,0)]
    assert data["coverage"]["excluded_partner_codes_seen"] == [490,899]
    world, = query(reporter_code=842, period_to="202401", group_by="partner", partner_code=0).json()["items"]
    assert world["value_usd"] == 120 and world["key"] == 0


@pytest.mark.parametrize("code", [200,251,280,757])
def test_customs_and_historical_areas_keep_original_codes(query, code):
    result = query(hs_version="H0", reporter_code=code, partner_code=code, period_from="199001", period_to="199001",
                   group_by="partner").json()
    assert result["coverage"]["reporter_codes"] == [code]
    assert result["items"][0]["key"] == code and result["items"][0]["value_usd"] == 75


def test_exports_and_reporter_pagination(query):
    res = query(group_by="reporter",flow_code="X",page_size=1).json()
    assert res["total"] == 2 and len(res["items"]) == 1
    assert res["items"][0]["value_usd"] == 60
    assert query(group_by="reporter",flow_code="X",page_size=1,page=2).json()["items"][0]["observed_value_usd"] is None
    assert query(group_by="reporter",page=100).json()["items"] == []


@pytest.mark.parametrize("invalid", [
    {"period_from":"202403"}, {"period_from":"202101"}, {"period_to":"202413"}, {"hs_code":"212"},
    {"hs_code":"85%"}, {"hs_version":"HS"}, {"flow_code":"RX"}, {"partner_code":899}, {"reporter_code":97}, {"group_by":"hs"}, {"page_size":201},
])
def test_invalid_statistics_inputs(query, invalid):
    assert query(**invalid).status_code == 422



def test_external_collector_does_not_read_a_local_or_unconfigured_database():
    app = FastAPI()
    app.state.comtrade_external = True
    app.include_router(statistics.router, prefix="/api/v1/comtrade")
    with TestClient(app) as client:
        response = client.get("/api/v1/comtrade/statistics", params={
            "hs_code":"010121", "hs_version":"H6", "period_from":"202401", "period_to":"202401"})
        assert response.status_code == 409
