import json
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.models import ApiUsage, Availability, CollectionTask, DataFile, utcnow
from trade_view.comtrade.services.comtrade_client import ComtradeAPIError, ComtradeClient
from trade_view.comtrade.services.partitions import child_scopes
from trade_view.comtrade.services.worker import CollectorWorker


@pytest.fixture
def queue(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'queue.sqlite'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "comtrade_max_records", 10)
    monkeypatch.setattr(settings, "max_task_attempts", 2)
    reference = tmp_path / "reference"
    reference.mkdir()
    codes = ["TOTAL", "01", "0101", *(f"0101{i:02}" for i in range(14))]
    (reference / "H3.json").write_text(json.dumps({
        "classCode":"H3", "results":[{"id":code, "text":code + " commodity"} for code in codes]
    }))
    yield CollectorWorker(), sessions
    engine.dispose()


def add_task(db, **values):
    args = dict(task_key="root", reporter_code=694, period="201602", classification_code="H3",
                availability_dataset_code="694_201602", api_classification="HS", expected_records=4)
    task = CollectionTask(**{**args, **values})
    db.add(task)
    db.commit()
    return task


def records(count, flow="X", cmd="010111"):
    return [{"reporterCode":694, "period":"201602", "flowCode":flow, "cmdCode":cmd, "partnerCode":i}
            for i in range(count)]


def test_empty_positive_catalogue_is_durable_bounded_retry(queue, monkeypatch):
    worker, sessions = queue
    monkeypatch.setattr(ComtradeClient,"get_trade_data",lambda *a,**kw: {"count":0,"data":[]})
    with sessions() as db:
        root = add_task(db)
        worker._process(db, worker._next_task(db))
        assert root.status == "retry" and root.retry_at and root.attempts == 1
        assert worker._next_task(db) is None
        root.retry_at = utcnow() - timedelta(seconds=1)
        db.commit()
    with sessions() as db:
        retried = worker._next_task(db)
        worker._process(db, retried)
        assert retried.status == "failed" and retried.attempts == 2
        assert worker._next_task(db) is None
        assert db.scalar(select(func.count(DataFile.id))) == 0
        assert db.scalar(select(ApiUsage.calls)) == 2
        assert worker.retry_tasks(db) == 1
        assert worker._next_task(db).attempts == 1


@pytest.mark.parametrize("kind", ["scope", "count", "auth", "rate"])
def test_failure_and_rate_limit_do_not_publish(queue, monkeypatch, kind):
    worker,sessions = queue
    def get(*a, **kw):
        if kind == "auth":
            raise ComtradeAPIError("unauthorized", retryable=False, status_code=403)
        if kind == "rate":
            raise ComtradeAPIError("throttled", retry_after=180)
        return {"count": 2 if kind == "count" else 1, "data": records(1, flow="M")}
    monkeypatch.setattr(ComtradeClient, "get_trade_data", get)
    with sessions() as db:
        task=add_task(db, expected_records=0, flow_code="X")
        worker._process(db,worker._next_task(db))
        assert db.scalar(select(func.count(DataFile.id))) == 0
        assert task.status == ("failed" if kind=="auth" else "retry")
        if kind=="rate":
            assert task.retry_at.replace(tzinfo=None) > (utcnow()+timedelta(seconds=170)).replace(tzinfo=None)


def test_split_by_exact_codes_publishes_only_leaves_and_reconciles(queue, monkeypatch):
    worker,sessions = queue
    # X/AG6, a 10-code batch and a 5-code batch all hit the cap and need smaller children.
    points = [row for i in range(14) for row in records(2,cmd=f"0101{i:02}")]
    seen=[]
    def get(_client, *, reporter, period, classification, flow, partner, commodity, breakdown_mode):
        seen.append((classification,flow,commodity,breakdown_mode))
        rows=[r for r in points if (not flow or r["flowCode"]==flow)]
        if commodity:
            if commodity.startswith("AG"):
                rows=[r for r in rows if len(r["cmdCode"])==int(commodity[2:])]
            else:
                rows=[r for r in rows if r["cmdCode"] in commodity.split(",")]
        return {"data":rows[:10],"count":len(rows[:10])}
    monkeypatch.setattr(ComtradeClient,"get_trade_data",get)
    with sessions() as db:
        root=add_task(db,expected_records=len(points))
        for _ in range(100):
            next_task=worker._next_task(db)
            if not next_task:
                break
            worker._process(db,next_task)
        assert root.status=="completed" and root.returned_records==28, root.last_error
        assert root.file_path is None
        assert seen[:2] == [("HS",None,None,"classic"),("HS",None,None,"plus")]
        assert ("HS","X","AG6","plus") in seen
        assert all(len(c.split(","))<=10 for _,_,c,_ in seen if c)
        files=list(db.scalars(select(DataFile).where(DataFile.file_type=="json")))
        assert files and all(row.complete and 0<row.records<10 for row in files)
        assert sum(row.records for row in files)==28
        assert db.scalar(select(func.count()).select_from(CollectionTask).where(CollectionTask.status=="empty"))>0


