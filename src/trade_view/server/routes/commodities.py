"""Read-only access to native PriceDB series and the latest revision of their observations."""
from __future__ import annotations

import json
import math
import os
from datetime import date
from typing import Annotated, Literal

import requests
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from trade_view.server.routes.interop import _http_base
from trade_view.server.utils import ok_response

router = APIRouter()
_DEFAULT_PRODUCTS = {'copper': ['ak.fut:CU', 'ak.spot:CU', 'wb:copper']}
_MAX_BYTES = 2 * 1024 * 1024
_MAX_LIMIT = 200
_META_FIELDS = ('series_id', 'source', 'code', 'field', 'name', 'unit', 'freq', 'category',
                'exchange', 'first_date', 'last_date', 'n_obs')


def latest_only(vintage: Literal['latest'] = 'latest', as_of: str | None = None) -> str:
    if as_of is not None:
        raise HTTPException(422, 'PriceDB 按统计期提供最新修订值，尚不支持 as_of 历史快照。')
    return vintage


def _read(path: str, params: dict):
    if not os.getenv("TRADE_VIEW_PRICEDB_BASE_URL"):
        from trade_view.pricedb.main import api_series, api_wide, _sanitize
        reader = {"/api/series": api_series, "/api/wide": api_wide}[path]
        return _sanitize(reader(**params))
    base = _http_base(os.environ.get('TRADE_VIEW_PRICEDB_BASE_URL', ''))
    if not base:
        raise HTTPException(503, '请在 TradeView 服务端配置有效的 TRADE_VIEW_PRICEDB_BASE_URL。')
    try:
        with requests.Session() as client:
            client.trust_env = False
            with client.get(base + path, params=params, headers={'Accept': 'application/json'},
                            stream=True, allow_redirects=False, timeout=(2, 8)) as response:
                if response.status_code != 200:
                    raise HTTPException(502, 'PriceDB 未能返回数据。')
                body = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    if len(body) + len(chunk) > _MAX_BYTES:
                        raise HTTPException(502, 'PriceDB 响应过大，请缩小查询范围。')
                    body.extend(chunk)
                return json.loads(body)
    except requests.Timeout as exc:
        raise HTTPException(504, 'PriceDB 查询超时。') from exc
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(502, '无法读取 PriceDB 响应。') from exc


def _catalog(**filters) -> list[dict]:
    rows = _read('/api/series', filters)
    if not isinstance(rows, list) or len(rows) > filters['limit']:
        raise HTTPException(502, 'PriceDB 返回了无效的序列目录。')
    items = []
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(key), str) and row[key]
                for key in ('series_id', 'source', 'code', 'field', 'freq')):
            raise HTTPException(502, 'PriceDB 序列缺少标识、字段或频率。')
        if row['series_id'] != f"{row['source']}:{row['code']}.{row['field']}":
            raise HTTPException(502, 'PriceDB 序列标识与来源、代码或字段不一致。')
        for key in ('first_date', 'last_date'):
            value = row.get(key)
            if value is not None:
                try:
                    if date.fromisoformat(value).isoformat() != value:
                        raise ValueError(value)
                except (TypeError, ValueError) as exc:
                    raise HTTPException(502, 'PriceDB 目录中的覆盖日期无效。') from exc
        items.append({key: row.get(key) for key in _META_FIELDS})
    return items


def _product_series(request: Request, product_id: str, q: str | None, source: str | None) -> tuple[list[dict], str]:
    settings = request.app.state.cfg.raw.get('commodities', {})
    products = settings.get('products', {}) if isinstance(settings, dict) else None
    if not isinstance(products, dict):
        raise HTTPException(503, '请检查 commodities.products 商品映射配置。')
    products = {**_DEFAULT_PRODUCTS, **products}
    keys = products.get(product_id, [])
    if not isinstance(keys, list) or len(keys) > 12 or not all(
            isinstance(key, str) and len(key) <= 128 and key.count(':') == 1 and all(key.split(':')) for key in keys):
        raise HTTPException(503, '商品映射必须为最多 12 个 PriceDB 来源:代码。')
    if not keys:
        return [], 'unmapped'
    items = []
    for key in dict.fromkeys(keys):
        native_source, code = key.split(':')
        if source and native_source != source:
            continue
        rows = _catalog(q=key + '.', source=native_source, limit=_MAX_LIMIT + 1)
        if len(rows) > _MAX_LIMIT:
            raise HTTPException(502, 'PriceDB 返回的单项商品字段过多。')
        for row in rows:
            if row['source'] == native_source and row['code'].casefold() == code.casefold():
                if not q or any(q.casefold() in str(row[k] or '').casefold() for k in ('series_id', 'name', 'code')):
                    items.append(row)
    return sorted(items, key=lambda row: row['series_id']), 'mapped'


