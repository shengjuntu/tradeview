"""Small, synchronous GTA Data V2 adapter. No crawler, raw record store or MCP relay."""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Literal

import requests
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .locations import LOCATIONS

BASE = "https://api.globaltradealert.org/api/"
TYPES = {
    "all": ("全部措施", []),
    "tariff": ("进口关税", [47]),
    "tariff_quota": ("进口关税配额", [44]),
    "export": ("出口限制合计", [18, 19, 20, 21, 35, 37, 39, 63, 69, 70, 74]),
    "export_tax": ("出口税", [18]),
    "ban": ("出口禁令", [19]),
    "licence": ("出口许可", [35]),
    "quota": ("出口配额及关税配额", [20, 21]),
    "defence": ("贸易救济", [51, 52, 53, 56, 58]),
}
LABELS = {
    "Import tariff": "进口关税",
    "Import tariff quota": "进口关税配额",
    "Export tax": "出口税",
    "Export ban": "出口禁令",
    "Export quota": "出口配额",
    "Export tariff quota": "出口关税配额",
    "Export licensing requirement": "出口许可",
    "Export-related non-tariff measure, nes": "其他出口非关税措施",
    "Foreign customer limit": "外国客户限制",
    "Safeguard": "保障措施",
    "Anti-dumping": "反倾销",
    "Anti-subsidy": "反补贴",
    "Anti-circumvention": "反规避",
    "Special safeguard": "特殊保障措施",
    "Import ban": "进口禁令",
    "Import licensing requirement": "进口许可",
    "Trade finance": "贸易融资",
    "Financial grant": "财政补助",
    "State loan": "政府贷款",
    "Export subsidy": "出口补贴",
}


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    end: date
    hs_code: str | None = Field(default=None, strict=True, pattern=r"^[0-9]{6}$")
    implementer: int | None = Field(default=None, strict=True)
    affected: int | None = Field(default=None, strict=True)
    category: str = "all"
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=10, ge=1, le=50)
    order: Literal["newest", "oldest"] = "newest"

    @model_validator(mode="after")
    def check(self):
        if self.start > self.end:
            raise ValueError("宣布起日不得晚于结束日")
        if self.category not in TYPES:
            raise ValueError("未知措施类型")
        if any(value is not None and value not in LOCATIONS for value in (self.implementer, self.affected)):
            raise ValueError("未知 GTA 经济体编号")
        if self.hs_code and self.hs_code.startswith("00"):
            raise ValueError("请输入有效的六位 HS 编码")
        return self

    def payload(self):
        filters = {"announcement_period": [self.start.isoformat(), self.end.isoformat()]}
        if self.hs_code:
            filters["affected_products"] = [int(self.hs_code)]
        for key in ("implementer", "affected"):
            value = getattr(self, key)
            if value is not None:
                filters[key] = [value]
        codes = TYPES[self.category][1]
        if codes:
            filters["intervention_types"] = codes
        return {
            "request_data": filters,
            "limit": self.page_size,
            "offset": (self.page - 1) * self.page_size,
            "sorting": "-date_announced" if self.order == "newest" else "date_announced",
        }


def upstream_error():
    return HTTPException(502, "GTA 返回的数据格式异常，请稍后重试。")