def test_single_code_at_cap_is_actionable_and_not_repeated(queue, monkeypatch):
    worker,sessions=queue
    monkeypatch.setattr(ComtradeClient,"get_trade_data", lambda *_a,**_k: {"data":records(10)})
    with sessions() as db:
        task=add_task(db,expected_records=0,flow_code="X",cmd_code="010111")
        worker._process(db,worker._next_task(db))
        assert task.status=="needs_split" and "010111" in task.last_error
        assert worker._next_task(db) is None
        assert db.scalar(select(func.count(DataFile.id)))==0


def test_rechecks_updated_expected_count_and_takes_exact_boundary(queue, monkeypatch):
    worker,sessions=queue
    monkeypatch.setattr(ComtradeClient,"get_trade_data", lambda *_a,**_k: {"data":records(10)})
    with sessions() as db:
        task=add_task(db,expected_records=1)
        db.add(Availability(dataset_code=task.availability_dataset_code,reporter_code=694,
                            period=task.period,classification_code="H3",total_records=10))
        db.commit()
        first=worker._next_task(db)
        with sessions() as second:
            assert worker._next_task(second) is None
        worker._process(db,first)
        assert task.status=="completed" and task.returned_records==task.expected_records==10
        assert task.breakdown_mode=="classic"
        assert db.scalar(select(func.count(DataFile.id)))==2


@pytest.mark.parametrize("raise_error", [True, False])
def test_invalidated_claim_cannot_overwrite_replacement(queue, monkeypatch, raise_error):
    worker,sessions=queue
    with sessions() as db:
        task=add_task(db,expected_records=4)
        claimed=worker._next_task(db)
        def replace(*args,**kw):
            with sessions() as parallel:
                other=parallel.get(CollectionTask,task.id)
                other.status="pending"
                parallel.commit()
                newer=worker._next_task(parallel)
                assert newer.lease_token!=claimed.lease_token
            if raise_error:
                raise RuntimeError("stale error")
            return {"data":records(4)}
        monkeypatch.setattr(ComtradeClient,"get_trade_data",replace)
        worker._process(db,claimed)
        db.refresh(task)
        assert task.status=="running" and task.attempts==2 and task.last_error is None
        assert db.scalar(select(func.count(DataFile.id)))==0
        assert db.scalar(select(ApiUsage.calls))==1


def test_special_codes_never_overlap_level_selectors(queue):
    _,sessions=queue
    path=settings.data_dir/"reference"/"H3.json"
    dataset=json.loads(path.read_text())
    dataset["results"].append({"id":"9999AA", "text":"special"})
    path.write_text(json.dumps(dataset))
    with sessions() as db:
        task=add_task(db,flow_code="X")
        codes=[c for _flow,scope in child_scopes(db,task) for c in scope.split(",")]
        assert set(codes)=={r["id"] for r in dataset["results"]}
        assert len(codes)==len(set(codes))


@pytest.mark.parametrize("count,state", [(0,"empty"),(2,"incomplete")])
def test_linked_catalog_zero_can_only_confirm_an_empty_response(queue, monkeypatch, count, state):
    worker,sessions=queue
    monkeypatch.setattr(ComtradeClient,"get_trade_data",lambda *_a,**_k: {"data":records(count)})
    with sessions() as db:
        task=add_task(db,expected_records=0)
        db.add(Availability(dataset_code=task.availability_dataset_code,reporter_code=694,
                            period=task.period,classification_code="H3",total_records=0))
        db.commit()
        worker._process(db,worker._next_task(db))
        assert task.status==state and task.file_path is None
        assert db.scalar(select(func.count(DataFile.id)))==0


