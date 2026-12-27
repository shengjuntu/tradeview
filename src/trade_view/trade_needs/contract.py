"""Validate one bounded read-only need-feed page before mirroring it."""

from hashlib import sha256
import json
import os
import re

import requests

from trade_view.server.routes.interop import _http_base

FEED = "/api/v1/interop/trade-needs"
PAGE_SIZE = 100
MAX_BYTES = 1024 * 1024
_KEY = re.compile(r"[0-9a-f]{64}\Z")
_STREAM = re.compile(r"[0-9a-f]{32}\Z")
_PERIOD = re.compile(r"[1-9][0-9]{3}(0[1-9]|1[0-2])\Z")


class FeedError(ValueError):
    """A sanitized diagnostic safe to expose to the operator."""


def _match(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _integer(value, start, end):
    return type(value) is int and start <= value <= end


def query_key(query):
    canonical = json.dumps(query, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def validate_query(query):
    if not isinstance(query, dict):
        raise FeedError("需求缺少可用的统计口径。")
    names = {"source", "metric", "reporter_code", "partner_code", "flow_code", "classification_code",
             "cmd_code", "period"}
    source = query.get("source")
    if source == "gacc":
        names.add("currency")
    if query.keys() != names:
        raise FeedError("需求的统计划分与当前接口版本不符。")
    reporter, partner = query["reporter_code"], query["partner_code"]
    if (not _integer(reporter, 1, 999) or not _integer(partner, 0, 999)
            or not _match(query["period"], _PERIOD) or query["flow_code"] not in ("X", "M")
            or query["metric"] not in ("trade_value", "import_share")):
        raise FeedError("需求的地区、流向或月份不合法。")
    edition, commodity, period = query["classification_code"], query["cmd_code"], query["period"]
    standard = _match(edition, r"H[0-6]") and _match(commodity, r"(?:[0-9]{2}){1,3}")
    if source == "gacc":
        national = edition == "CNHS" + period[:4] and _match(commodity, r"[0-9]{8}")
        if (reporter != 156 or partner == 0 or query["metric"] != "trade_value"
                or query["currency"] not in ("USD", "CNY") or not (standard or national)):
            raise FeedError("海关原表需求的币种、地区或商品口径不合法。")
    elif (source != "un_comtrade" or not standard or reporter == partner
          or (query["metric"] == "trade_value" and reporter != 156)
          or (query["metric"] == "import_share" and (query["flow_code"] != "M" or partner == 0))):
        raise FeedError("UN Comtrade 需求的地区或商品口径不合法。")
    return query


def validate_page(payload, after):
    if (not isinstance(payload, dict) or type(payload.get("contract_version")) is not int
            or payload["contract_version"] != 1 or not _match(payload.get("stream_id"), _STREAM)
            or not isinstance(payload.get("items"), list) or len(payload["items"]) > PAGE_SIZE
            or type(payload.get("has_more")) is not bool or type(payload.get("next_cursor")) is not int):
        raise FeedError("News2Douyin 返回的需求同步协议无效。")
    cursor = after
    for item in payload["items"]:
        if (not isinstance(item, dict) or not _integer(item.get("seq"), cursor + 1, (1 << 63) - 1)
                or not _match(item.get("need_id"), _KEY) or type(item.get("active")) is not bool):
            raise FeedError("需求变更序号或状态无效。")
        query = validate_query(item.get("query"))
        if query_key(query) != item["need_id"]:
            raise FeedError("需求标识与统计口径不符。")
        cursor = item["seq"]
    if payload["next_cursor"] != cursor or (payload["has_more"] and not payload["items"]):
        raise FeedError("需求同步游标与变更页不符。")
    return payload


def fetch_page(after, known_stream=None):
    base = _http_base(os.environ.get("TRADE_VIEW_NEWS2DOUYIN_BASE_URL", ""))
    key = os.environ.get("TRADE_VIEW_NEWS2DOUYIN_API_KEY", "").strip()
    if not (base and key):
        raise FeedError("请配置 News2Douyin 地址和互通密钥。")
    try:
        with requests.Session() as client:
            client.trust_env = False
            with client.get(base + FEED, params={"after": after, "limit": PAGE_SIZE},
                            headers={"X-API-Key": key, "Accept": "application/json"},
                            timeout=(2, 6), allow_redirects=False, stream=True) as response:
                if response.status_code == 404:
                    raise FeedError("对端未提供贸易需求接口，请检查 News2Douyin 版本。")
                if response.status_code in (401, 403):
                    raise FeedError("对端拒绝读取需求，请核对互通密钥。")
                if response.status_code != 200:
                    raise FeedError("对端暂时无法提供贸易需求。")
                raw = bytearray()
                for chunk in response.iter_content(32 * 1024):
                    if len(raw) + len(chunk) > MAX_BYTES:
                        raise FeedError("对端需求响应超过大小限制。")
                    raw.extend(chunk)
            payload = json.loads(raw)
    except FeedError:
        raise
    except (requests.RequestException, ValueError) as exc:
        raise FeedError("需求接口连接失败、超时或响应无法读取。") from exc
    # A different stream may have a shorter history. Its cursor cannot be
    # interpreted against ours, so let the caller request that stream from zero.
    if (after and known_stream and isinstance(payload, dict) and _match(payload.get("stream_id"), _STREAM)
            and type(payload.get("contract_version")) is int and payload["contract_version"] == 1
            and payload["stream_id"] != known_stream):
        return {"stream_id": payload["stream_id"]}
    return validate_page(payload, after)
