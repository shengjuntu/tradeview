"""Management-only historical policy workspace, separate from trade MCP and scheduled collection."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, SecretStr

from trade_view.comtrade.api.key_access import check_reveal_access
from trade_view.comtrade.services.secrets import (
    decrypt_secret,
    encrypt_secret,
    settings,
)
from trade_view.gta import client
from trade_view.gta.locations import LOCATIONS
from trade_view.server.routes.console import templates

API = "/api/v1/gta"
PRIVATE = {"Cache-Control": "no-store, private", "Referrer-Policy": "no-referrer"}
router = APIRouter()
_LOCK = RLock()


def _reply(payload):
    return JSONResponse({"ok": True, "data": payload}, headers=PRIVATE)


def _file(request):
    return Path(request.app.state.cfg.data_dir) / "gta" / "access.enc"


def _env():
    return os.getenv("TRADE_VIEW_GTA_API_KEY", "").strip() or os.getenv("GTA_API_KEY", "").strip()


def _access(request):
    with _LOCK:
        if key := _env():
            return "environment", key
        if key := getattr(request.app.state, "gta_temporary", ""):
            return "memory", key
        path = _file(request)
        if not path.exists():
            return "missing", ""
        try:
            key = decrypt_secret(path.read_text(encoding="ascii"))
        except (OSError, HTTPException, UnicodeError):
            key = ""
        return ("saved", key) if key else ("unreadable", "")


def _status(request):
    mode, key = _access(request)
    return {"mode": mode, "configured": bool(key), "can_save": bool(settings.app_secret_key)}


def _key(request):
    # Restrict quota-consuming actions to the same management boundary as key updates.
    check_reveal_access(request)
    mode, key = _access(request)
    if mode == "unreadable":
        raise HTTPException(409, "无法解密，请检查原 TRADE_VIEW_APP_SECRET_KEY。")
    if not key:
        raise HTTPException(409, "请先配置 GTA 数据源。")
    return _validate(key)


def _validate(key):
    if not key.isascii() or not key.isprintable() or " " in key or not 8 <= len(key) <= 512:
        raise HTTPException(422, "请检查 GTA 密钥的格式。")
    return key


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr
    persist: bool = False


@router.get("/gta", response_class=HTMLResponse, include_in_schema=False)
@router.get("/gta/", response_class=HTMLResponse, include_in_schema=False)
def page(request: Request):
    return templates.TemplateResponse(
        request,
        "gta.html",
        {
            "root": request.scope.get("root_path", "").rstrip("/"),
            "login": bool(os.getenv("TRADE_VIEW_API_KEY")),
            "places": LOCATIONS,
            "types": {name: label for name, (label, _) in client.TYPES.items()},
        },
        headers=PRIVATE,
    )


@router.get(API + "/settings")
def status(request: Request):
    return _reply(_status(request))


@router.put(API + "/settings")
def configure(request: Request, body: Credential):
    check_reveal_access(request)
    key = _validate(body.api_key.get_secret_value().strip())
    if _env():
        raise HTTPException(409, "当前由服务器环境变量提供密钥。")
    if body.persist and not settings.app_secret_key:
        raise HTTPException(409, "长期保存需要先配置 TRADE_VIEW_APP_SECRET_KEY。")
    usage = client.usage(key)
    with _LOCK:
        if body.persist:
            path = _file(request)
            tmp = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as handle:
                    tmp = Path(handle.name)
                    handle.write(encrypt_secret(key))
                tmp.replace(path)
            except OSError:
                raise HTTPException(500, "无法写入 GTA 密钥文件，请检查数据目录权限。") from None
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
            request.app.state.gta_temporary = ""
        else:
            request.app.state.gta_temporary = key
        return _reply({**_status(request), "usage": usage})


@router.delete(API + "/settings")
def clear(request: Request):
    check_reveal_access(request)
    with _LOCK:
        mode, _ = _access(request)
        if mode == "environment":
            raise HTTPException(409, "请在服务器环境中移除密钥。")
        if mode == "memory":
            request.app.state.gta_temporary = ""
        else:
            _file(request).unlink(missing_ok=True)
        return _reply(_status(request))


@router.post(API + "/usage")
def usage(request: Request):
    return _reply(client.usage(_key(request)))


@router.post(API + "/search")
def search(request: Request, body: client.Search):
    return _reply(client.search(_key(request), body))