def _fetch(key, payload=None):
    # Fixed hosts and no redirects. Neither credential nor upstream exception bodies leave the server.
    url = BASE + ("v1/usage/" if payload is None else "v2/gta/data/")
    try:
        with requests.request(
            "GET" if payload is None else "POST",
            url,
            json=payload,
            stream=True,
            headers={"Authorization": "APIKey " + key, "Accept": "application/json"},
            timeout=(12, 45),
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                status, message = {
                    400: (422, "GTA 拒绝了查询条件，请检查日期、商品与地区。"),
                    401: (502, "GTA 密钥无效或已失效，请在数据源设置中更换。"),
                    403: (403, "GTA 未授权此项查询，请核对密钥权限和数据包。"),
                    429: (429, "GTA 请求频率或记录额度已达上限，请检查剩余额度后再试。"),
                }.get(response.status_code, (502, "未能读取 GTA，请稍后重试。"))
                raise HTTPException(status, message)
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > 20 * 1024 * 1024:
                    raise HTTPException(502, "返回数据过大，请减少每页条数或缩小范围。")
            return json.loads(data)
    except requests.Timeout:
        raise HTTPException(504, "GTA 请求超时。为节省额度，系统没有自动重试。") from None
    except requests.RequestException:
        raise HTTPException(502, "无法连接 GTA，请检查服务器网络。") from None
    except (ValueError, UnicodeError, RecursionError):
        raise upstream_error() from None


def usage(key):
    raw = _fetch(key)
    try:
        data = raw["usage"]["gta"]
        result = {"tier": data["tier"], "trial_window": data.get("trial_window")}
        if not isinstance(result["tier"], str):
            raise TypeError
        for window in ("daily", "weekly"):
            values = {k: data[window][k] for k in ("limit", "used", "remaining")}
            if any(v is not None and (type(v) is not int or v < 0) for v in values.values()):
                raise ValueError
            result[window] = values
        return result
    except (KeyError, TypeError, ValueError):
        raise upstream_error() from None


def _day(v):
    if not v:
        return None
    return date.fromisoformat(str(v)[:10]).isoformat()


def _places(rows):
    return [
        {"code": j["id"], "name": LOCATIONS.get(j["id"], j.get("name") or str(j["id"])), "iso": j.get("iso")}
        for j in (rows or [])
    ]


def _project(row):
    iid = int(row["intervention_id"])
    if iid <= 0:
        raise ValueError
    raw_type = row.get("intervention_type") or ""
    products = []
    for item in row.get("affected_products") or []:
        code = str(item["product_id"])
        if not re.fullmatch(r"[0-9]{1,6}", code):
            raise ValueError
        products.append(
            {
                "hs_code": code.zfill(6),
                "name": item.get("name") or "",
                **{k: item[k] for k in ("prior_level", "new_level", "unit") if item.get(k) is not None},
            }
        )
    flag = row.get("is_in_force")
    return {
        "id": iid,
        "act_id": row.get("state_act_id"),
        "title": row.get("state_act_title") or f"GTA {iid}",
        "url": f"https://globaltradealert.org/intervention/{iid}",
        "type": raw_type,
        "label": LABELS.get(raw_type, raw_type or "未分类"),
        "evaluation": row.get("gta_evaluation"),
        "announced": _day(row.get("date_announced")),
        "published": _day(row.get("date_published")),
        "implemented": _day(row.get("date_implemented")),
        "removed": _day(row.get("date_removed")),
        "edited": _day(row.get("last_edited") or row.get("last_updated")),
        "in_force": True if flag in (True, "1") else False if flag in (False, "0") else None,
        "implementers": _places(row.get("implementing_jurisdictions")),
        "affected": _places(row.get("affected_jurisdictions")),
        "affected_type": row.get("affected_jurisdictions_type"),
        "products": products,
    }


def search(key, spec):
    body = _fetch(key, spec.payload())
    # The live service returns a bare array. The published OpenAPI schema also documents an envelope.
    rows = body.get("results") if isinstance(body, dict) else body
    if not isinstance(rows, list) or len(rows) > spec.page_size:
        raise upstream_error()
    try:
        items = [_project(row) for row in rows]
    except (AttributeError, TypeError, ValueError, KeyError, OverflowError):
        raise upstream_error() from None
    return {
        "items": items,
        "page": spec.page,
        "page_size": spec.page_size,
        "may_have_more": (
            len(items) == spec.page_size
            if isinstance(body, list) or "next" not in body
            else bool(body.get("next"))
        ),
        "filters": spec.model_dump(mode="json"),
        "source": "Global Trade Alert",
    }
