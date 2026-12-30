"""Render the TradeView console and its native HS workspace in one document."""
import os
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from trade_view.gta import client
from trade_view.gta.locations import LOCATIONS
from trade_view.tariffs import wits, wto

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
HS_TEMPLATES = WEB_DIR.parent.parent / "hs_catalog" / "templates"
templates = Jinja2Templates(directory=[str(WEB_DIR), str(HS_TEMPLATES)])
router = APIRouter(include_in_schema=False)


@router.get("/", response_class=HTMLResponse)
@router.get("/console", response_class=HTMLResponse)
@router.get("/console/", response_class=HTMLResponse)
@router.get("/static/index.html", response_class=HTMLResponse)
def console_index(request: Request):
    return render_console(request)


def render_console(request: Request, trade_entry: str = ""):
    root = request.scope.get("root_path", "").rstrip("/")
    return templates.TemplateResponse(request, "index.html", {
        "root_path": root,
        "hs_base_path": f"{root}/hs-catalog",
        "tradeview_console_path": f"{root}/console",
        "hs_id_prefix": "hsw-",
        "trade_entry": trade_entry,
        "requires_key": bool(os.environ.get("TRADE_VIEW_API_KEY")),
        "places": LOCATIONS,
        "types": {key: title for key, (title, _) in client.TYPES.items()},
        "markets": wits.MARKETS,
        "portal": wto.PORTAL,
    }, headers={"Cache-Control": "private, no-store" if trade_entry else "no-cache", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})
