"""Browser and HTTP API for the local catalog."""

from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, StrictBool, StrictStr

from . import __version__
from .classification import ClassificationUnavailable, classification_status, classify
from .database import init_db, stats, use_data_dir
from .fetcher import MAX_REFERENCE_BYTES, normalize_version
from .llm import LLMError
from .service import build, children, get_code, roots, search_codes, tree

BASE = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app):
    with use_data_dir(app.state.catalog_data_dir):
        await run_in_threadpool(init_db)
    yield


router = APIRouter()
templates = Jinja2Templates(directory=str(BASE / "templates"))


def console_home(request: Request) -> RedirectResponse:
    """Keep the old TradeView entry and its trade filters as a console bookmark."""
    fields = {"reporter_code", "partner_code", "flow_code", "period_from",
              "period_to", "hs_code", "hs_version"}
    query = urlencode([(name, value) for name, value in request.query_params.multi_items()
                       if name in fields])
    root = request.scope.get("root_path", "").rstrip("/")
    return RedirectResponse(f"{root}/console{'?' + query if query else ''}#hs-catalog")


def standalone_home(request: Request):
    return templates.TemplateResponse(request, "index.html", {
        "hs_base_path": request.scope.get("root_path", "").rstrip("/"),
        "tradeview_console_path": "", "hs_id_prefix": "",
    })


@router.get("/api/search")
def api_search(q: str = Query("", max_length=256), version: str = "H6", limit: int = 100,
               offset: int = Query(0, ge=0)):
    rows, total = search_codes(q, version, min(max(limit, 1), 500), offset=offset)
    return {"total": total, "returned": len(rows), "offset": offset,
            "truncated": offset + len(rows) < total, "results": [dict(row) for row in rows]}


@router.get("/api/code/{code}")
def api_code(code: str, version: str = "H6"):
    row = get_code(code, version)
    if not row:
        raise HTTPException(404, "Code not found")
    return dict(row)


@router.get("/api/roots")
def api_roots(version: str = "H6"):
    return [dict(row) for row in roots(version)]


@router.get("/api/children/{code}")
def api_children(code: str, version: str = "H6"):
    return [dict(row) for row in children(code, version)]


@router.get("/api/tree/{code}")
def api_tree(code: str, version: str = "H6", depth: int = 3):
    result = tree(code, version, min(max(depth, 1), 8))
    if not result:
        raise HTTPException(404, "Code not found")
    return result


def _validate_origin(request):
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Build requests must come from this site")


def _build_response(version, **options):
    try:
        return build(version, **options)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"UN Comtrade download failed: {exc}. Try importing a local JSON file.") from exc


@router.post("/api/build/{version}")
def api_build(version: str, request: Request):
    _validate_origin(request)
    cache_dir = request.app.state.reference_dir
    if cache_dir is not None and version.strip().upper() == "H6":
        from trade_view.comtrade.services.hs_reference import (
            REFERENCE_BASE, ReferenceUnavailable, load_reference,
        )

        try:
            load_reference("H6", cache_dir)
        except ReferenceUnavailable as exc:
            raise HTTPException(502, f"{exc} 可导入官方 H6 JSON 文件。") from exc
        return _build_response(
            "H6", file=cache_dir / "H6.json", source=f"{REFERENCE_BASE}/H6.json", official=True,
        )
    return _build_response(version)


@router.post("/api/import/{version}")
async def api_import(version: str, request: Request,
                     filename: str = Query("reference.json", min_length=1, max_length=255)):
    _validate_origin(request)
    try:
        version = normalize_version(version)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type not in {"application/json", "application/octet-stream"}:
        raise HTTPException(415, "Upload a JSON file")
    length = request.headers.get("content-length", "")
    if length.isascii() and length.isdigit() and (len(length) > 12 or int(length) > MAX_REFERENCE_BYTES):
        raise HTTPException(413, "Reference file exceeds the 32 MiB limit")
    name = filename.replace("\\", "/").rsplit("/", 1)[-1] or "reference.json"
    size = 0
    temporary = None
    try:
        with NamedTemporaryFile(suffix=".json", delete=False) as output:
            temporary = Path(output.name)
            async for block in request.stream():
                size += len(block)
                if size > MAX_REFERENCE_BYTES:
                    raise HTTPException(413, "Reference file exceeds the 32 MiB limit")
                output.write(block)
        return await run_in_threadpool(_build_response, version, file=temporary, source=f"upload:{name}")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@router.get("/api/info")
def api_info():
    versions, counts = stats()
    return {"versions": [dict(row) for row in versions], "counts": counts}


class ProductInput(BaseModel):
    description: str = Field(min_length=1, max_length=4000)
    answers: dict[str, StrictStr | StrictBool] = Field(default_factory=dict)


@router.get("/api/classification/status")
def api_classification_status():
    return classification_status()


@router.post("/api/classification")
def api_classify(product: ProductInput, request: Request):
    _validate_origin(request)
    try:
        return classify(product.description, product.answers)
    except ClassificationUnavailable as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc


def create_app(*, data_dir: Path | None = None, reference_dir: Path | None = None,
               embedded: bool = False):
    catalog = FastAPI(title="HS Catalog Builder", version=__version__, lifespan=lifespan)
    catalog.state.catalog_data_dir = data_dir
    catalog.state.reference_dir = reference_dir

    if data_dir is not None:
        @catalog.middleware("http")
        async def use_catalog_directory(request, call_next):
            with use_data_dir(data_dir):
                return await call_next(request)

    catalog.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
    if not embedded:
        catalog.add_api_route("/", standalone_home, response_class=HTMLResponse,
                              include_in_schema=False)
    catalog.include_router(router)
    return catalog


app = create_app()
