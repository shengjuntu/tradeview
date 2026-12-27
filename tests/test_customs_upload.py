from copy import deepcopy
import json

from test_trade_research import client
from trade_view.server.routes.customs import API, MAX_FILE_BYTES

ADMIN = {"X-API-Key": "admin-only", "Origin": "http://testserver"}
READER = {"X-API-Key": "research-reader"}
OPTIONS = {
    "scope": {
        "period": "202502", "flow_code": "X", "classification_code": "CNHS2025",
        "partner_code": "502", "currency": "CNY", "hs_level": 8, "amount_scale": 1,
        "covered_codes": ["01012100", "01012900"],
    },
    "source_url": "https://stats.customs.gov.cn/",
    "published_at": "2025-03-20",
    "mapping": {},
}
HEADER = "数据年月,商品编码,贸易伙伴编码,第一数量,第一计量单位,人民币\n"


def source(amount):
    return (HEADER + f"202502,01012100,502,42,千克,{amount}\n").encode()


def submit(http, route, data, *, token=None, options=None, headers=ADMIN, name="统计原表.csv"):
    fields = {"metadata": json.dumps(OPTIONS if options is None else options)}
    if token is not None:
        fields["token"] = token
    return http.post(f"{API}/{route}", files={"file": (name, data, "text/csv")}, data=fields, headers=headers)


def preview(http, data):
    response = submit(http, "preview", data)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_customs_preview_revision_duplicate_and_exact_original(client):
    http, _ = client
    original, revised = source("0"), source("225")
    page = http.get("/customs/")
    assert page.status_code == 200 and "中国海关原表" in page.text
    assert "/customs/" in http.get("/console").text

    first = preview(http, original)
    assert http.get(API, headers=ADMIN).json()["data"]["items"] == []
    assert first["scope"]["partner_code"] == "502"
    assert first["rows"][0]["cmd_code"] == "01012100"
    assert first["rows"][0]["amount"] == "0"
    revision_one = submit(http, "commit", original, token=first["token"])
    assert revision_one.status_code == 201, revision_one.text
    item = revision_one.json()["data"]
    assert item["row_count"] == 1 and item["scope_version"] == 1

    duplicate = submit(http, "commit", original, token=first["token"]).json()["data"]
    assert duplicate["duplicate"] and duplicate["revision_id"] == item["revision_id"]
    stale = preview(http, source("111"))
    second = preview(http, revised)
    assert second["current"]["revision_id"] == item["revision_id"]
    assert submit(http, "commit", revised, token=first["token"]).status_code == 409
    new = submit(http, "commit", revised, token=second["token"])
    assert new.status_code == 201 and new.json()["data"]["scope_version"] == 2
    assert submit(http, "commit", source("111"), token=stale["token"]).status_code == 409

    old_route = f"{API}/{item['revision_id']}"
    detail = http.get(old_route, headers=ADMIN).json()["data"]
    assert detail["rows"][0]["amount"] == "0"
    assert detail["rows"][1]["absent"]
    response = http.get(old_route + "/original", headers=ADMIN)
    assert response.content == original and response.headers["content-disposition"].startswith("attachment; ")
    assert response.headers["Cache-Control"] == "no-store"
    listing = http.get(API, params={"limit": 1}, headers=ADMIN).json()["data"]
    oldest = http.get(API, params={"before": listing["next_before"]}, headers=ADMIN).json()["data"]
    assert oldest["items"][0]["revision_id"] == item["revision_id"] and oldest["next_before"] is None


def test_customs_import_archive_access_checks_and_invalid_scope(client):
    http, _ = client
    data = source("1")
    assert http.get(API).status_code == 401
    assert http.get(API + "/1", headers=READER).status_code == 401
    assert http.get(API + "/1/original", headers=READER).status_code == 401
    assert submit(http, "preview", data, headers=READER).status_code == 401
    assert submit(http, "commit", data, headers=READER).status_code == 401
    assert submit(http, "preview", data, headers=ADMIN | {"Origin": "https://elsewhere.invalid"}).status_code == 403

    malformed = deepcopy(OPTIONS)
    malformed["scope"]["partner_code"] = "133"
    assert submit(http, "preview", data, options=malformed).status_code == 422
    checked = preview(http, data)
    redirected = deepcopy(OPTIONS)
    redirected["source_url"] = "https://example.test/updated"
    assert submit(http, "commit", data, token=checked["token"], options=redirected).status_code == 409
    assert submit(http, "commit", data, token=checked["token"], name="other.csv").status_code == 409
    assert submit(http, "preview", b"0" * (MAX_FILE_BYTES + 1)).status_code == 413
    assert http.get(f"{API}/{2**63}", headers=ADMIN).status_code == 422