def test_classic_empty_can_recover_plus_without_republishing_old_file(queue, monkeypatch):
    worker,sessions=queue
    def get(*_args, **scope):
        rows=[] if scope["breakdown_mode"]=="classic" else records(4)
        return {"data":rows,"count":len(rows)}
    monkeypatch.setattr(ComtradeClient,"get_trade_data",get)
    with sessions() as db:
        task=add_task(db)
        worker._process(db,worker._next_task(db))
        assert task.status=="retry" and task.breakdown_mode=="plus" and task.attempts==1
        task.retry_at=None
        db.commit()
        worker._process(db,worker._next_task(db))
        assert task.status=="completed" and task.returned_records==4 and task.attempts==2


def test_matching_count_but_wrong_edition_is_rejected(queue, monkeypatch):
    worker,sessions=queue
    rows=[{**row,"classificationCode":"H6"} for row in records(4)]
    monkeypatch.setattr(ComtradeClient,"get_trade_data",lambda *_a,**_k: {"data":rows})
    with sessions() as db:
        task=add_task(db)
        worker._process(db,worker._next_task(db))
        assert task.status=="retry" and "H6" in task.last_error
        assert db.scalar(select(func.count(DataFile.id)))==0


def test_manual_split_cannot_interrupt_a_concurrent_worker_claim(queue, monkeypatch):
    from importlib import import_module
    module = import_module("trade_view.comtrade.services.worker")
    worker, sessions = queue
    with sessions() as db:
        root = add_task(db)
        def claim_then_prepare(*args):
            with sessions() as other:
                assert worker._next_task(other).id == root.id
            return [("X", None), ("M", None)]
        monkeypatch.setattr(module, "child_scopes", claim_then_prepare)
        with pytest.raises(ValueError, match="任务状态已变化"):
            worker.split_task(db, root)
        db.refresh(root)
        assert root.status == "running"
        assert db.scalar(select(func.count(CollectionTask.id))) == 1


def test_background_retry_survives_worker_restart_and_deadline(queue, monkeypatch):
    from importlib import import_module
    import time
    from trade_view.comtrade.api.routes import dashboard, _task_dict

    first, sessions = queue
    module = import_module("trade_view.comtrade.services.worker")
    monkeypatch.setattr(module, "SessionLocal", sessions)
    monkeypatch.setattr(settings, "comtrade_requests_per_second", 100)
    monkeypatch.setattr(settings, "worker_poll_seconds", 0.01)
    calls = []

    def flaky_request(*args, **kwargs):
        calls.append(utcnow())
        if len(calls) == 1:
            raise ComtradeAPIError("temporary 503", retryable=True)
        return {"data": records(4), "count": 4}

    def wait_for(status, timeout=8):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            with sessions() as db:
                task = db.get(CollectionTask, task_id)
                if task.status == status:
                    return _task_dict(task)
            time.sleep(.025)
        pytest.fail(f"采集任务未到达状态 {status}")

    monkeypatch.setattr(ComtradeClient, "get_trade_data", flaky_request)
    with sessions() as db:
        task_id = add_task(db).id
    first.start()
    try:
        retry = wait_for("retry")
        assert retry["retry_at"].endswith("+00:00")
    finally:
        first.shutdown()
    with sessions() as db:
        info = dashboard(db)
        assert info["collector_mode"] == "embedded" and info["collector_version"]
        assert info["retry_waiting"] == 1 and info["retry_ready"] == 0
        assert info["next_retry_at"] == retry["retry_at"]

    # A fresh worker instance reads the persisted deadline. Do not invoke wake,
    # modify retry_at, use a fake clock, or invoke the administrative retry endpoint.
    resumed = CollectorWorker()
    resumed.start()
    try:
        result = wait_for("completed")
        assert result["attempts"] == 2 and result["returned_records"] == 4
        assert len(calls) == 2 and calls[1].isoformat() >= retry["retry_at"]
        with sessions() as db:
            assert dashboard(db)["retry_ready"] == dashboard(db)["retry_waiting"] == 0
    finally:
        resumed.shutdown()


def test_due_retries_share_daily_budget_with_pending_work(queue):
    worker, sessions = queue
    now = utcnow()
    with sessions() as db:
        for i in range(10):
            add_task(db, task_key=f"older-{i}", created_at=now - timedelta(days=7))
        for i in range(3):
            add_task(db, task_key=f"due-{i}", status="retry", attempts=1,
                     retry_at=now-timedelta(seconds=1))
        add_task(db, task_key="backoff", status="retry", attempts=1, retry_at=now + timedelta(days=1))
        assert [worker._next_task(db).task_key for _ in range(6)] == [
            "due-0", "older-0", "due-1", "older-1", "due-2", "older-2"]
