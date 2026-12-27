"""Reproduce the reported 694/201602 totals over local HTTP, SQLite and Parquet."""
import gzip
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import connect
from urllib.parse import parse_qs

import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.services.worker import worker
from trade_view.server.app import create_app


API = "/api/v1/comtrade"
# Generated rows and amounts are synthetic. Only the observed dataset and flow
# counts, reporting country, period and H3-to-HS URL behaviour are reproduced.
COMMODITIES = (
    "TOTAL", "01", "0101", "010110", "010190", "010210", "010290",
    "010310", "010391", "010392", "010410", "010420", "010511",
    "010512", "010519", "010594", "010599", "010611", "010612",
    "010619", "010620", "010631", "010632", "010639", "010690",
)
AVAILABILITY = {
    "datasetCode": "C-M-H3-694-201602", "reporterCode": 694, "reporterISO": "SLE",
    "reporterDesc": "Sierra Leone", "period": 201602, "classificationCode": "H3",
    "classificationSearchCode": "HS", "totalRecords": 875,
}


def trade_rows():
    rows = []
    for flow, count in (("X", 184), ("M", 691)):
        for index in range(count):
            code = COMMODITIES[index % len(COMMODITIES)]
            rows.append({
                "period": 201602, "reporterCode": 694, "reporterDesc": "Sierra Leone",
                "partnerCode": index // len(COMMODITIES), "classificationCode": "H3",
                "flowCode": flow, "cmdCode": code, "aggrLevel": 0 if code == "TOTAL" else len(code),
                "primaryValue": len(rows) + 1,
            })
    return rows


@dataclass
class SourceState:
    calls: list = field(default_factory=list)
    classic_records: int = 875


