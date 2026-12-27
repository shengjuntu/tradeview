import queue

from fastapi.testclient import TestClient

from test_trade_research import client
from trade_view.server.app import create_app
from trade_view.server.routes.trade_needs import API, STATUS_PREFIX, TradeNeedsWorker
from trade_view.trade_needs import TradeNeedSync

ADMIN = {"X-API-Key": "admin-only"}
READER = {"X-API-Key": "research-reader"}
NEED_ID = "a" * 64


class SampleSync:
    enabled = True

    def __init__(self):
        self.run_calls = queue.Queue()
        self.record = {
            "contract_version": 1, "need_id": NEED_ID, "active": True, "state": "pending_import",
            "reason": "待导入本月指定口径的海关原表。", "checked_at": "2025-06-20T00:00:00+00:00",
            "query": {"source": "gacc", "flow_code": "X", "metric": "trade_value", "reporter_code": 156,
                      "partner_code": 502, "classification_code": "CNHS2025", "cmd_code": "01012100",
                      "currency": "CNY", "period": "202505"},
            "dataset_code": None, "task_id": None,
        }

    def run_once(self, force=False, *, stop=None):
        self.run_calls.put(force)

    def status(self):
        return {
            "enabled": self.enabled, "queue_enabled": False, "cursor": 4, "last_success": None,
            "last_error": None, "counts": {"pending_import": 1},
        }

    def get(self, need_id):
        return self.record if need_id == NEED_ID else None

    def list(self, limit=50, offset=0, active=None, state=None):
        if active is False or state not in (None, self.record["state"]):
            return []
        return [self.record][offset:offset + limit]


def test_only_exact_status_is_available_to_read_key(client):
    http, _ = client
    sync = SampleSync()
    http.app.state.trade_needs_worker.sync = sync
    detail = http.get(STATUS_PREFIX + NEED_ID, headers=READER)
    assert detail.status_code == 200
    assert detail.json() == sync.record
    assert detail.headers["Cache-Control"] == "no-store, private"
    assert http.get(STATUS_PREFIX + "b" * 64, headers=READER).status_code == 404
    assert http.get(STATUS_PREFIX + NEED_ID).status_code == 401
    assert http.get(STATUS_PREFIX + "invalid", headers=READER).status_code == 401
    assert http.get(API, headers=READER).status_code == 401
    assert http.post(API + "/run", headers=READER).status_code == 401
    overview = http.get(API, headers=ADMIN).json()["data"]
    assert overview["items"] == [sync.record] and overview["sync"]["cursor"] == 4
    assert http.get(API, params={"state": "queued"}, headers=ADMIN).json()["data"]["items"] == []
    page = http.get("/trade-needs/?need=" + NEED_ID)
    assert page.status_code == 200 and "贸易观测需求" in page.text and API in page.text
    assert "/trade-needs/" in http.get("/console").text


def test_worker_kick_starts_one_pass_and_checks_origin(client):
    http, _ = client
    sync = SampleSync()
    worker = TradeNeedsWorker(sync, interval=30)
    http.app.state.trade_needs_worker = worker
    assert http.post(API + "/run", headers=ADMIN).status_code == 409
    worker.start()
    try:
        assert sync.run_calls.get(timeout=2) is False
        other = {**ADMIN, "Origin": "https://other.example"}
        assert http.post(API + "/run", headers=other).status_code == 403
        same = {**ADMIN, "Origin": "http://testserver"}
        assert http.post(API + "/run", headers=same).status_code == 202
        assert sync.run_calls.get(timeout=2) is True
        assert http.get(API, headers=ADMIN).json()["data"]["worker_running"]
    finally:
        worker.stop()
    assert not worker.running
    assert not worker.wake()

def test_application_lifespan_starts_and_stops_configured_polling(tmp_path, monkeypatch):
    checks = queue.Queue()

    def probe(self, force=False, *, stop=None):
        checks.put((force, stop))

    monkeypatch.setenv("TRADE_VIEW_TRADE_NEEDS_ENABLED", "1")
    monkeypatch.setenv("TRADE_VIEW_TRADE_NEEDS_QUEUE", "0")
    monkeypatch.setenv("TRADE_VIEW_API_KEY", ADMIN["X-API-Key"])
    monkeypatch.delenv("TRADE_VIEW_COMTRADE_URL", raising=False)
    monkeypatch.setattr(TradeNeedSync, "run_once", probe)
    config = tmp_path / "settings.yaml"
    config.write_text(f"paths:\n  data_dir: {tmp_path}/data\n  outputs_dir: {tmp_path}/out\n")
    app = create_app(str(config))
    worker = app.state.trade_needs_worker
    assert not worker.running
    with TestClient(app) as http:
        initial, should_stop = checks.get(timeout=2)
        assert not initial and not should_stop()
        assert http.get(API, headers=ADMIN).json()["data"]["worker_running"]
    assert should_stop()
    assert not worker.running
    assert worker._thread is not None and not worker._thread.is_alive()
