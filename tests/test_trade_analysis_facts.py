from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.models import Availability, CollectionTask, DataFile
from trade_view.comtrade.services.analysis_facts import read_monthly_facts


@pytest.fixture
def ledger(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db, tmp_path
    engine.dispose()


def release(db, tag="test", total=1, date="2025-06-19", edition="H6"):
    row = Availability(dataset_code=tag, reporter_code=842, reporter_desc="United States", period="202505",
                       classification_code=edition, first_released=date, total_records=total)
    db.add(row)
    db.flush()
    return row


def task(db, dataset, name, *, count, status="completed", parent=None, **inputs):
    record = CollectionTask(task_key=name, reporter_code=dataset.reporter_code, period=dataset.period,
                            classification_code=dataset.classification_code, availability_dataset_code=dataset.dataset_code,
                            parent_id=parent.id if parent else None, status=status, returned_records=count,
                            expected_records=0 if parent else dataset.total_records, **inputs)
    db.add(record)
    db.flush()
    return record


def write(ledger, leaf, rows, suffix="current"):
    db, root = ledger
    path = root / f"task_{leaf.id}_{suffix}.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    leaf.file_path = str(path.with_suffix(".json"))
    file = DataFile(task_id=leaf.id, file_type="parquet", path=str(path), records=len(rows),
                    sha256="test", complete=True)
    db.add(file)
    db.flush()
    return file


def row(partner=0, value=100, **fields):
    return dict(cmdCode="010121", flowCode="M", partnerCode=partner, partnerDesc=str(partner),
                primaryValue=value, **fields)


def fetch(db, **overrides):
    args = dict(classification_code="H6", cmd_code="010121", period_from="202504", period_to="202506")
    return read_monthly_facts(db, **{**args, **overrides})


def test_verified_classic_values_preserve_evidence_missing_and_true_zero(ledger):
    db, _ = ledger
    dataset = release(db, total=4)
    root = task(db, dataset, "root", count=4)
    file = write(ledger, root, [row(), row(156, 0), row(276, None), {**row(156, 9), "flowCode": "X"}])
    result, = fetch(db)
    assert result["status"] == "verified" and result["period"] == "202505"
    assert result["partners"][0] == {"partner_code": 0, "partner_desc": "0", "primary_value": 100,
                                     "task_id": root.id, "file_id": file.id}
    assert result["partners"][156]["primary_value"] == 0
    assert result["partners"][276]["primary_value"] is None
    assert fetch(db, flow_code="X")[0]["partners"][156]["primary_value"] == 9
    subset, = fetch(db, partner_codes=(156, 392))
    assert subset["partners"] == {156: result["partners"][156]}
    assert 392 not in result["partners"]
    assert fetch(db, reporter_code=100) == []
    assert fetch(db, classification_code="H5") == []


def test_plus_requires_demonstrable_total_dimensions(ledger):
    db, _ = ledger
    dataset = release(db, total=3)
    root = task(db, dataset, "root", count=3, breakdown_mode="plus")
    totals = {"partner2Code": 0, "customsCode": "C00", "motCode": 0}
    file = write(ledger, root, [row(**totals), row(156, 20, **totals), row(156, 80, **{**totals, "motCode": 1})])
    assert fetch(db)[0]["partners"][156]["primary_value"] == 20
    pq.write_table(pa.Table.from_pylist([row(**totals), row(156, 20, **totals),
                                         row(156, 80, **{**totals, "motCode": None})]), file.path)
    assert fetch(db)[0]["status"] == "unknown_dimensions"


def test_split_requires_every_current_leaf_and_never_reads_filtered_or_orphan_root(ledger):
    db, _ = ledger
    dataset = release(db, total=2)
    root = task(db, dataset, "root", count=2)
    imports = task(db, dataset, "imports", count=1, flow_code="M", parent=root)
    exports = task(db, dataset, "exports", count=1, flow_code="X", parent=root)
    export_data = {**row(), "flowCode": "X"}
    imp_file = write(ledger, imports, [row()])
    exp_file = write(ledger, exports, [export_data])
    orphan = task(db, dataset, "unrelated", count=1, flow_code="M", partner_code="392")
    write(ledger, orphan, [row(392, 50)])
    assert list(fetch(db)[0]["partners"]) == [0]
    assert fetch(db)[0]["partners"][0]["file_id"] == imp_file.id
    Path(exp_file.path).unlink()
    assert fetch(db)[0]["status"] == "missing_file"
    pq.write_table(pa.Table.from_pylist([export_data]), exp_file.path)
    assert fetch(db)[0]["status"] == "verified"
    exports.status = "running"
    db.flush()
    assert fetch(db)[0]["status"] == "incomplete"


def test_current_release_replaces_old_snapshot_even_if_new_not_collected(ledger):
    db, _ = ledger
    first = release(db, tag="old", total=1, date="2025-06-01")
    t = task(db, first, "first", count=1)
    write(ledger, t, [row()])
    new = release(db, tag="new", total=1)
    assert fetch(db)[0]["status"] == "not_collected"
    second = task(db, new, "second", count=1)
    write(ledger, second, [row(value=40)])
    verified = fetch(db)
    assert len(verified) == 1 and verified[0]["partners"][0]["primary_value"] == 40
    new.first_released = first.first_released
    db.flush()
    assert fetch(db)[0]["status"] == "ambiguous_release"


def test_duplicate_partner_file_and_unknown_level_are_not_summed(ledger):
    db, _ = ledger
    dataset = release(db, total=2)
    root = task(db, dataset, "root", count=2)
    file = write(ledger, root, [row(156, 10), row(156, 10)])
    assert fetch(db)[0]["status"] == "ambiguous_rows"
    duplicate = write(ledger, root, [row(0, 900), row(392, 75)], suffix="new")
    assert set(fetch(db)[0]["partners"]) == {0,392}
    assert fetch(db)[0]["partners"][0]["file_id"] == duplicate.id
    pq.write_table(pa.Table.from_pylist([{**row(), "cmdCode": 10121}, {**row(156, 10), "cmdCode": 10121}]),
                   duplicate.path)
    assert fetch(db)[0]["status"] == "unknown_scope"
    assert Path(file.path).is_file()


def test_missing_and_zero_months_are_distinct(ledger):
    db, _ = ledger
    dataset = release(db, total=0)
    assert fetch(db)[0]["status"] == "not_collected"
    root = task(db, dataset, "empty", count=0, status="empty")
    empty, = fetch(db)
    assert empty["status"] == "verified" and empty["partners"] == {}
    root.status = "pending"
    db.flush()
    assert fetch(db)[0]["status"] == "incomplete"
