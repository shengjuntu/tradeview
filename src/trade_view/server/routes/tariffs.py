"""Interactive tariff history. No polling or credential forwarding."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import date
from pathlib import Path
from tempfile import TemporaryFile
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from trade_view.comtrade.api.key_access import (
    check_management_access,
    check_reveal_access,
)
from trade_view.comtrade.db.database import get_db
from trade_view.tariffs import discovery, discovery_runtime, monitor, store, wits, wto

from .console import templates

API = "/api/v1/tariffs"
PRIVATE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}
router = APIRouter()


def _root(request):
    return Path(request.app.state.cfg.data_dir)


def reply(func, *args, **kwargs):
    try:
        data = func(*args, **kwargs)
    except wits.UpstreamError as exc:
        raise HTTPException(502, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:280]) from None
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "关税库暂不可用，请检查磁盘或稍后重试") from None
    return JSONResponse({"ok": True, "data": data}, headers=PRIVATE)


class Series(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reporter: str = Field(pattern=r"^[A-Za-z0-9]{3}$")
    partner: str = Field(default="000", pattern=r"^[A-Za-z0-9]{3}$")
    hs_code: str = Field(pattern=r"^[0-9]{6}$")
    method: Literal["reported", "aveestimated"] = "reported"
    force: bool = False


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha: str = Field(pattern="^[a-f0-9]{64}$")
    release: str = Field(pattern="^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    unit: Literal["fraction", "percent"]
    mapping: dict[str, StrictInt]


@router.get("/tariffs", include_in_schema=False)
@router.get("/tariffs/", include_in_schema=False)
def page(request: Request):
    return templates.TemplateResponse(
        request,
        "tariffs.html",
        {
            "root": request.scope.get("root_path", "").rstrip("/"),
            "markets": wits.MARKETS,
            "portal": wto.PORTAL,
            "login": bool(os.environ.get("TRADE_VIEW_API_KEY")),
        },
        headers=PRIVATE,
    )


@router.get(API + "/catalogue")
def catalogue(request: Request):
    return reply(store.catalogue, _root(request))


@router.get(API + "/history")
def history(
    request: Request,
    reporter: str = Query(pattern="^[A-Za-z0-9]{3}$"),
    partner: str = Query("000", pattern="^[A-Za-z0-9]{3}$"),
    hs_code: str = Query(pattern="^[0-9]{6}$"),
    method: Literal["reported", "aveestimated"] = "reported",
    start: int = Query(1988, ge=1900, le=2099),
    end: int = Query(2099, ge=1900, le=2099),
    batch: int | None = Query(None, gt=0, lt=2**63),
    page: int = Query(1, ge=1, le=1000000),
):
    if start > end:
        raise HTTPException(422, "起始年份不能晚于结束年份")
    try:
        r, p = wits.area(reporter), wits.area(partner)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return reply(
        store.history, _root(request), r, p, hs_code, method, start, end, batch, page
    )


@router.post(API + "/wits")
def refresh(request: Request, body: Series):
    check_reveal_access(request)
    return reply(
        store.sync,
        _root(request),
        body.reporter.upper(),
        body.partner.upper(),
        body.hs_code,
        body.method,
        force=body.force,
    )


@router.post(API + "/wto/{operation}")
async def upload(
    request: Request,
    operation: Literal["preview", "commit"],
    member: str = Query("", max_length=380),
    header_row: int = Query(1, ge=1, le=50),
):
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/octet-stream"
    ):
        raise HTTPException(415, "请以二进制文件上传")
    check_management_access(request)
    name = Path(
        unquote(request.headers.get("X-Filename", "")).replace(chr(92), "/")
    ).name
    if not name or len(name) > 240 or any(ord(ch) < 32 for ch in name):
        raise HTTPException(422, "请选择有效的文件")
    options = []
    if operation == "commit":
        try:
            options = [
                Options.model_validate(
                    json.loads(request.headers.get("X-Import-Options", ""))
                ).model_dump()
            ]
        except (ValueError, ValidationError, RecursionError):
            raise HTTPException(422, "请先预览并完成批次日期和字段映射") from None
    sha = hashlib.sha256()
    with TemporaryFile() as f:
        async for block in request.stream():
            if f.tell() + len(block) > wto.FILE_LIMIT:
                raise HTTPException(413, "文件超过 256 MiB，请先分表")
            sha.update(block)
            if block:
                await run_in_threadpool(f.write, block)
        args = [f, name, member, header_row, sha.hexdigest(), *options]
        if operation == "preview":
            return await run_in_threadpool(reply, wto.preview, *args)
        return await run_in_threadpool(reply, wto.commit, _root(request), *args)


class Watch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reporter: str = Field(pattern=r"^[A-Za-z0-9]{3}$")
    partner: str = Field(pattern=r"^[A-Za-z0-9]{3}$")
    hs_code: str = Field(pattern=r"^[0-9]{6}$")
    mode: Literal["auto", "force", "local"] = "auto"


@router.post(API + "/monitor")
def monitor_snapshot(request: Request, body: Watch):
    check_reveal_access(request)
    return reply(monitor.snapshot, _root(request), **body.model_dump())


@router.get(API + "/context")
def market_context(
    request: Request,
    day: Annotated[date, Query(ge=date(1900, 1, 1), le=date(2099, 12, 31))],
    db: Annotated[Session, Depends(get_db)],
    reporter: str = Query(pattern=r"^[A-Za-z0-9]{3}$"),
    hs_code: str = Query(pattern=r"^[0-9]{6}$"),
    product: str = Query(min_length=2, max_length=60),
    edition: str = Query("", max_length=800),
):
    check_management_access(request)
    return reply(
        monitor.context,
        db,
        request.app.state.company_graph_engine.repo,
        reporter,
        hs_code,
        edition,
        day,
        product,
        request.app.state.comtrade_external,
    )


class ScanControl(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["start", "pause", "resume", "retry"]
    mode: Literal["local", "common", "custom", "all"] = "local"
    year: int = 0
    period: int = 0
    codes: list[str] = Field(default_factory=list, max_length=250)


@router.post(API + "/discovery")
def scan_control(request: Request, body: ScanControl):
    check_reveal_access(request)
    result = reply(discovery_runtime.control, _root(request), **body.model_dump())
    request.app.state.discovery_worker.wake()
    return result


@router.get(API + "/discovery")
def scan_feed(
    request: Request,
    source: Literal["all", "WTO", "WITS"] = "all",
    reporter: str = Query("", pattern=r"^(?:[A-Za-z0-9]{3})?$"),
    direction: int = Query(0, ge=-1, le=1),
    hs: str = Query("", pattern=r"^[0-9]{0,6}$"),
    minimum: float = Query(0, ge=0, le=1e9),
    china: bool = False,
    page: int = Query(1, ge=1, le=100000),
    order: Literal["recent", "delta", "size", "soon"] = "recent",
):
    check_management_access(request)
    return reply(
        discovery.report,
        _root(request),
        source,
        reporter,
        direction,
        hs,
        minimum,
        china,
        page,
        order,
    )


@router.get(API + "/discovery/{identity}")
def scan_detail(
    request: Request,
    identity: str,
    page: int = Query(1, ge=1, le=100000),
    hs: str = Query("", pattern=r"^[0-9]{0,6}$"),
):
    check_management_access(request)
    return reply(discovery.detail, _root(request), identity, page, hs)
