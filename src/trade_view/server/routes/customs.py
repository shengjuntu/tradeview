"""Upload, review and archive manually exported China Customs files."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path as PathParameter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from trade_view.customs.ledger import CustomsLedger, RevisionConflict
from trade_view.customs.parser import MAX_FILE_BYTES, MAX_HEADER_ROW, Scope, parse
from trade_view.server.routes.console import templates

API = "/api/v1/customs/imports"
MAX_REQUEST_BYTES = MAX_FILE_BYTES + 24 * 1024
PREVIEW_SECONDS = 20 * 60
_BODY_TOO_LARGE = "上传文件超过 20 MB。"
_FALLBACK_TOKEN_KEY = secrets.token_bytes(32)
_TOKEN_PATTERN = re.compile(r"([1-9][0-9]{0,12})\.([0-9]{1,19})\.([a-f0-9]{64})\Z")
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
router = APIRouter()


class ImportScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str = Field(pattern=r"^[1-9][0-9]{3}(?:0[1-9]|1[0-2])$")
    flow_code: str = Field(pattern=r"^[MX]$")
    classification_code: str = Field(pattern=r"^(?:H[0-6]|CNHS[1-9][0-9]{3})$")
    partner_code: str = Field(pattern=r"^[0-9]{3}$")
    currency: str = Field(pattern=r"^(?:CNY|USD)$")
    hs_level: int = Field(ge=2, le=8)
    covered_codes: tuple[str, ...] = Field(default=(), max_length=500)
    amount_scale: int = Field(default=1, ge=1, le=100000000)


class ImportOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scope: ImportScope
    source_url: HttpUrl
    published_at: date | None = None
    mapping: dict[str, str] = Field(default_factory=dict, max_length=20)
    sheet: str | None = Field(default=None, max_length=31)
    header_row: int = Field(default=1, ge=1, le=MAX_HEADER_ROW)


def _require_admin(request: Request) -> None:
    key = os.environ.get("TRADE_VIEW_API_KEY", "")
    if key and not hmac.compare_digest(request.headers.get("x-api-key", "").encode(), key.encode()):
        raise HTTPException(401, "请提供 TradeView 管理 API Key。")
    if not key and os.environ.get("TRADE_VIEW_MCP_API_KEY"):
        raise HTTPException(503, "请先为海关导入设置 TradeView 管理 API Key。")


def _ledger(request: Request) -> CustomsLedger:
    return CustomsLedger(Path(request.app.state.cfg.data_dir) / "customs")


def _same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    if request.headers.get("sec-fetch-site") == "cross-site" or (origin and origin != expected):
        raise HTTPException(403, "请从 TradeView 本站提交海关文件。")


async def _upload(request: Request, *, confirming: bool = False):
    _same_origin(request)
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data;"):
        raise HTTPException(415, "请用 multipart/form-data 上传原表和导入选项。")
    content_length = request.headers.get("content-length", "")
    if content_length.isascii() and content_length.isdigit() and int(content_length[:14]) > MAX_REQUEST_BYTES:
        raise HTTPException(413, _BODY_TOO_LARGE)

    async def bounded_stream():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > MAX_REQUEST_BYTES:
                raise MultiPartException(_BODY_TOO_LARGE)
            yield chunk

    try:
        form = await MultiPartParser(request.headers, bounded_stream(), max_files=1, max_fields=2).parse()
    except MultiPartException as exc:
        status = 413 if exc.message == _BODY_TOO_LARGE else 422
        raise HTTPException(status, exc.message) from None

    try:
        file = form.get("file")
        metadata = form.get("metadata")
        token = form.get("token")
        required_fields = {"file", "metadata", "token"} if confirming else {"file", "metadata"}
        if (set(form) != required_fields or len(form.multi_items()) != len(required_fields)
                or not isinstance(file, UploadFile) or not isinstance(metadata, str)
                or len(metadata.encode("utf-8")) > 16 * 1024
                or (confirming and (not isinstance(token, str) or len(token) > 112))):
            raise HTTPException(422, "海关文件或导入选项缺失。")
        data = await file.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise HTTPException(413, _BODY_TOO_LARGE)
        if not data:
            raise HTTPException(422, "上传文件为空。")
        filename = Path((file.filename or "").replace("\\", "/")).name
        if not filename or len(filename) > 180 or any(ord(ch) < 32 for ch in filename):
            raise HTTPException(422, "请检查原表文件名。")
        try:
            options = ImportOptions.model_validate_json(metadata)
        except ValidationError as exc:
            fields = "、".join(".".join(map(str, error["loc"])) for error in exc.errors())
            raise HTTPException(422, f"请检查导入选项：{fields}") from None
        return data, filename, options, token
    finally:
        await form.close()


def _token_digest(data: bytes, filename: str, options: ImportOptions, expires: int, revision: int) -> str:
    metadata = [hashlib.sha256(data).hexdigest(), filename, options.model_dump(mode="json"), expires, revision]
    message = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    admin = os.environ.get("TRADE_VIEW_API_KEY", "")
    secret = hmac.digest(admin.encode(), b"tradeview/customs/import-preview/v1", "sha256") if admin else _FALLBACK_TOKEN_KEY
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _token_for(data: bytes, filename: str, options: ImportOptions, current: dict | None) -> str:
    expires = int(time.time()) + PREVIEW_SECONDS
    revision = current["revision_id"] if current else 0
    return f"{expires}.{revision}.{_token_digest(data, filename, options, expires, revision)}"


def _expected_revision(token: str, data: bytes, filename: str, options: ImportOptions) -> int | None:
    match = _TOKEN_PATTERN.fullmatch(token)
    if match:
        expires, revision = map(int, match.groups()[:2])
        if expires >= time.time() and hmac.compare_digest(match[3], _token_digest(data, filename, options, expires, revision)):
            return revision or None
    raise HTTPException(409, "预览已经过期，或原表和选项已改动。请重新预览。")


def _options_scope(options: ImportOptions):
    return Scope(**options.scope.model_dump())


def _parse(data: bytes, filename: str, options: ImportOptions):
    try:
        return parse(data, filename, _options_scope(options), options.mapping,
                     sheet=options.sheet, header_row=options.header_row)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _row_preview(row):
    return {
        "cmd_code": row.cmd_code,
        "amount": str(row.amount) if row.amount is not None else None,
        "quantity": str(row.quantity) if row.quantity is not None else None,
        "quantity_unit": row.quantity_unit,
        "secondary_quantity": str(row.secondary_quantity) if row.secondary_quantity is not None else None,
        "secondary_quantity_unit": row.secondary_quantity_unit,
        "source_row": row.source_row,
    }


def _response(data, status=200):
    return JSONResponse({"ok": True, "data": data}, status_code=status, headers=_NO_STORE)


@router.get("/customs", response_class=HTMLResponse, include_in_schema=False)
@router.get("/customs/", response_class=HTMLResponse, include_in_schema=False)
def customs_page(request: Request):
    root_path = request.scope.get("root_path", "").rstrip("/")
    return templates.TemplateResponse(request, "customs.html", {
        "root_path": root_path,
        "api_path": f"{root_path}{API}",
        "requires_key": bool(os.environ.get("TRADE_VIEW_API_KEY")),
    }, headers=_NO_STORE)


def _preview(ledger, data, filename, options):
    parsed = _parse(data, filename, options)
    current = ledger.current(parsed.scope)
    return _response({
        "token": _token_for(data, filename, options, current),
        "filename": filename,
        "sha256": hashlib.sha256(data).hexdigest(),
        "scope": asdict(parsed.scope),
        "source_url": str(options.source_url),
        "published_at": options.published_at.isoformat() if options.published_at else None,
        "row_count": len(parsed.rows),
        "rows": [_row_preview(row) for row in parsed.rows[:20]],
        "warnings": parsed.warnings,
        "mapping": parsed.mapping,
        "sheet": parsed.sheet,
        "header_row": parsed.header_row,
        "current": current,
    })


@router.post(f"{API}/preview", dependencies=[Depends(_require_admin)])
async def preview(request: Request):
    data, filename, options, _ = await _upload(request)
    return await run_in_threadpool(_preview, _ledger(request), data, filename, options)


def _commit(ledger, data, filename, options, token):
    expected = _expected_revision(token, data, filename, options)
    parsed = _parse(data, filename, options)
    try:
        item = ledger.commit(data, filename, parsed, expected_revision=expected,
                             source_url=str(options.source_url),
                             published_at=options.published_at.isoformat() if options.published_at else None)
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return _response(item, 200 if item.get("duplicate") else 201)


@router.post(f"{API}/commit", dependencies=[Depends(_require_admin)])
async def commit(request: Request):
    data, filename, options, token = await _upload(request, confirming=True)
    return await run_in_threadpool(_commit, _ledger(request), data, filename, options, token)


@router.get(API, dependencies=[Depends(_require_admin)])
def list_imports(
    request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 30,
    before: Annotated[int | None, Query(gt=0, le=2**63-1)] = None,
):
    items = _ledger(request).list(limit=limit + 1, before=before)
    next_before = items[limit - 1]["revision_id"] if len(items) > limit else None
    return _response({"items": items[:limit], "next_before": next_before})


@router.get(f"{API}/{{revision_id}}", dependencies=[Depends(_require_admin)])
def import_detail(request: Request, revision_id: Annotated[int, PathParameter(gt=0, le=2**63-1)]):
    item = _ledger(request).detail(revision_id)
    if item is None:
        raise HTTPException(404, "未找到海关导入版本。")
    return _response(item)


@router.get(f"{API}/{{revision_id}}/original", dependencies=[Depends(_require_admin)])
def original_file(request: Request, revision_id: Annotated[int, PathParameter(gt=0, le=2**63-1)]):
    location = _ledger(request).file(revision_id)
    if location is None:
        raise HTTPException(404, "未找到该版本的原表文件。")
    path, filename = location
    return FileResponse(path, filename=filename, media_type="application/octet-stream", headers=_NO_STORE)
