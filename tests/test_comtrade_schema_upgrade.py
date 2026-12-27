import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.migrations import initialize_database
from trade_view.comtrade.db.models import Availability, CollectionTask, DataFile, Setting
from trade_view.comtrade.services.availability import sync_monthly_hs
from trade_view.comtrade.services.comtrade_client import ComtradeClient, ComtradeAPIError


def _task(key, **fields):
    return CollectionTask(task_key=key, reporter_code=694, period="201602",
                          **{"classification_code": "H3", "availability_dataset_code": "SL201602", **fields})


def test_existing_database_upgrades_without_fetching_or_losing_valid_files(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'collector.db'}")
    Base.metadata.create_all(engine)
    old_path = tmp_path / "original.json"
    old_path.write_text('{"count":0,"data":[]}')
    with Session(engine) as db:
        db.add(Setting(key="comtrade_api_key_enc", value="existing-key-ciphertext"))
        db.add(Availability(dataset_code="SL201602", reporter_code=694, period="201602",
                            classification_code="H3", total_records=875, raw_json=json.dumps(
                                {"classificationCode": "H3", "classificationSearchCode": "HS"})))
        db.add(Availability(dataset_code="fallback", reporter_code=840, period="202412",
                            classification_code="H6", total_records=50, raw_json="bad legacy json"))
        broken = _task("root", expected_records=0, attempts=4, status="split", returned_records=0)
        fixed = _task("694|201602|HS|SL201602|*|*|*", classification_code="HS",
                      expected_records=875, status="completed", attempts=2,
                      returned_records=875, file_path="fixed.json")
        capped = _task("standalone-capped", status="needs_split", flow_code="X",
                       returned_records=50000, attempts=4)
        retry = _task("retry", status="retry", flow_code="RX", attempts=2)
        interrupted = _task("running", status="running", attempts=5)
        exhausted = _task("retry-exhausted", status="retry", attempts=5)
        legitimate_empty = _task("filtered-empty", status="completed", classification_code="HS", flow_code="RM")
        unknown_empty = _task("unknown-empty", status="completed", classification_code="HS",
                              availability_dataset_code=None, expected_records=0)
        db.add_all([broken, fixed, capped, retry, interrupted, exhausted, legitimate_empty, unknown_empty])
        db.flush()
        child = _task("wrong-zero", parent_id=broken.id, flow_code="X", status="completed",
                      attempts=3, returned_records=0, file_path=str(old_path))
        db.add(child)
        db.flush()
        for task, records, file_type, path in (
                (child, 0, "json", str(old_path)), (fixed, 0, "json", str(old_path)),
                (fixed, 875, "json", "old.json"), (fixed, 875, "parquet", "old.parquet"),
                (fixed, 875, "json", "fixed.json"), (fixed, 875, "parquet", "fixed.parquet"),
                (legitimate_empty, 0, "json", "empty.json")):
            db.add(DataFile(task_id=task.id, complete=True, records=records,
                            file_type=file_type, path=path, sha256="abc"))
        db.commit()
    # Physically reproduce the previous SQLite schema; create_all does not
    # add missing columns when reopening an existing database.
    with engine.begin() as conn:
        for table, columns in (("availability", ["api_classification"]),
                               ("collection_tasks", ["api_classification", "breakdown_mode", "retry_at", "lease_token"])):
            for column in columns:
                conn.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {column}")

    initialize_database(engine, 5)
    with Session(engine) as db:
        tasks = {t.task_key: t for t in db.scalars(select(CollectionTask))}
        root = tasks["root"]
        assert (root.status, root.attempts, root.expected_records) == ("pending", 0, 875)
        assert (root.classification_code, root.api_classification, root.breakdown_mode) == ("H3", "HS", "classic")
        assert tasks["wrong-zero"].status == "superseded"
        assert tasks["wrong-zero"].file_path is None
        assert (tasks["retry"].status, tasks["retry"].attempts) == ("retry", 2)
        assert tasks["running"].status == tasks["retry-exhausted"].status == "failed"
        assert tasks["unknown-empty"].status == "pending"
        assert tasks["filtered-empty"].status == "empty"
        assert tasks["standalone-capped"].status == "pending"
        repaired = tasks["694|201602|H3|SL201602|*|*|*"]
        assert (repaired.status, repaired.returned_records, repaired.file_path) == ("completed", 875, "fixed.json")
        assert [(f.records, f.complete) for f in db.scalars(select(DataFile).order_by(DataFile.id))] == [
            (0, False), (0, False), (875, False), (875, False), (875, True), (875, True), (0, False),
        ]
        assert [(a.classification_code, a.api_classification) for a in db.scalars(
            select(Availability).order_by(Availability.id))] == [("H3", "HS"), ("H6", "HS")]
        assert db.get(Setting, "comtrade_api_key_enc").value == "existing-key-ciphertext"
        root.status, root.attempts = "failed", 5
        db.commit()
    initialize_database(engine, 5)
    with Session(engine) as db:
        root = db.scalar(select(CollectionTask).where(CollectionTask.task_key == "root"))
        assert (root.status, root.attempts) == ("failed", 5)
    assert old_path.read_text() == '{"count":0,"data":[]}'


