"""Render the TradeView console and its native HS workspace in one document."""
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
HS_TEMPLATES = WEB_DIR.parent.parent / "hs_catalog" / "templates"
templates = Jinja2Templates(directory=[str(WEB_DIR), str(HS_TEMPLATES)])
router = APIRouter(include_in_schema=False)


@router.get("/", response_class=HTMLResponse)
@router.get("/console", response_class=HTMLResponse)
@router.get("/console/", response_class=HTMLResponse)
@router.get("/static/index.html", response_class=HTMLResponse)
def console_index(request: Request):
    root = request.scope.get("root_path", "").rstrip("/")
    return templates.TemplateResponse(request, "index.html", {
        "root_path": root,
        "hs_base_path": f"{root}/hs-catalog",
        "tradeview_console_path": f"{root}/console",
        "hs_id_prefix": "hsw-",
    }, headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})
