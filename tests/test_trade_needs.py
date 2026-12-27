from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from trade_view.comtrade.db.database import Base
from trade_view.comtrade.db.models import Availability, CollectionTask
from trade_view.customs.ledger import CustomsLedger
from trade_view.customs.parser import Scope, parse
from trade_view.trade_needs import TradeNeedSync
from trade_view.trade_needs.contract import FeedError, query_key, validate_page
from trade_view.trade_needs.store import Mirror

NOW = datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp()
STREAM = "a" * 32
SECOND_STREAM = "b" * 32


def need(code="850152", **changes):
    return dict(source="un_comtrade", metric="trade_value", reporter_code=156, partner_code=842,
                flow_code="X", classification_code="H6", cmd_code=code, period="202501") | changes


def customs(code="85015200", **changes):
    return need(code, source="gacc", partner_code=502, classification_code="CNHS2025", currency="CNY") | changes


def change(sequence, query, active=True):
    return dict(seq=sequence, query=query, need_id=query_key(query), active=active)


def page(cursor, changes=(), stream=STREAM, more=False):
    items = list(changes)
    return dict(contract_version=1, stream_id=stream, items=items,
                next_cursor=items[-1]["seq"] if items else cursor, has_more=more)


@pytest.fixture
def trade(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_TRADE_NEEDS_ENABLED", "1")
    monkeypatch.setenv("TRADE_VIEW_TRADE_NEEDS_QUEUE", "1")
    engine = create_engine(f"sqlite:///{tmp_path / 'collector.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def new_sync(**kwargs):
        return TradeNeedSync(tmp_path, db_factory=factory, **kwargs)

    try:
        yield factory, new_sync
    finally:
        engine.dispose()


def test_scoped_catalogue_deduplicates_and_survives_restart(trade, monkeypatch):
    factory, new_sync = trade
    with factory() as db:
        db.add_all([Availability(dataset_code="target", reporter_code=156, period="202501", classification_code="H6",
                                 total_records=23, last_released="2025-03-01"),
                    Availability(dataset_code="older", reporter_code=156, period="202501", classification_code="H6",
                                 total_records=14, last_released="2025-02-01"),
                    Availability(dataset_code="other-hs", reporter_code=156, period="202501", classification_code="H5",
                                 total_records=5),
                    Availability(dataset_code="other-reporter", reporter_code=842, period="202501",
                                 classification_code="H6", total_records=5)])
        db.commit()
    first, second, unpublished = [need(), need("850153", partner_code=392), need(period="202502")]
    initial = [change(1, first), change(2, second), change(3, unpublished)]
    outgoing = {0: page(0, initial), 3: page(3, [change(4, first, False)]), 4: page(4)}
    calls = []
    def fetch(cursor, stream=None):
        calls.append(cursor)
        return outgoing[cursor]
    monkeypatch.setattr("trade_view.trade_needs.fetch_page", fetch)
    sync = new_sync()
    assert sync.run_once(now=NOW)["cursor"] == 3
    a, b = sync.get(query_key(first)), sync.get(query_key(second))
    assert a["state"] == b["state"] == "queued"
    assert a["task_id"] == b["task_id"] and a["dataset_code"] == b["dataset_code"] == "target"
    with factory() as db:
        assert db.scalars(select(CollectionTask.availability_dataset_code)).all() == ["target"]
    assert sync.get(query_key(unpublished))["state"] == "pending_release"
    sync = new_sync()
    assert sync.run_once(now=NOW + 60)["cursor"] == 4
    assert sync.get(query_key(first))["state"] == "withdrawn"
    assert sync.get(query_key(second))["state"] == "queued"
    with factory() as db:
        assert len(db.scalars(select(CollectionTask)).all()) == 1
    assert calls == [0, 3]


def test_customs_scope_archives_zero_and_waits_for_import(trade, tmp_path, monkeypatch):
    _, new_sync = trade
    query, missing = customs(), customs("85015300")
    cases = [change(1, query), change(2, missing)]
    monkeypatch.setattr("trade_view.trade_needs.fetch_page",
                        lambda cursor, stream=None: page(cursor, cases if cursor == 0 else ()))
    sync = new_sync(external_comtrade=True)
    sync.run_once(now=NOW)
    state = sync.get(query_key(query))
    assert state["state"] == "pending_import" and state["observation"]["value"] is None
    data = "商品编码,人民币\n85015200,0\n".encode()
    scope = Scope("202501", "X", "CNHS2025", "502", "CNY", 8)
    ledger = CustomsLedger(tmp_path / "customs")
    ledger.commit(data, "zero.csv", parse(data, "zero.csv", scope), expected_revision=None,
                  source_url="https://stats.customs.gov.cn/")
    sync.run_once(force=True, now=NOW + 1)
    state = sync.get(query_key(query))
    assert state["state"] == "ready" and state["observation"]["value"] == 0
    assert state["observation"]["unit"] == "CNY" and state["observation"]["evidence"]["revision"]
    assert sync.get(query_key(missing))["state"] == "pending_import"


def test_cursor_backoff_and_reset_preserving_audit(trade, monkeypatch):
    _, new_sync = trade
    original, replacement = need(), customs()
    fetch_result = iter([page(0, [change(1, original)]), FeedError("对端暂不可达。"),
                         {"stream_id": SECOND_STREAM}, page(0, [change(1, replacement)], stream=SECOND_STREAM)])
    calls = []
    def fetch(cursor, stream=None):
        calls.append(cursor)
        result = next(fetch_result)
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr("trade_view.trade_needs.fetch_page", fetch)
    sync = new_sync(external_comtrade=True)
    sync.run_once(now=NOW)
    assert sync.run_once(now=NOW + 1)["last_error"] == "对端暂不可达。"
    restarted = new_sync(external_comtrade=True)
    assert restarted.run_once(now=NOW + 2)["last_error"]
    assert calls == [0, 1]
    assert restarted.run_once(now=NOW + 40)["stream_id"] == SECOND_STREAM
    assert restarted.get(query_key(original))["state"] == "withdrawn"
    assert restarted.get(query_key(replacement))["state"] == "pending_import"
    assert calls == [0, 1, 1, 0]


def test_mirror_rejects_stale_inflight_work(tmp_path):
    mirror = Mirror(tmp_path)
    query = need()
    assert mirror.apply(mirror.status(), 0, page(0, [change(1, query)]), NOW)
    job, = mirror.due(NOW, 1, False)
    assert mirror.apply(mirror.status(), 0, page(0, [change(1, query)], stream=SECOND_STREAM), NOW + 1)
    mirror.update(job, dict(state="ready", reason="old feed result"), NOW + 2, wait=600)
    assert mirror.get(query_key(query))["state"] == "pending_check"


def test_invalid_ids_and_bad_cursor_are_rejected():
    query = need()
    with pytest.raises(FeedError, match="不符"):
        validate_page(page(0, [change(1, query) | {"need_id": "0"*64}]), 0)
    with pytest.raises(FeedError, match="游标"):
        validate_page(page(0, [change(1, query)]) | {"next_cursor": 9}, 0)