def test_directory_sync_deduplicates_batches_and_rolls_back_cancellation(monkeypatch):
    engine = create_engine("sqlite://")
    initialize_database(engine, 5)
    rows = [{"datasetCode": str(i), "reporterCode": i, "period": "201602",
             "classificationCode": "H3", "classificationSearchCode": "HS",
             "totalRecords": 875} for i in range(525)]
    monkeypatch.setattr(ComtradeClient, "get_availability", lambda *_: {"data": rows})
    with Session(engine) as db:
        def cancel(done, total):
            if done == 500:
                raise RuntimeError("cancelled")
        with pytest.raises(RuntimeError, match="cancelled"):
            sync_monthly_hs(db, progress=cancel)
        assert db.scalar(select(Availability.id).limit(1)) is None
        rows.extend([{**rows[0], "totalRecords": 876}, {"period": "209913"}])
        first = sync_monthly_hs(db)
        assert (first["inserted"], first["updated"], first["skipped"]) == (525, 0, 2)
        row = db.scalar(select(Availability).where(Availability.dataset_code == "0"))
        assert (row.total_records, row.classification_code, row.api_classification) == (876, "H3", "HS")
        again = sync_monthly_hs(db)
        assert (again["inserted"], again["updated"]) == (0, 525)
        monkeypatch.setattr(ComtradeClient, "get_availability", lambda *_: {"count": 27510, "data": rows[:1]})
        with pytest.raises(ComtradeAPIError, match="27510"):
            sync_monthly_hs(db)
        monkeypatch.setattr(ComtradeClient, "get_availability", lambda *_: {"data": rows})
        rows.clear()
        with pytest.raises(ComtradeAPIError):
            sync_monthly_hs(db)
        assert db.get(Availability, row.id).total_records == 876


def test_republished_directory_requeues_root_and_fences_old_leaf_request(monkeypatch):
    engine = create_engine("sqlite://")
    initialize_database(engine, 5)
    row = {"datasetCode": "SL201602", "reporterCode": 694, "period": "201602", "classificationCode": "H3",
           "classificationSearchCode": "HS", "totalRecords": 875, "lastReleased": "2026-01-01"}
    monkeypatch.setattr(ComtradeClient, "get_availability", lambda *_: {"data": [row]})
    with Session(engine) as db:
        sync_monthly_hs(db)
        root = _task("root", expected_records=875, returned_records=875, status="completed")
        db.add(root)
        db.flush()
        child = _task("child", parent_id=root.id, flow_code="X", status="running", lease_token="old-claim")
        db.add(child)
        db.flush()
        file = DataFile(task_id=child.id, file_type="parquet", path="retained.parquet",
                        records=184, complete=True, sha256="abc")
        db.add(file)
        db.commit()
        assert sync_monthly_hs(db)["changed_datasets"] == 0
        assert (root.status, child.lease_token, file.complete) == ("completed", "old-claim", True)
        row["totalRecords"] = 877
        assert sync_monthly_hs(db)["changed_datasets"] == 1
        assert (root.expected_records, root.returned_records, root.status) == (877, 0, "pending")
        assert (child.status, child.lease_token, file.complete) == ("superseded", None, False)
        child.status, child.lease_token = "running", "new-claim"
        db.commit()
        assert sync_monthly_hs(db)["changed_datasets"] == 0
        assert child.lease_token == "new-claim"
        row["lastReleased"] = "2026-01-03"
        assert sync_monthly_hs(db)["changed_datasets"] == 1
        assert child.lease_token is None
