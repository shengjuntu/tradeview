from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
import asyncio
from pathlib import Path
import hmac
import os

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from trade_view.hs_catalog import web as hs_catalog_web
from trade_view import __version__
from trade_view.collection.stock_read import StockRead
from trade_view.comtrade.api import analysis as trade_analysis, catalog as trade_catalog, statistics as trade_statistics
from trade_view.comtrade.api import china_exports, research as trade_research
from trade_view.server.trade_mcp import install_trade_mcp, trade_mcp_lifespan
from trade_view.server.stock_auto import StockAutoSync
from trade_view.server.contracts import install_api_contract, error_response
from trade_view.server.deps import init_app_state
from trade_view.server.routes import comtrade_sync, customs, hs_reference, trade_needs
from trade_view.server.routes import gta, input_output, tariffs
from trade_view.trade_needs import TradeNeedSync
from trade_view.server.routes import (
    system, market, observe, jobs, stocklang, fundamentals, limit_up,
    multibagger, knowledge, company_graph, collection, console, interop, overseas, event_window, commodities,
    stock_workbench,
)


_TRADE_QUERY_PATHS = frozenset({
    "/api/v1/comtrade/reporters", "/api/v1/comtrade/availability",
    "/api/v1/comtrade/observations", "/api/v1/comtrade/statistics",
    "/api/v1/comtrade/china-exports/mix", "/api/v1/comtrade/china-exports/trend",
    "/api/v1/comtrade/china-exports/balance", "/api/v1/comtrade/china-exports/partner",
    "/api/v1/comtrade/china-exports/matrix", "/api/v1/comtrade/china-exports/structure-trend",
    "/api/v1/comtrade/china-exports/concentration", "/api/v1/comtrade/china-exports/seasonality",
    "/api/v1/comtrade/analysis/markets", "/api/v1/comtrade/analysis/regional-trade", "/hs-catalog/api/search",
    f"{trade_research.PREFIX}/capabilities", f"{trade_research.PREFIX}/monthly", hs_reference.PATH,
})


def _trade_read_allowed(request: Request, path: str) -> bool:
    if request.method != "GET":
        return False
    if path in _TRADE_QUERY_PATHS or trade_needs.is_status_path(path):
        return True
    if path == "/api/v1/comtrade/hs-catalog":
        return request.query_params.get("mode") == "observed"
    prefix = "/api/v1/comtrade/analysis/market/"
    reporter = path.removeprefix(prefix)
    return path.startswith(prefix) and reporter.isascii() and reporter.isdigit()


