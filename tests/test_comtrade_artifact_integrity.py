import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.models import CollectionTask, DataFile
from trade_view.comtrade.services import storage
from trade_view.comtrade.services.observations import query_observations, query_observed_codes


@pytest.fixture()
def small_task(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    return SimpleNamespace(id=1, period="201602", reporter_code=694)


def test_matched_artifacts_preserve_fields_and_nullable_integers(small_task):
    rows = [{"cmdCode": "010111"}, {"cmdCode": "010120", "quantity": 2**53 + 7}]
    payload = {"count": 2, "data": rows}
    first = storage.save_result(small_task, payload)
    second = storage.save_result(small_task, payload)
    assert first["json_path"] != second["json_path"]
    assert json.loads(Path(first["json_path"]).read_bytes()) == payload
    with pq.ParquetFile(first["parquet_path"]) as file:
        assert file.metadata.num_rows == first["records"] == payload["count"]
        assert file.read().to_pylist() == [dict(rows[0], quantity=None), rows[1]]
    for path, digest in (("json_path", "sha256"), ("parquet_path", "parquet_sha256")):
        assert hashlib.sha256(Path(first[path]).read_bytes()).hexdigest() == first[digest]
    storage.discard_result(first)
    assert not Path(first["json_path"]).exists() and not Path(first["parquet_path"]).exists()
    assert Path(second["json_path"]).is_file() and Path(second["parquet_path"]).is_file()


@pytest.mark.parametrize("payload", [
    {"count": 0, "data": []}, {"count": 2, "data": [{"cmdCode": "TOTAL"}]},
    {"count": 1, "data": [None]}, {"count": 1, "data": [{"primaryValue": float("nan")}]},
])
def test_empty_or_invalid_responses_never_publish_files(small_task, tmp_path, payload):
    with pytest.raises(ValueError):
        storage.save_result(small_task, payload)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_failed_parquet_publish_removes_staged_and_new_raw_artifacts(small_task, tmp_path, monkeypatch):
    payload = {"count": 1, "data": [{"cmdCode": "TOTAL"}]}
    previous = storage.save_result(small_task, payload)
    original_replace = storage.os.replace

    def fail_publishing_second_file(src, dst):
        if dst.suffix == ".parquet":
            raise OSError("disk full")
        return original_replace(src, dst)

    monkeypatch.setattr(storage.os, "replace", fail_publishing_second_file)
    with pytest.raises(OSError, match="disk full"):
        storage.save_result(small_task, payload)
    assert {p for p in tmp_path.rglob("*") if p.is_file()} == {
        Path(previous["json_path"]), Path(previous["parquet_path"]),
    }


def test_browse_exact_code_from_verified_partitions_and_skip_old_files(small_task):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        common = dict(reporter_code=694, period="201602", classification_code="H3")
        root = CollectionTask(**common, task_key="root", returned_records=4, status="completed")
        db.add(root)
        db.flush()

        def register(key, selector, rows, status="completed"):
            task = CollectionTask(**common, task_key=key, parent_id=root.id, cmd_code=selector,
                                  returned_records=len(rows), status=status)
            db.add(task)
            db.flush()
            result = storage.save_result(task, {"count": len(rows), "data": rows})
            task.file_path = result["json_path"]
            db.add(DataFile(task_id=task.id, file_type="parquet", complete=True, records=len(rows),
                            path=result["parquet_path"], sha256=result["parquet_sha256"]))
            return task

        csv = register("csv", "0101,0102", [{"cmdCode": "0101"}, {"cmdCode": "0102"}])
        register("ag", "AG6", [{"cmdCode": "010121"}, {"primaryValue": 12}])
        register("failed", "010121", [{"cmdCode": "010121"}], status="failed")
        stale = storage.save_result(csv, {"count": 2, "data": [{"cmdCode": "0101", "primaryValue": 4}]*2})
        db.add(DataFile(task_id=csv.id, file_type="parquet", complete=True, records=2,
                        path=stale["parquet_path"], sha256=stale["parquet_sha256"]))
        db.commit()
        for code in ("0101", "0102", "010121"):
            result = query_observations(db, {"cmd_code": code}, 1, 20)
            assert result["total"] == 1
            assert result["items"][0]["cmd_code"] == code
            assert result["coverage"]["missing_files"] == 0
        codes = query_observed_codes(db, {}, None, 1, 20)
        assert [item["cmd_code"] for item in codes["items"]] == ["0101", "010121", "0102"]
        assert query_observations(db, {}, 1, 20)["total"] == 4
    engine.dispose()


def test_legacy_registered_count_verified_against_parquet_footer(small_task):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        task = CollectionTask(task_key="legacy", reporter_code=694, period="201602",
                              classification_code="H3", returned_records=1, status="completed")
        db.add(task)
        db.flush()
        payload = {"count": 1, "data": [{"cmdCode": "TOTAL"}]}
        result = storage.save_result(task, payload)
        path = Path(result["parquet_path"])
        task.file_path = result["json_path"]
        db.add(DataFile(task_id=task.id, file_type="parquet", path=str(path),
                        complete=True, records=1, sha256=result["parquet_sha256"]))
        db.commit()
        assert query_observations(db, {}, 1, 20)["total"] == 1
        frame = pq.ParquetFile(path).read()
        pq.write_table(frame.slice(0, 0), path)
        result = query_observations(db, {}, 1, 20)
        assert result["total"] == 0 and result["coverage"]["partial_files"] == 1
        path.write_bytes(b"corrupt")
        assert query_observations(db, {}, 1, 20)["coverage"]["partial_files"] == 1
    engine.dispose()