@pytest.fixture
def upstream(monkeypatch):
    rows = trade_rows()
    state = SourceState()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path, _, query = self.path.partition("?")
            params = {k: v[0] for k, v in parse_qs(query).items()}
            state.calls.append((path, params))
            if path == "/public/v1/getDA/C/M/HS":
                data = [AVAILABILITY]
            elif path.startswith("/data/v1/get/C/M/"):
                if self.headers.get("Ocp-Apim-Subscription-Key") != "local-fixture-key":
                    self.send_error(403)
                    return
                data = []
                if path.endswith("/HS") and params.get("reporterCode") == "694" and params.get("period") == "201602":
                    data = rows if params.get("breakdownMode") == "plus" else rows[:state.classic_records]
                    for field in ("flowCode", "partnerCode"):
                        if field in params:
                            accepted = params[field].split(",")
                            data = [item for item in data if str(item[field]) in accepted]
                    if "cmdCode" in params:
                        codes = set(params["cmdCode"].split(","))
                        data = [item for item in data if item["cmdCode"] in codes or f'AG{item["aggrLevel"]}' in codes]
                    data = data[:int(params["maxRecords"])]
            else:
                self.send_error(404)
                return
            body = gzip.compress(json.dumps({"count": len(data), "data": data}).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setattr(settings, "comtrade_base_url", f"http://127.0.0.1:{server.server_port}")
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def install(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    comtrade_dir = data_dir / "comtrade"
    reference = comtrade_dir / "reference" / "H3.json"
    reference.parent.mkdir(parents=True)
    reference.write_text(json.dumps({
        "classCode": "H3", "more": False,
        "results": [{"id": code, "text": "Local test commodity"} for code in COMMODITIES],
    }), encoding="utf-8")
    config = tmp_path / "settings.yaml"
    config.write_text(f'paths:\n  data_dir: {data_dir}\n  outputs_dir: {tmp_path / "outputs"}\n', encoding="utf-8")
    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    monkeypatch.delenv("TRADE_VIEW_COMTRADE_URL", raising=False)
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_DATA_DIR", str(comtrade_dir))
    monkeypatch.setattr(settings, "database_url", "")
    monkeypatch.setattr(settings, "app_secret_key", "fixture-encryption-secret")
    return config, comtrade_dir


def get_json(response):
    assert response.is_success, response.text
    return response.json()


def start_and_wait(client):
    assert get_json(client.post(API + "/tasks/start"))["started"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        tasks = get_json(client.get(API + "/tasks", params={"page_size": 500}))["items"]
        root = next(item for item in tasks if item["parent_id"] is None)
        if root["status"] in ("completed", "failed"):
            assert root["status"] == "completed" and root["complete"], tasks
            return root
        assert worker.running, get_json(client.get(API + "/dashboard"))
        # Wake the actual queue between tasks to keep this rate-unlimited fixture fast.
        worker.wake()
        time.sleep(0.025)
    pytest.fail(f"Queue failed to finish within deadline: {tasks!r}")


def check_files_and_rows(client):
    files = get_json(client.get(API + "/files"))
    complete = [file for file in files if file["complete"]]
    counts = {"json": 0, "parquet": 0}
    expected_values = set(range(1, 876))
    stored_values = []
    for file in complete:
        path = Path(file["path"])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == file["sha256"]
        if file["file_type"] == "json":
            payload = json.loads(path.read_text("utf-8"))
            count = len(payload["data"])
            assert payload["count"] == count > 0
        else:
            table = pq.ParquetFile(path).read(columns=["primaryValue"])
            count = table.num_rows
            stored_values.extend(table.column("primaryValue").to_pylist())
        assert count == file["records"]
        counts[file["file_type"]] += count
    assert counts == {"json": 875, "parquet": 875}
    assert set(stored_values) == expected_values
    assert get_json(client.get(API + "/observations", params={"reporter_code": 694}))["total"] == 875
    exports = get_json(client.get(API + "/observations", params={"reporter_code": 694, "flow_code": "X"}))
    assert exports["total"] == 184
    assert get_json(client.get(API + "/dashboard"))["completed_records"] == 875


@pytest.mark.parametrize(("cap", "classic_records"), [
    (50000, 875), (50000, 874), (250, 874),
], ids=["one-request", "classic-missing-row", "flow-and-commodity-partitions"])
def test_sync_generate_collect_and_reconcile(install, upstream, monkeypatch, cap, classic_records):
    config, _ = install
    upstream.classic_records = classic_records
    monkeypatch.setattr(settings, "comtrade_max_records", cap)
    with TestClient(create_app(str(config))) as client:
        get_json(client.post(API + "/settings/api-key", json={"api_key": "local-fixture-key"}))
        job_path = API + "/metadata/availability/sync/jobs"
        result = client.post(job_path)
        assert result.status_code == 202, result.text
        deadline = time.monotonic() + 10
        while True:
            job = get_json(client.get(job_path))["job"]
            if job and job.get("result") and job["result"].get("inserted") == 1:
                break
            assert time.monotonic() < deadline, job
            time.sleep(0.025)
        available, = get_json(client.get(API + "/availability"))["items"]
        assert available["classification_code"] == "H3" and available["api_classification"] == "HS"
        assert available["total_records"] == len(trade_rows())
        assert get_json(client.post(API + "/tasks/generate", json={}))["created"] == 1
        root = start_and_wait(client)
        assert root["returned_records"] == root["expected_records"] == available["total_records"]
        check_files_and_rows(client)
        assert get_json(client.post(API + "/tasks/generate", json={}))["created"] == 0
    assert all(path.endswith("/HS") for path, _ in upstream.calls)
    fetches = [params for path, params in upstream.calls if path.startswith("/data/")]
    assert fetches and all(int(params["maxRecords"]) == cap for params in fetches)
    if cap < 875:
        assert any(params.get("flowCode") == "X" for params in fetches)
        assert any(params.get("flowCode") == "M" and "cmdCode" in params for params in fetches)
        assert all(params["breakdownMode"] == "plus" for params in fetches if "flowCode" in params)
    else:
        expected_modes = ["classic", "plus"] if classic_records < 875 else ["classic"]
        assert [params["breakdownMode"] for params in fetches] == expected_modes


def test_preexisting_false_completed_task_recovers_without_resync(install, upstream):
    config, data_dir = install
    empty = data_dir / "raw" / "un_comtrade" / "2016" / "201602" / "reporter_694" / "old.json"
    empty.parent.mkdir(parents=True)
    empty.write_text('{"count": 0, "data": []}', encoding="utf-8")
    stamp = "2026-11-30 01:00:00"
    # Minimal tables using the pre-upgrade columns. No new ORM defaults or
    # migrated metadata must be needed for the first startup.
    with connect(data_dir / "collector.db") as db:
        db.executescript("""
            CREATE TABLE availability (id INTEGER PRIMARY KEY, dataset_code TEXT UNIQUE,
                reporter_code INTEGER, reporter_iso TEXT, reporter_desc TEXT, period TEXT,
                classification_code TEXT, total_records INTEGER, first_released TEXT,
                last_released TEXT, raw_json TEXT, synced_at DATETIME);
            CREATE TABLE collection_tasks (id INTEGER PRIMARY KEY, task_key TEXT UNIQUE,
                parent_id INTEGER, reporter_code INTEGER, reporter_desc TEXT, availability_dataset_code TEXT,
                period TEXT, classification_code TEXT, flow_code TEXT, partner_code TEXT, cmd_code TEXT,
                expected_records INTEGER, returned_records INTEGER, status TEXT, priority INTEGER,
                attempts INTEGER, file_path TEXT, last_error TEXT, created_at DATETIME,
                updated_at DATETIME, completed_at DATETIME);
            CREATE TABLE data_files (id INTEGER PRIMARY KEY, task_id INTEGER, file_type TEXT,
                path TEXT, sha256 TEXT, records INTEGER, complete BOOLEAN, created_at DATETIME);
        """)
        dataset = AVAILABILITY["datasetCode"]
        db.execute("INSERT INTO availability VALUES (1,?,694,'SLE','Sierra Leone','201602','H3',875,NULL,NULL,?,?)",
                   (dataset, json.dumps(AVAILABILITY), stamp))
        db.execute("""INSERT INTO collection_tasks VALUES (1,?,NULL,694,'Sierra Leone',?,'201602','H3',
                    NULL,NULL,NULL,875,0,'completed',50,1,?,NULL,?,?,?)""",
                   (f"694|201602|H3|{dataset}|*|*|*", dataset, str(empty), stamp, stamp, stamp))
        db.execute("INSERT INTO data_files VALUES (1,1,'json',?,?,0,1,?)",
                   (str(empty), hashlib.sha256(empty.read_bytes()).hexdigest(), stamp))

    for run in range(2):
        with TestClient(create_app(str(config))) as client:
            if run == 0:
                get_json(client.post(API + "/settings/api-key", json={"api_key": "local-fixture-key"}))
                previously_complete = [f for f in get_json(client.get(API + "/files")) if f["complete"]]
                assert not previously_complete
                root = start_and_wait(client)
                assert root["id"] == 1 and root["returned_records"] == 875
            check_files_and_rows(client)
    assert [path for path, _ in upstream.calls] == ["/data/v1/get/C/M/HS"]