def create_app(config_path: str | None = None, *, collection_client=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        try:
            async with AsyncExitStack() as stack:
                if not external_trade:
                    from trade_view.comtrade.main import lifespan as trade_lifespan
                    await stack.enter_async_context(trade_lifespan(app.state.cfg.data_dir, app.state.job_manager))
                from trade_view.pricedb import config as price_config
                price_config.DATA_DIR = Path(os.getenv("TRADE_VIEW_PRICEDB_DATA_DIR", app.state.cfg.data_dir / "pricedb")).resolve()
                (price_config.DATA_DIR / "cache").mkdir(parents=True, exist_ok=True)
                await stack.enter_async_context(price.lifespan(price.app))
                await stack.enter_async_context(hs_catalog_web.lifespan(hs_app))
                await stack.enter_async_context(trade_mcp_lifespan(app))
                worker = app.state.trade_needs_worker
                worker.start()
                app.state.discovery_worker.start()
                app.state.stock_auto.start()
                try:
                    yield
                finally:
                    await asyncio.to_thread(app.state.stock_auto.stop)
                    await asyncio.to_thread(app.state.discovery_worker.stop)
                    await asyncio.to_thread(worker.stop)
        finally:
            app.state.job_manager.shutdown()
            # Do not close a repository underneath a blocking upstream call.
            if not app.state.job_manager.health().get('worker_alive'):
                app.state.collection_service.close()
                for name in ('stocklang_engine', 'fundamentals_engine', 'limit_up_engine',
                             'multibagger_engine', 'knowledge_engine', 'company_graph_engine'):
                    repo = getattr(getattr(app.state, name, None), 'repo', None)
                    if repo is not None:
                        close = getattr(repo, 'close', None)
                        if callable(close):
                            close()
                        elif getattr(repo, 'conn', None) is not None:
                            repo.conn.close()

    app = FastAPI(title='TradeView Data Server', version=__version__, lifespan=lifespan)
    init_app_state(app, config_path=config_path, collection_client=collection_client)
    app.state.stock_read = StockRead(app.state.collection_service.repo, app.state.cfg.data_dir)
    app.state.stock_auto = StockAutoSync(app.state.collection_service, app.state.job_manager,
                                        default_enabled=collection_client is None)
    install_api_contract(app)

    @app.middleware('http')
    async def api_access(request: Request, call_next):
        key = os.environ.get('TRADE_VIEW_API_KEY', '')
        path = request.url.path
        root_path = request.scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            path = path.removeprefix(root_path)
        if key and path.startswith(('/api/', '/pricedb/api/', '/hs-catalog/api/')):
            supplied = request.headers.get('X-API-Key', '')
            if not hmac.compare_digest(supplied.encode(), key.encode()):
                trade_key = os.environ.get("TRADE_VIEW_MCP_API_KEY", "")
                if not (trade_key and _trade_read_allowed(request, path)
                        and hmac.compare_digest(supplied.encode(), trade_key.encode())):
                    return error_response(request, 401, 'unauthorized', 'A valid X-API-Key is required')
        response = await call_next(request)
        if path == "/api/v1/comtrade/reporters" and request.method == "GET" and response.status_code == 200:
            response.headers[trade_research.VERSION_HEADER] = str(trade_research.VERSION)
        return response

    groups = [
        (system.router, '/system', 'system'), (market.router, '/market', 'market'),
        (observe.router, '/observe', 'observe'), (jobs.router, '/jobs', 'jobs'),
        (stocklang.router, '/stocklang', 'stocklang'), (fundamentals.router, '/fundamentals', 'fundamentals'),
        (limit_up.router, '/shortline/limit-up', 'limit-up'),
        (multibagger.router, '/research/multibagger', 'multibagger'),
        (knowledge.router, '/knowledge', 'knowledge'), (company_graph.router, '/company-graph', 'company-graph'),
        (collection.router, '/collection', 'collection'), (commodities.router, '/commodities', 'commodities'),
    ]
    for router, path, tag in groups:
        app.include_router(router, prefix='/api/v1' + path, tags=[tag])
        app.include_router(router, prefix='/api' + path, tags=[tag], include_in_schema=False)
    from trade_view.server.routes import stock_finance
    app.include_router(stock_finance.router, prefix='/api/v1/stocks/finance', tags=['stocks'])
    app.include_router(stock_workbench.router, prefix='/api/v1/stocks', tags=['stocks'])
    from trade_view.pricedb import main as price
    app.mount("/pricedb", price.app)
    data_root = app.state.cfg.data_dir
    trade_data = Path(os.getenv("TRADE_VIEW_COMTRADE_DATA_DIR", data_root / "comtrade")).resolve()
    app.state.hs_catalog_dir = Path(os.getenv("HS_CATALOG_HOME") or data_root / "hs_catalog").resolve()
    app.state.hs_reference_dir = trade_data / "reference"
    hs_app = hs_catalog_web.create_app(
        data_dir=app.state.hs_catalog_dir,
        reference_dir=app.state.hs_reference_dir,
        embedded=True,
    )
    for path in ("/hs-catalog", "/hs-catalog/"):
        app.add_api_route(path, hs_catalog_web.console_home, methods=["GET", "HEAD"],
                          include_in_schema=False)
    app.mount("/hs-catalog", hs_app, name="hs-catalog")
    external_trade = bool(os.getenv("TRADE_VIEW_COMTRADE_URL"))
    app.state.comtrade_external = external_trade
    app.state.trade_needs_worker = trade_needs.TradeNeedsWorker(
        TradeNeedSync(data_root, external_comtrade=external_trade)
    )
    app.include_router(trade_analysis.router, prefix="/api/v1/comtrade", tags=["trade analysis"])
    app.include_router(trade_statistics.router, prefix="/api/v1/comtrade", tags=["trade analysis"])
    app.include_router(china_exports.router, prefix="/api/v1/comtrade", tags=["trade analysis"])
    app.include_router(trade_research.router, prefix=trade_research.PREFIX, tags=["research trade"])
    app.include_router(trade_catalog.router, prefix="/api/v1/comtrade", tags=["comtrade"])
    app.include_router(comtrade_sync.router, prefix="/api/v1/comtrade", tags=["comtrade"])
    if external_trade:
        from trade_view.server.routes import comtrade, comtrade_external_sync
        app.include_router(comtrade_external_sync.router, prefix="/api/v1/comtrade", tags=["comtrade"])
    else:
        from trade_view.comtrade.api import continuous, routes as comtrade
        app.include_router(continuous.router, prefix="/api/v1/comtrade", tags=["comtrade"])
    app.include_router(comtrade.router, prefix="/api/v1/comtrade", tags=["comtrade"])
    app.include_router(interop.router, prefix='/api/v1/interop', tags=['interop'])
    app.include_router(event_window.router, prefix='/api/v1/interop', tags=['interop'])
    app.include_router(overseas.router, prefix='/api/v1/overseas', tags=['overseas'])
    install_trade_mcp(app)
    from trade_view.tariffs.discovery_runtime import DiscoveryWorker
    app.state.discovery_worker = DiscoveryWorker(app.state.cfg.data_dir)
    app.include_router(tariffs.router, tags=['Tariff history'])
    app.include_router(gta.router, tags=["GTA policy history"])
    app.include_router(input_output.router, tags=["input-output"])
    app.include_router(customs.router, tags=['customs'])
    app.include_router(hs_reference.router, tags=['hs reference'])
    app.include_router(trade_needs.router, tags=['trade needs'])
    app.include_router(console.router, include_in_schema=False)
    app.mount('/static', StaticFiles(directory=Path(__file__).parent / 'web'), name='static')
    return app
