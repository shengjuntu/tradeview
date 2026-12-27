"""Synchronize research needs in the background and expose their observed states."""
from __future__ import annotations

import logging
import os
import re
from threading import Event, Thread
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from trade_view.comtrade.api.key_access import check_same_origin
from trade_view.server.routes.console import templates

LOG = logging.getLogger(__name__)
API = "/api/v1/trade-needs"
STATUS_PREFIX = API + "/status/"
NEED_ID = r"[a-f0-9]{64}"
PAGE = "/trade-needs/"
PRIVATE = {"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"}
router = APIRouter()


class TradeNeedsWorker:
    """Wake the same polling loop from the admin page or its periodic timer."""
    def __init__(self, sync, interval=15):
        self.sync = sync
        self._interval = interval
        self._trigger = Event()
        self._stopping = Event()
        self._thread: Thread | None = None

    def start(self):
        if not self.sync.enabled or (self._thread is not None and self._thread.is_alive()):
            return
        self._stopping.clear()
        self._trigger.clear()
        self._thread = Thread(target=self._run, name="trade-needs-sync", daemon=True)
        self._thread.start()

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive() and not self._stopping.is_set()

    def wake(self):
        if not self.running or not self.sync.enabled:
            return False
        self._trigger.set()
        return True

    def stop(self):
        self._stopping.set()
        self._trigger.set()
        if self._thread is not None:
            self._thread.join(timeout=20)
            if self._thread.is_alive():
                LOG.warning("Trade needs worker is still completing its current pass during shutdown")

    def _run(self):
        forced = False
        while not self._stopping.is_set():
            try:
                self.sync.run_once(force=forced, stop=self._stopping.is_set)
            except Exception as exc:
                LOG.error("Trade needs worker pass failed (%s)", type(exc).__name__)
            forced = self._trigger.wait(self._interval)
            self._trigger.clear()


def is_status_path(path):
    return path.startswith(STATUS_PREFIX) and re.fullmatch(NEED_ID, path.removeprefix(STATUS_PREFIX)) is not None


def _private_json(value, status_code=200):
    return JSONResponse(value, status_code=status_code, headers=PRIVATE)


@router.get(PAGE.rstrip("/"), response_class=HTMLResponse, include_in_schema=False)
@router.get(PAGE, response_class=HTMLResponse, include_in_schema=False)
def page(request: Request):
    root_path = request.scope.get("root_path", "").rstrip("/")
    return templates.TemplateResponse(request, "trade-needs.html", {
        "root_path": root_path,
        "trade_needs_api": f"{root_path}{API}",
        "requires_key": bool(os.environ.get("TRADE_VIEW_API_KEY")),
    }, headers=PRIVATE)


@router.get(API)
def overview(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    active: bool | None = None,
    state: Annotated[str | None, Query(pattern=r"^[a-z_]{2,32}$")] = None,
):
    worker = request.app.state.trade_needs_worker
    sync = worker.sync
    # A bounded extra row is enough to determine if the reader can advance.
    rows = sync.list(limit=limit + 1, offset=offset, active=active, state=state)
    return _private_json({"ok": True, "data": {
        "sync": sync.status(), "worker_running": worker.running, "items": rows[:limit],
        "next_offset": offset + limit if len(rows) > limit and offset + limit <= 100_000 else None,
    }})


@router.get(STATUS_PREFIX + "{need_id}")
def status(request: Request, need_id: Annotated[str, Path(pattern=f"^{NEED_ID}$")]):
    item = request.app.state.trade_needs_worker.sync.get(need_id)
    if item is None:
        raise HTTPException(404, "TradeView 尚未收到此观测需求。", headers=PRIVATE)
    return _private_json(item)


@router.post(API + "/run", status_code=202)
def run(request: Request):
    check_same_origin(request)
    worker = request.app.state.trade_needs_worker
    if not worker.wake():
        raise HTTPException(409, "观测需求同步尚未启用或后台没有运行。", headers=PRIVATE)
    return _private_json({"ok": True, "data": {"accepted": True}}, status_code=202)