@router.get('/series')
def series(request: Request, product_id: Annotated[str | None, Query(pattern=r'^[a-z0-9][a-z0-9_-]{0,63}$')] = None,
           q: Annotated[str | None, Query(max_length=120)] = None,
           source: Annotated[str | None, Query(max_length=80)] = None,
           limit: Annotated[int, Query(ge=1, le=_MAX_LIMIT)] = 100,
           vintage: str = Depends(latest_only)):
    events_url = None
    mapping_state = None
    if product_id:
        items, mapping_state = _product_series(request, product_id, q, source)
        public_url = _http_base(os.environ.get('TRADE_VIEW_NEWS2DOUYIN_PUBLIC_URL', ''))
        if public_url:
            events_url = f'{public_url}/commodities/{product_id}/events'
    else:
        items = _catalog(q=q, source=source, limit=limit + 1)
    return ok_response({'product_id': product_id, 'mapping_state': mapping_state, 'vintage': vintage, 'items': items[:limit],
                        'truncated': len(items) > limit, 'events_url': events_url})


@router.get('/observations')
def observations(series_id: Annotated[str, Query(min_length=5, max_length=160, pattern=r'^[^:,\s]+:[^,\s]+\.[^,\s]+$')],
                 start: date, end: date, vintage: str = Depends(latest_only)):
    span = (end - start).days + 1
    if not 1 <= span <= 3660:
        raise HTTPException(422, '统计期须按起止顺序，含首尾最多 3660 天。')
    rows = _catalog(source=series_id.partition(':')[0], q=series_id, limit=_MAX_LIMIT + 1)
    metadata = next((row for row in rows if row['series_id'] == series_id), None)
    if metadata is None:
        if len(rows) > _MAX_LIMIT:
            raise HTTPException(502, 'PriceDB 目录匹配范围过大，无法确认该序列。')
        raise HTTPException(404, 'PriceDB 目录中没有该序列。')
    wide = _read('/api/wide', {'ids': series_id, 'start': start.isoformat(), 'end': end.isoformat(),
                               'align': 'raw', 'transform': 'none'})
    items = _observations(wide, series_id, start, end)
    has_values = any(row['value'] is not None for row in items)
    return ok_response({'series_id': series_id, 'metadata': metadata, 'start': start, 'end': end,
                        'vintage': vintage, 'availability': 'available' if has_values else 'no_data',
                        'items': items})


def _observations(wide, series_id: str, start: date, end: date) -> list[dict]:
    invalid = HTTPException(502, 'PriceDB 返回的报价与请求的序列、日期或数值不匹配。')
    if not isinstance(wide, dict) or not isinstance(wide.get('dates'), list) or not isinstance(wide.get('series'), list):
        raise invalid
    dates, values = wide['dates'], wide['series']
    if not dates and not values:
        return []
    if len(values) != 1 or not isinstance(values[0], dict) or values[0].get('id') != series_id:
        raise invalid
    data = values[0].get('data')
    if not isinstance(data, list) or not dates or len(data) != len(dates) or len(dates) > (end - start).days + 1:
        raise invalid
    previous = None
    items = []
    for raw_date, value in zip(dates, data):
        try:
            day = date.fromisoformat(raw_date)
        except (ValueError, TypeError) as exc:
            raise invalid from exc
        if (raw_date != day.isoformat() or not start <= day <= end or previous is not None and day <= previous
                or value is not None and (type(value) not in (int, float) or not math.isfinite(value))):
            raise invalid
        previous = day
        items.append({'date': raw_date, 'value': value})
    return items
