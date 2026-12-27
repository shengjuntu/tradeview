"""Capability-aware continuous-sync controls for an external Comtrade collector."""
import os

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from trade_view.comtrade.api.key_access import check_same_origin

router = APIRouter(prefix="/sync")


async def _remote(operation, request):
    base = os.environ["TRADE_VIEW_COMTRADE_URL"].rstrip("/") + "/api/"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=4), trust_env=False) as client:
            if request.method == "POST":
                response = await client.post(base + "sync/" + operation, json={})
            else:
                response = await client.get(base + "sync/status")
            if response.status_code in (404, 405, 501):
                if operation != "status":
                    raise HTTPException(409, "外置采集器需要升级才能运行持续同步。")
                # Older standalone collectors still support the masked key setting.
                old = await client.get(base + "settings")
                old.raise_for_status()
                fields = old.json()
                if not isinstance(fields, dict):
                    raise ValueError("unrecognized settings")
                has_key = bool(fields.get("api_key_configured"))
                return {"supported": False, "collector_mode": "external", "phase": "unsupported",
                        "enabled": False, "api_key_configured": has_key,
                        "api_key_state": fields.get("api_key_state") or ("saved" if has_key else "missing"),
                        "api_key_reveal_supported": fields.get("api_key_reveal_supported") is True}
            if response.status_code in (401, 403, 409):
                raise HTTPException(response.status_code, "外置采集器拒绝本次操作，请检查密钥和同步状态。")
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool) or "phase" not in data:
                raise ValueError("unrecognized sync response")
            # Forward only public summary fields; remote plugins may add private configuration.
            fields = ("enabled", "has_started", "phase", "worker_running", "collector_version", "catalog_refreshing",
                      "last_catalog_sync", "next_catalog_sync", "catalog_error", "scheduler_error",
                      "catalog_reporters", "catalog_datasets", "catalog_latest_period", "covered_reporters",
                      "completed_datasets", "completed_records", "latest_period", "earliest_period", "next_period",
                      "active_period", "active_reporter", "api_calls_today", "planned_limit", "quota_resets_at",
                      "retry_ready", "retry_waiting", "next_retry_at", "failed_count", "pending_count", "gate_until",
                      "api_key_configured", "api_key_state", "api_key_message", "api_key_reveal_supported")
            return {**{key: data[key] for key in fields if key in data}, "supported": data.get("supported", True),
                    "collector_mode": "external"}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "无法读取外置采集器状态，请检查服务与 TRADE_VIEW_COMTRADE_URL。") from None


@router.get("/status")
async def status(request: Request):
    return await _remote("status", request)


@router.post("/start", dependencies=[Depends(check_same_origin)])
async def start(request: Request):
    return await _remote("start", request)


@router.post("/pause", dependencies=[Depends(check_same_origin)])
async def pause(request: Request):
    return await _remote("pause", request)
