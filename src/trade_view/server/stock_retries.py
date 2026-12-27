"""Reconcile the latest stock run with subsequent per-scope repair results."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trade_view.collection.client import normalize_date


class StockRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(min_length=1, max_length=128)
    stage: Literal["stock_basic", "calendar", "trade_cal", "daily", "daily_basic"]
    trade_date: str | None = None
    exchange: Literal["SSE", "SZSE", "BSE"] | None = None
    start_date: str | None = None
    end_date: str | None = None

    @field_validator("trade_date", "start_date", "end_date")
    @classmethod
    def valid_date(cls, value):
        return normalize_date(value) if value is not None else None

    @model_validator(mode="after")
    def valid_scope(self):
        if self.stage == "trade_cal":
            self.stage = "calendar"
        if self.trade_date and self.stage not in {"daily", "daily_basic"}:
            raise ValueError("交易日期仅适用于每日数据")
        if self.exchange and self.stage != "stock_basic":
            raise ValueError("交易所仅适用于股票清单")
        if self.start_date or self.end_date:
            if self.stage != "calendar" or not (self.start_date and self.end_date and self.start_date <= self.end_date):
                raise ValueError("交易日历需要有效的起止日期")
        return self


def _repaired_scope(item, payload):
    stage = item["stage"]
    if stage != payload["stage"]:
        return False
    if stage in {"daily", "daily_basic"}:
        return not payload.get("trade_date") or payload["trade_date"] == item.get("trade_date")
    if stage == "stock_basic":
        return item.get("exchange") in payload["exchanges"]
    return payload["start_date"] <= item["start_date"] <= item["end_date"] <= payload["end_date"]


def retry_items(jobs):
    """Every button refers to a recorded failure or an explicitly blocked stage."""
    pending = {}
    for job in jobs:
        payload, result = job["payload"] or {}, job["result"] or {}
        if not job["terminal"] or not result.get("stages"):
            continue
        if payload.get("stage"):
            pending = {key: item for key, item in pending.items() if not _repaired_scope(item, payload)}
        for stage in result["stages"]:
            name = stage["stage"]
            if stage["status"] not in {"partial", "failed", "blocked"}:
                continue
            if payload.get("stage") and name != payload["stage"]:
                continue
            failures = list(stage.get("failed_items", []))
            # A source outage can leave known open days unattempted. Its separate
            # continuation rechecks just the price/metrics stage and existing ledger.
            remaining = stage.get("pending_days") or (result.get("pending_days") if name == "daily" else 0)
            if stage.get("pending_dates"):
                failures.extend({"trade_date": day, "error": "前次任务暂停，该交易日尚待同步"}
                                for day in stage["pending_dates"])
            elif name in {"daily", "daily_basic"} and (remaining or not failures):
                failures.append({"trade_date": payload["trade_date"]} if payload.get("trade_date") else {})
            for scope in failures:
                details = {k: scope[k] for k in ("exchange", "trade_date", "start_date", "end_date") if scope.get(k)}
                key = (name, tuple(sorted(details.items())))
                pending[key] = {"job_id": job["job_id"], "stage": name, **details, "status": stage["status"],
                                "message": scope.get("error") or stage.get("error") or stage["message"]}
    return list(pending.values())


def retry_payload(req: StockRetryRequest, jobs):
    """Derive execution dates and exchanges from persisted, unresolved scopes."""
    selectors = req.model_dump(exclude_none=True)
    matches = [item for item in retry_items(jobs) if all(item.get(k) == v for k, v in selectors.items())]
    if req.stage in {"daily", "daily_basic"} and not req.trade_date:
        matches = [item for item in matches if not item.get("trade_date")]
    if not matches:
        return None
    result = next(job["result"] for job in jobs if job["job_id"] == req.job_id)
    payload = {"stage": req.stage, "start_date": result["start_date"], "end_date": result["end_date"]}
    if req.stage == "stock_basic":
        payload["exchanges"] = sorted({item["exchange"] for item in matches})
    elif req.stage == "calendar":
        payload.update(start_date=min(item["start_date"] for item in matches), end_date=max(item["end_date"] for item in matches))
    elif req.trade_date:
        payload["trade_date"] = req.trade_date
    return payload
