from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from trade_view.comtrade.api.research import PREFIX, router
from trade_view.customs.ledger import CustomsLedger, RevisionConflict
from trade_view.customs.parser import Scope, parse


BASE_QUERY = dict(source="gacc", metric="trade_value", reporter_code=156, partner_code=502,
                  period="202401", flow_code="X", classification_code="CNHS2024",
                  cmd_code="01012100", currency="CNY")


def upload(ledger, amount, *, expected_revision=None, code="01012100", partner=502,
           covered_codes=(), currency="CNY"):
    scope = Scope(period="202401", flow_code="X", classification_code="CNHS2024",
                  partner_code=partner, currency=currency, hs_level=8, covered_codes=covered_codes)
    header = f"数据年月,商品编码,贸易伙伴编码,{ {'CNY':'人民币', 'USD':'美元'}[currency] },第一数量,第一计量单位\n"
    line = f"202401,{code},{partner},{amount},4,千克\n" if amount is not None else ""
    data = (header + line).encode()
    result = ledger.commit(data, "原表.csv", parse(data, "原表.csv", scope), expected_revision=expected_revision,
                           source_url="https://customs.gov.cn/statistics", published_at="2024-02-12")
    return data, result


@pytest.fixture
def api(tmp_path):
    app = FastAPI()
    app.state.cfg = SimpleNamespace(data_dir=tmp_path)
    app.state.comtrade_external = True
    app.include_router(router, prefix=PREFIX)
    return TestClient(app), CustomsLedger(tmp_path / "customs")


def query(http, **overrides):
    response = http.get(PREFIX + "/monthly", params=BASE_QUERY | overrides)
    assert response.status_code == 200, response.text
    return response.json()


def test_verified_zero_currency_and_revision_history(api):
    http, ledger = api
    initial = query(http)
    assert initial["coverage"]["publication"] == "unknown" and initial["value"] is None
    assert not ledger.db_path.exists()
    _, original = upload(ledger, 0)
    read = query(http)
    proof = read["evidence"]["files"][0]
    assert read["query"] == BASE_QUERY and read["value"] == 0 and read["unit"] == "CNY"
    assert read["coverage"] == {"publication": "published", "local": "verified", "record": "present", "reason": None}
    assert proof["source_row"] == 2 and proof["file_id"] == original["revision_id"]
    assert read["quantity"] == {"value": 4, "unit": "千克"}
    assert query(http, currency="USD")["value"] is None
    initial_bytes, duplicate = upload(ledger, 0)
    assert duplicate["duplicate"] and len(ledger.list()) == 1
    revised_bytes, revision = upload(ledger, 80, expected_revision=original["revision_id"])
    assert revision["scope_version"] == 2 and revision["sha256"] == sha256(revised_bytes).hexdigest()
    assert ledger.detail(original["revision_id"])["rows"][0]["amount"] == "0"
    path, _ = ledger.file(original["revision_id"])
    assert path.read_bytes() == initial_bytes
    new = query(http)
    assert new["value"] == 80 and new["evidence"]["revision"] != read["evidence"]["revision"]
    assert len(ledger.list(limit=1, before=revision["revision_id"])) == 1
    assert http.get(PREFIX + "/capabilities").json()["sources"]["gacc"]["available"]


def test_explicit_scope_only_and_partner_native_namespace(api):
    http, ledger = api
    _, original = upload(ledger, 10, partner=156)
    assert query(http, partner_code=156)["value"] == 10
    assert query(http, partner_code=156, cmd_code="01012200")["coverage"]["record"] == "unknown"
    _, partial = upload(ledger, 5, code="01012200", partner=156, expected_revision=original["revision_id"])
    assert query(http, partner_code=156)["value"] == 10
    _, complete = upload(ledger, None, partner=156, covered_codes=("01012100",),
                         expected_revision=partial["revision_id"])
    absent = query(http, partner_code=156)
    assert absent["coverage"]["record"] == "absent" and absent["value"] is None
    assert absent["evidence"]["files"][0]["file_id"] == complete["revision_id"]
    assert query(http, partner_code=156, cmd_code="01012200")["value"] == 5
    assert query(http, partner_code=156, cmd_code="010121", classification_code="H6")["value"] is None
    for overrides in ({"currency": ""}, {"metric": "import_share"}, {"cmd_code": "010121"},
                      {"classification_code": "CNHS2023"}, {"reporter_code": 840}, {"partner_code": 0}):
        assert http.get(PREFIX + "/monthly", params=BASE_QUERY | overrides).status_code == 422


def test_concurrent_revision_requires_more_recent_preview_and_original_integrity(api):
    http, ledger = api
    data, first = upload(ledger, 10)
    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = [executor.submit(upload, ledger, amount, expected_revision=first["revision_id"])
                    for amount in (11, 12)]
        accepted = 0
        for attempt in attempts:
            try:
                attempt.result()
                accepted += 1
            except RevisionConflict:
                pass
    assert accepted == 1 and len(ledger.list()) == 2

    path, _ = ledger.file(first["revision_id"])
    path.write_bytes(data.replace(b",10,", b",90,"))
    assert ledger.file(first["revision_id"]) is None
    _, repeated = upload(ledger, 10)
    assert repeated["duplicate"] and ledger.file(first["revision_id"])[0].read_bytes() == data

    latest = ledger.list()[0]
    ledger.file(latest["revision_id"])[0].unlink()
    missing = query(http)
    assert missing["coverage"]["local"] == "missing" and missing["value"] is None


def test_same_length_original_corruption_invalidates_monthly_query(api):
    http, ledger = api
    raw, original = upload(ledger, 10)
    assert query(http)["coverage"]["local"] == "verified"
    path, _ = ledger.file(original["revision_id"])
    path.write_bytes(raw.replace(b",10,", b",90,"))
    invalid = query(http)
    assert invalid["coverage"]["local"] != "verified" and invalid["value"] is None
    assert ledger.file(original["revision_id"]) is None
    upload(ledger, 10)
    assert query(http)["value"] == 10


@pytest.mark.parametrize("dimension,valid", [("企业类型,民营企业", False), ("企业类型,总计", True),
                                               ("新增维度,合计", False)])
def test_legacy_observations_rechecked_against_original_before_use(api, dimension, valid):
    """Simulate a V1 row projection that dropped this dimension and lacks the V2 receipt."""
    http, ledger = api
    scope = Scope("202401", "X", "CNHS2024", "502", "CNY", 8,
                  covered_codes=("01012100", "01012900"))
    parsed = parse("商品编码,人民币\n01012100,100\n".encode(), "export.csv", scope)
    column, value = dimension.split(",")
    raw = f"商品编码,人民币,{column}\n01012100,100,{value}\n".encode()
    revision = ledger.commit(raw, "export.csv", parsed, expected_revision=None)
    with ledger._connect(write=True) as conn:
        conn.execute("UPDATE revisions SET metadata=json_remove(metadata,'$.scope_check_version') WHERE id=?",
                     (revision["revision_id"],))
    read = query(http)
    absent = query(http, cmd_code="01012900")
    assert read["value"] == (100 if valid else None)
    assert read["coverage"]["local"] == ("verified" if valid else "partial")
    assert absent["coverage"]["record"] == ("absent" if valid else "unknown")
    assert ledger.file(revision["revision_id"])[0].read_bytes() == raw
