import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trade_view.comtrade.api.continuous import _coverage
from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.models import Availability, CollectionTask
from trade_view.server.routes import comtrade_external_sync

PREFIX = "/api/v1/comtrade"


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def catalog(code, country, month, rows):
    return Availability(dataset_code=code, reporter_code=country, period=month,
                        classification_code="H3", total_records=rows)


def task(dataset, key, rows, **options):
    return CollectionTask(
        task_key=key, availability_dataset_code=dataset.dataset_code,
        reporter_code=dataset.reporter_code, period=dataset.period, classification_code="H3",
        returned_records=rows, expected_records=dataset.total_records,
        status=options.pop("status", "completed"), **options,
    )


def test_coverage_counts_datasets_once_across_repeated_roots_and_split_files(db):
    original = catalog("historic", 694, "201602", 875)
    newest = catalog("new", 694, "202412", 42)
    db.add_all([original, newest])
    root = task(original, "split-root", 875)
    db.add(root)
    db.flush()
    db.add_all([
        task(original, "duplicate-root", 875),
        task(original, "outdated-root", 900),
        task(original, "export", 184, parent_id=root.id, flow_code="X"),
        task(original, "import", 691, parent_id=root.id, flow_code="M"),
        task(newest, "new-root", 42),
    ])
    assert _coverage(db) == {
        "catalog_datasets": 2, "catalog_reporters": 1, "catalog_latest_period": "202412",
        "completed_datasets": 2, "covered_reporters": 1, "completed_records": 917,
        "earliest_period": "201602", "latest_period": "202412",
    }


def test_coverage_requires_unfiltered_root_with_current_catalogue_total(db):
    partial = catalog("new-count", 156, "202412", 10)
    empty = catalog("true-empty", 36, "201001", 0)
    removed = catalog("absent-release", 392, "202408", 1)
    db.add_all([partial, empty])
    db.add_all([
        task(partial, "formerly-completed", 9), task(partial, "too-many", 11),
        task(partial, "false-empty", 0, status="empty"), task(partial, "unfinished", 10, status="pending"),
        task(partial, "flow", 10, flow_code="X"), task(partial, "partner", 10, partner_code="0"),
        task(partial, "commodity", 10, cmd_code="TOTAL"), task(partial, "child-only", 10, parent_id=99),
        task(empty, "confirmed-empty", 0, status="empty"), task(removed, "orphan", 1),
    ])
    assert _coverage(db) == {
        "catalog_datasets": 2, "catalog_reporters": 2, "catalog_latest_period": "202412",
        "completed_datasets": 1, "covered_reporters": 0, "completed_records": 0,
        "earliest_period": None, "latest_period": None,
    }


@pytest.fixture
def external_client(monkeypatch):
    app = FastAPI()
    app.include_router(comtrade_external_sync.router, prefix=PREFIX)
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_URL", "http://collector.test/")
    real_client = httpx.AsyncClient

    def create(upstream):
        monkeypatch.setattr(comtrade_external_sync.httpx, "AsyncClient", lambda **kwargs: real_client(
            **kwargs, transport=httpx.MockTransport(upstream)))
        return TestClient(app)

    return create


@pytest.mark.parametrize(("method", "operation"), [("GET", "status"), ("POST", "start"), ("POST", "pause")])
def test_external_controls_return_only_public_summary(external_client, method, operation):
    seen = []
    enabled = operation != "pause"
    public = {"enabled": enabled, "phase": "syncing" if enabled else "paused",
              "catalog_reporters": 2, "completed_records": 875, "api_key_configured": True,
              "api_key_state": "saved", "api_key_reveal_supported": True}
    secret = "private-fixture-value"

    def upstream(request):
        seen.append((request.method, str(request.url)))
        assert "x-api-key" not in request.headers
        if method == "POST":
            assert json.loads(request.content) == {}
        return httpx.Response(200, json={
            **public, "collector_mode": "embedded", "api_key": secret,
            "private_plugin": {"settings": {"token": secret}}, "environment": secret,
        })

    with external_client(upstream) as client:
        options = {"json": {"extra": secret}} if method == "POST" else {}
        response = client.request(method, f"{PREFIX}/sync/{operation}", headers={"X-API-Key": secret}, **options)
    assert seen == [(method, f"http://collector.test/api/sync/{operation}")]
    assert response.status_code == 200
    assert response.json() == {**public, "collector_mode": "external", "supported": True}


@pytest.mark.parametrize("unsupported", [404, 405, 501])
def test_legacy_external_collector_exposes_only_key_status_and_rejects_controls(external_client, unsupported):
    seen = []

    def upstream(request):
        seen.append((request.method, request.url.path))
        if request.url.path == "/api/settings":
            return httpx.Response(200, json={"api_key_configured": True, "api_key": "legacy-private-fixture",
                                            "private_field": "legacy-private-fixture"})
        if request.url.path in ("/api/sync/status", "/api/sync/start", "/api/sync/pause"):
            return httpx.Response(unsupported)
        pytest.fail(f"attempted to control legacy queue via {request.url.path}")

    with external_client(upstream) as client:
        status = client.get(f"{PREFIX}/sync/status")
        assert status.status_code == 200
        assert status.json() == {
            "supported": False, "collector_mode": "external", "phase": "unsupported", "enabled": False,
            "api_key_configured": True, "api_key_state": "saved", "api_key_reveal_supported": False,
        }
        for operation in ("start", "pause"):
            response = client.post(f"{PREFIX}/sync/{operation}", json={})
            assert response.status_code == 409
    assert seen == [("GET", "/api/sync/status"), ("GET", "/api/settings"),
                    ("POST", "/api/sync/start"), ("POST", "/api/sync/pause")]
