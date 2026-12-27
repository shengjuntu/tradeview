"""Bounded, read-only market and news lookups for independent deployments."""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from typing import Annotated
from urllib.parse import urlsplit

import pandas as pd
import requests
from fastapi import APIRouter, HTTPException, Query, Request

from trade_view.common.symbols import normalize_ts_code
from trade_view.server.utils import ok_response

router = APIRouter()
_DATE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_MAX_WINDOW_DAYS = 366
_MAX_NEWS_BYTES = 1024 * 1024
_TIMEZONE = "Asia/Shanghai"
_PRICE_FIELDS = ("open", "high", "low", "close")
_META_FIELDS = ("source", "adjustment", "price_unit", "volume_unit", "amount_unit")
_NEWS_FIELDS = ("event_key", "title", "topic", "first_seen_at", "reviewed_moment_date", "source_url", "event_path")


def _date_window(start: str, end: str) -> tuple[date, date]:
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as exc:
        raise HTTPException(422, "请输入有效日期（YYYY-MM-DD）。") from exc
    if last < first or (last - first).days >= _MAX_WINDOW_DAYS:
        raise HTTPException(422, "日期范围须按起止顺序，含首尾最多 366 天。")
    return first, last


def _http_base(value: str) -> str | None:
    base = value.strip().rstrip("/")
    if not base or any(ord(char) < 33 for char in base):
        return None
    try:
        parsed = urlsplit(base)
        if (parsed.scheme in {"http", "https"} and parsed.hostname and parsed.port != 0
                and parsed.username is None and not (parsed.query or parsed.fragment)):
            return base
    except ValueError:
        pass
    return None


def _local_market_items(market, symbol: str, start: date, end: date) -> list[dict]:
    bare_code = symbol.split(".")[0]
    frame = market.read_daily(bare_code)
    if frame.empty:
        return []
    # Older files are named by bare code. Never confuse e.g. 000001.SZ
    # (a stock) and 000001.SH (an index).
    try:
        inferred = normalize_ts_code(bare_code)
    except ValueError:
        inferred = ""
    if "ts_code" in frame:
        codes = frame["ts_code"].astype("string").str.strip().str.upper().fillna(inferred)
        frame = frame[codes == symbol]
    elif inferred != symbol:
        return []
    dates = frame["trade_date"].dt.date
    frame = frame[dates.between(start, end)].copy()
    if "amount" in frame:
        frame["amount"] = pd.to_numeric(frame["amount"], errors="coerce")
    return [
        {
            "date": row["trade_date"].date(),
            **{field: row.get(field) for field in (*_PRICE_FIELDS, "volume", "amount", *_META_FIELDS)},
        }
        for row in frame.to_dict(orient="records")
    ]


@router.get("/market-series")
def market_series(
    request: Request,
    symbol: Annotated[str, Query(max_length=12)],
    start: Annotated[str, Query(pattern=_DATE_PATTERN)],
    end: Annotated[str, Query(pattern=_DATE_PATTERN)],
):
    first, last = _date_window(start, end)
    symbol = normalize_ts_code(symbol)
    window = request.app.state.collection_service.query(
        "daily", limit=_MAX_WINDOW_DAYS, ts_code=symbol, start_date=start, end_date=end,
    )
    source = "collection.daily"
    items = [
        {
            "date": datetime.strptime(row["trade_date"], "%Y%m%d").date(),
            **{field: row.get(field) for field in _PRICE_FIELDS},
            "volume": row.get("volume_shares"),
            "amount": row.get("amount_cny"),
            "source": row["source"],
            "adjustment": "unadjusted" if row["adjustment"] == "none" else row["adjustment"],
            "price_unit": "CNY",
            "volume_unit": "shares",
            "amount_unit": "CNY",
        }
        for row in reversed(window["items"])
    ]
    if not items:
        source = "observe.daily"
        items = _local_market_items(request.app.state.observe_service.market, symbol, first, last)
    return ok_response({
        "symbol": symbol,
        "frequency": "1d",
        "timezone": _TIMEZONE,
        "start": start,
        "end": end,
        "availability": "available" if items else "no_data",
        "source": source if items else None,
        "items": items,
    })


@router.get("/news-events")
def news_events(
    start: Annotated[str, Query(pattern=_DATE_PATTERN)],
    end: Annotated[str, Query(pattern=_DATE_PATTERN)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    q: Annotated[str | None, Query(max_length=120)] = None,
):
    _date_window(start, end)
    base_setting = os.environ.get("TRADE_VIEW_NEWS2DOUYIN_BASE_URL", "")
    peer_key = os.environ.get("TRADE_VIEW_NEWS2DOUYIN_API_KEY", "").strip()
    if not (base_setting and peer_key and os.environ.get("TRADE_VIEW_API_KEY", "")):
        raise HTTPException(503, "尚未配置 News2Douyin 连接。请在 Trade View 服务端配置双方 API 密钥和 News2Douyin 地址。")
    base_url = _http_base(base_setting)
    if not base_url:
        raise HTTPException(503, "News2Douyin 服务地址无效。请输入 HTTP 或 HTTPS 地址。")
    params = {"start": start, "end": end, "limit": limit}
    if q and q.strip():
        params["q"] = q.strip()
    try:
        with requests.Session() as client:
            client.trust_env = False
            with client.get(
                f"{base_url}/api/v1/interop/news-events",
                params=params,
                headers={"Accept": "application/json", "X-API-Key": peer_key},
                timeout=(2, 5),
                allow_redirects=False,
                stream=True,
            ) as response:
                if response.status_code != 200:
                    raise HTTPException(502, "News2Douyin 未能返回事件。请检查对方服务和互通密钥。")
                body = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if len(body) + len(chunk) > _MAX_NEWS_BYTES:
                        raise HTTPException(502, "News2Douyin 返回的事件响应过大。请缩小查询范围。")
                    body.extend(chunk)
                result = json.loads(body)
    except requests.Timeout as exc:
        raise HTTPException(504, "News2Douyin 查询超时，请稍后再试。") from exc
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(502, "无法读取 News2Douyin 的事件响应。") from exc
    data = result.get("data") if isinstance(result, dict) and result.get("ok") is True else None
    fields = {"start": start, "end": end, "timezone": _TIMEZONE, "time_basis": "first_seen_at"}
    items = data.get("items") if isinstance(data, dict) else None
    if (not isinstance(items, list) or len(items) > limit
            or any(not isinstance(item, dict) for item in items)
            or any(data.get(key) != value for key, value in fields.items())
            or not isinstance(data.get("truncated"), bool)):
        raise HTTPException(502, "News2Douyin 返回了无效的事件响应。")
    public_url = _http_base(os.environ.get("TRADE_VIEW_NEWS2DOUYIN_PUBLIC_URL", ""))
    events = []
    for item in items:
        event = {name: item.get(name) for name in _NEWS_FIELDS}
        path = event["event_path"]
        if (public_url and isinstance(path, str) and path.startswith("/events/")
                and "\\" not in path and all(ord(char) > 32 for char in path)):
            event["event_url"] = public_url + path
        events.append(event)
    return ok_response({**fields, "items": events, "truncated": data["truncated"]})
