"""Same-origin interface to the separately deployed Comtrade collector."""
import os
import re

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

from trade_view.comtrade.api.key_access import PRIVATE_RESPONSE, check_reveal_access

router = APIRouter()
READ = {"health", "dashboard", "settings", "availability", "reporters", "tasks", "files"}
WRITE = {"settings/api-key", "settings/test-api-key", "metadata/availability/sync",
         "tasks/generate", "tasks/start", "tasks/pause", "tasks/retry"}


def _external_api():
    return os.getenv("TRADE_VIEW_COMTRADE_URL", "http://127.0.0.1:18761").rstrip("/") + "/api"


def _safe_settings(data):
    # Older standalone collectors only expose a configured flag. Do not relay
    # arbitrary fields from upstream settings or infer visibility from that flag.
    result = {key: data[key] for key in (
        "daily_limit", "safety_reserve", "max_records_per_call", "requests_per_second",
        "timeout_seconds", "max_task_attempts",
    ) if type(data.get(key)) in (int, float)}
    present = data.get("api_key_configured") is True
    state = data.get("api_key_state")
    result.update(api_key_configured=present,
                  api_key_state=state if state in ("saved", "unreadable", "missing") else ("saved" if present else "missing"),
                  api_key_reveal_supported=data.get("api_key_reveal_supported") is True)
    if state == "unreadable":
        result["api_key_message"] = "外置采集器无法解密已保存的订阅密钥，请检查该服务的加密配置。"
    return result


@router.post("/settings/api-key/reveal")
async def reveal_external_key(request: Request):
    check_reveal_access(request)
    base = _external_api()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=4), trust_env=False) as client:
            # Never forward Trade-View credentials, incoming query parameters
            # or a user-provided body to the external secret-management API.
            info = await client.get(base + "/settings")
            info.raise_for_status()
            settings = info.json()
            if not isinstance(settings, dict) or settings.get("api_key_reveal_supported") is not True:
                raise HTTPException(409, "外置采集器的当前版本不支持查看已保存的密钥。", headers=PRIVATE_RESPONSE)
            reply = await client.post(base + "/settings/api-key/reveal", json={})
            if not reply.is_success:
                errors = {404: "外置采集器尚未保存密钥或当前版本不支持查看。",
                          401: "外置采集器要求授权，请在该服务核对密钥。",
                          403: "外置采集器拒绝显示密钥，请在该服务核对密钥。",
                          409: "外置采集器无法显示密钥，请检查该服务的加密配置。"}
                raise HTTPException(reply.status_code if reply.status_code in errors else 502,
                                    errors.get(reply.status_code, "外置采集器未返回密钥。"), headers=PRIVATE_RESPONSE)
            data = reply.json()
            key = data.get("api_key") if isinstance(data, dict) else None
            if not isinstance(key, str) or not key.strip():
                raise ValueError("missing key")
            return JSONResponse({"api_key": key}, headers=PRIVATE_RESPONSE)
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "外置采集器未返回可用的密钥信息。", headers=PRIVATE_RESPONSE) from None


@router.get("/observations")
def local_observations_required():
    raise HTTPException(409, "贸易数据查询需要内置采集器。请取消 TRADE_VIEW_COMTRADE_URL，将 TRADE_VIEW_COMTRADE_DATA_DIR 指向采集数据目录后重启。")


@router.api_route("/{operation:path}", methods=["GET", "POST"])
async def forward(operation: str, request: Request):
    download = re.fullmatch(r"files/[0-9]+/download", operation)
    split = re.fullmatch(r"tasks/[0-9]+/split-by-flow", operation)
    if request.method == "GET":
        allowed = operation in READ or download
    else:
        allowed = operation in WRITE or split
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "请提交 JSON 请求")
    if not allowed:
        raise HTTPException(404)
    base = _external_api()
    client = httpx.AsyncClient(timeout=httpx.Timeout(180, connect=4), trust_env=False)
    async def close():
        await client.aclose()
    try:
        outgoing = client.build_request(request.method, base + "/" + operation,
            params=request.query_params.multi_items(), content=await request.body(),
            headers={"Content-Type": "application/json"})
        response = await client.send(outgoing, stream=True)
        if download and response.is_success:
            return StreamingResponse(response.aiter_bytes(), media_type="application/octet-stream",
                headers={"Content-Disposition": response.headers.get("content-disposition", "attachment")},
                background=BackgroundTask(close))
        body = await response.aread()
        await close()
        if operation in {"settings", "settings/api-key", "settings/test-api-key"}:
            # An external validation error may echo the submitted body.
            if not response.is_success:
                raise HTTPException(response.status_code, "外置采集器拒绝了本次密钥设置请求。")
            try:
                data = response.json()
            except ValueError:
                data = None
            if not isinstance(data, dict):
                raise HTTPException(502, "外置采集器未返回有效的设置结果。")
            if operation == "settings":
                return JSONResponse(_safe_settings(data))
            if operation == "settings/api-key":
                if data.get("saved") is not True:
                    raise HTTPException(502, "外置采集器未确认保存密钥。")
                return JSONResponse({"saved": True, "api_key_configured": True})
            if data.get("ok") is not True:
                raise HTTPException(502, "外置采集器未确认密钥认证结果。")
            return JSONResponse({"ok": True, "message": "外置采集器已确认密钥认证通过"})
        if operation == "dashboard" and response.is_success:
            # The scheduler here belongs to the external process, including on older deployments.
            try:
                result = response.json()
            except ValueError:
                result = None
            if isinstance(result, dict):
                return JSONResponse({**result, "collector_mode": "external"}, status_code=response.status_code)
        return Response(body, status_code=response.status_code, media_type="application/json")
    except httpx.HTTPError:
        await close()
        raise HTTPException(503, "无法连接全球贸易采集器，请检查服务状态和 TRADE_VIEW_COMTRADE_URL")
