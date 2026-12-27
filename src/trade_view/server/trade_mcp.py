"""Read-only TradeView tools shared by its Streamable HTTP endpoint and stdio bridge."""
from __future__ import annotations

import asyncio
import hmac
import os
import socket
from contextlib import asynccontextmanager
from ipaddress import ip_address
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from trade_view.comtrade.services.regional_trade import Region

Page = Annotated[int, Field(ge=1, le=1_000_000)]
Size = Annotated[int, Field(ge=1, le=100)]
Month = Annotated[str, Field(pattern=r"^[0-9]{4}(0[1-9]|1[0-2])$")]
Country = Annotated[int, Field(ge=0, le=9999)]
ReportingArea = Annotated[int, Field(ge=1, le=9999)]
AnalysisArea = Annotated[int, Field(ge=1, le=999)]
Edition = Annotated[str, Field(pattern=r"^H[0-6]$")]
Product = Annotated[str, Field(pattern=r"^(?:[0-9]{2}|[0-9]{4}|[0-9]{6})$")]
Window = Literal[1, 3, 6, 12]
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
BASE = "/api/v1/comtrade"


def _api_key(request: Request) -> str:
    provided = request.headers.get("x-api-key")
    if provided is not None:
        return provided
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" else ""


def _make_server(client: httpx.AsyncClient, *, stdio: bool = False) -> FastMCP:
    server = FastMCP(
        "TradeView · 全球贸易数据", instructions=(
            "Read TradeView's local catalogue and observations. Begin with search_hs or "
            "list_trade_reporters, then query_trade_records or trade_statistics. "
            "For import market comparisons use rank_import_markets then get_import_market with the same window. "
            "Keep leading zeroes, HS edition, direction and coverage; missing values are unknown."
        ),
        stateless_http=True, json_response=True,
        # The gateway below checks exact Origins and accepts literal LAN IPs at any deployment port.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def get(ctx: Context, path: str, **params):
        request = ctx.request_context.request
        if stdio:
            key = os.getenv("TRADE_VIEW_MCP_API_KEY") or os.getenv("TRADE_VIEW_API_KEY", "")
        else:
            key = _api_key(request) if request else ""
        try:
            response = await client.get(path.lstrip("/"), params={k: v for k, v in params.items() if v is not None},
                                        headers={"X-API-Key": key} if key else {})
        except httpx.HTTPError:
            raise ToolError("无法连接 TradeView；请检查服务地址和连接状态。") from None
        if response.status_code != 200:
            # Never expose a remote error body: old deployments and proxies may return internal configuration.
            messages = {400: "查询条件无效。", 401: "TradeView 访问密钥无效。", 403: "TradeView 拒绝访问。",
                        404: "当前 TradeView 版本未提供该查询。", 409: "当前数据或采集器模式不支持此查询。",
                        422: "筛选条件无效，请核对月份范围、商品编码和 HS 版本。",
                        503: "数据暂不可用，请检查已登记的本地文件或稍后重试。"}
            raise ToolError(f"TradeView HTTP {response.status_code} · " +
                            messages.get(response.status_code, "贸易数据查询失败。"))
        try:
            return response.json()
        except ValueError:
            raise ToolError("TradeView 没有返回有效的 JSON 数据。") from None

    @server.tool(annotations=READ_ONLY)
    async def search_hs(ctx: Context, q: Annotated[str, Field(max_length=120)],
                        classification_code: Edition = "H6", source: Literal["imported", "observed"] = "imported",
                        page: Page = 1, page_size: Size = 25) -> dict[str, Any]:
        """Search local HS codes (prefix/name) in the imported directory or in observed trade records. No download."""
        if source == "observed":
            return await get(ctx, BASE + "/hs-catalog", mode="observed", q=q, classification_code=classification_code,
                             page=page, page_size=page_size)
        data = await get(ctx, "/hs-catalog/api/search", q=q, version=classification_code,
                         limit=page_size, offset=(page - 1) * page_size)
        return {"source": source, "items": [
            {"cmd_code": row["code"], "cmd_desc": row["description"], "classification_code": classification_code,
             "parent_code": row.get("parent_code")} for row in data["results"]
        ], "total": data["total"], "page": page, "page_size": page_size}

    @server.tool(annotations=READ_ONLY)
    async def list_trade_reporters(ctx: Context, q: Annotated[str, Field(max_length=80)] = "",
                                   page: Page = 1, page_size: Size = 50) -> dict[str, Any]:
        """Find reporting countries/areas in the local availability catalogue, by code, ISO or source name."""
        data = await get(ctx, BASE + "/reporters")
        needle = q.strip().casefold()
        fields = ("reporter_code", "iso", "name", "datasets")
        items = [{k: row.get(k) for k in fields} for row in data
                 if any(needle in str(row.get(k) or "").casefold() for k in fields[:3])]
        offset = (page - 1) * page_size
        return {"items": items[offset:offset + page_size], "total": len(items), "page": page, "page_size": page_size}

    @server.tool(annotations=READ_ONLY)
    async def list_trade_availability(ctx: Context, reporter_code: Country | None = None, period: Month | None = None,
                                      classification_code: Edition | None = None, page: Page = 1,
                                      page_size: Size = 50) -> dict[str, Any]:
        """Page published catalogue entries. total_records is the upstream catalogue count, not downloaded coverage."""
        data = await get(ctx, BASE + "/availability", reporter_code=reporter_code, period=period,
                         classification=classification_code, page=page, page_size=page_size)
        fields = ("dataset_code", "reporter_code", "reporter_iso", "reporter_desc", "period", "classification_code",
                  "api_classification", "total_records", "last_released")
        return {"items": [{k: row.get(k) for k in fields} for row in data["items"]],
                "total": data["total"], "page": page, "page_size": page_size}

    @server.tool(annotations=READ_ONLY)
    async def query_trade_records(ctx: Context, cmd_code: Annotated[str, Field(pattern=r"^[A-Z0-9]{1,20}$")] | None = None,
                                  classification_code: Edition | None = None, reporter_code: Country | None = None,
                                  partner_code: Country | None = None,
                                  flow_code: Annotated[str, Field(pattern=r"^[A-Z0-9]{1,8}$")] | None = None,
                                  period_from: Month | None = None, period_to: Month | None = None,
                                  page: Page = 1, page_size: Size = 50) -> dict[str, Any]:
        """Page local monthly trade observations. Values in USD; partner 0 = World. Keep file_id/task_id as evidence."""
        return await get(ctx, BASE + "/observations", classification_code=classification_code, cmd_code=cmd_code,
                         reporter_code=reporter_code, partner_code=partner_code, flow_code=flow_code,
                         period_from=period_from, period_to=period_to, page=page, page_size=page_size)

    @server.tool(annotations=READ_ONLY)
    async def trade_statistics(ctx: Context, cmd_code: Product, classification_code: Edition, period_from: Month,
                               period_to: Month, flow_code: Literal["M", "X"] = "M",
                               group_by: Literal["period", "reporter", "partner"] = "period",
                               reporter_code: ReportingArea | None = None, partner_code: Country | None = None,
                               page: Page = 1, page_size: Size = 50) -> dict[str, Any]:
        """Aggregate one HS product (max 36 months). Omitted partner means World for period/reporter groups and
        individual sources/destinations for partner groups. A partial group has observed_value_usd but no value_usd."""

        return await get(ctx, BASE + "/statistics", hs_code=cmd_code, hs_version=classification_code,
                         period_from=period_from, period_to=period_to, flow_code=flow_code, group_by=group_by,
                         reporter_code=reporter_code, partner_code=partner_code, page=page, page_size=page_size)

    @server.tool(annotations=READ_ONLY)
    async def rank_import_markets(ctx: Context, cmd_code: Product, classification_code: Edition = "H6",
                                  partner_code: AnalysisArea = 156, end_period: Month | None = None, months: Window = 12,
                                  sort: Literal["delta_usd", "current_usd", "share_change_pp", "growth_pct"] = "delta_usd",
                                  page: Page = 1, page_size: Size = 50, comparable_only: bool = False,
                                  include_scatter: bool = False) -> dict[str, Any]:
        """Compare import markets for an exact HS product using reporter imports and common year-on-year windows."""
        return await get(ctx, BASE + "/analysis/markets", cmd_code=cmd_code, classification_code=classification_code,
                         partner_code=partner_code, end_period=end_period, months=months, sort=sort, page=page,
                         page_size=page_size, comparable_only=comparable_only, include_scatter=include_scatter)

    @server.tool(annotations=READ_ONLY)
    async def get_import_market(ctx: Context, reporter_code: AnalysisArea, cmd_code: Product, classification_code: Edition = "H6",
                                partner_code: AnalysisArea = 156, end_period: Month | None = None, months: Window = 12) -> dict[str, Any]:
        """Inspect monthly trend, suppliers, coverage, and market/partner share contributions for one importer."""
        return await get(ctx, f"{BASE}/analysis/market/{reporter_code}", cmd_code=cmd_code,
                         classification_code=classification_code, partner_code=partner_code, end_period=end_period, months=months)

    @server.tool(annotations=READ_ONLY)
    async def china_export_products(ctx: Context, period: Month | None = None, classification_code: Edition | None = None,
                                   hs_level: Literal[2, 4, 6] = 2,
                                   parent_code: Annotated[str, Field(pattern=r"^(?:[0-9]{2}){1,2}$")] | None = None,
                                   page: Page = 1, page_size: Size = 50, flow_code: Literal["X", "M"] = "X",
                                   months: Annotated[int, Field(ge=1, le=36)] = 1) -> dict[str, Any]:
        """Rank China's reported exports (X) or imports (M) by HS product.
        Sum the requested months through period, defaulting to one month and the latest verified World total.
        A parent code drills to its next level. Missing coverage remains unknown."""
        return await get(ctx, BASE + "/china-exports/mix", group_by="product", period=period,
                         classification_code=classification_code, hs_level=hs_level, parent_code=parent_code,
                         page=page, page_size=page_size, flow_code=flow_code, months=months)

    @server.tool(annotations=READ_ONLY)
    async def china_export_destinations(ctx: Context, period: Month | None = None,
                                        classification_code: Edition | None = None,
                                        cmd_code: Product | None = None, page: Page = 1, page_size: Size = 50,
                                        destination_grouping: Literal["country", "bloc", "eu", "asean", "continent"] = "country",
                                        flow_limit: Annotated[int, Field(ge=0, le=250)] = 0,
                                        flow_code: Literal["X", "M"] = "X",
                                        months: Annotated[int, Field(ge=1, le=36)] = 1,
                                        tail_pct: Annotated[float, Field(ge=0, le=25)] = 0) -> dict[str, Any]:
        """Rank China's export destinations (X) or import origins (M) and return chart data.
        Omit cmd_code for all products. By default show every positive partner.
        A positive tail_pct merges the smallest partners up to that cumulative share and supersedes flow_limit.
        Sum months through period in the same HS edition. Unverified amounts are returned as observed_value_usd."""
        return await get(ctx, BASE + "/china-exports/mix", group_by="destination", period=period,
                         classification_code=classification_code, cmd_code=cmd_code, page=page, page_size=page_size,
                         destination_grouping=destination_grouping, flow_limit=flow_limit, flow_code=flow_code,
                         months=months, tail_pct=tail_pct)

    @server.tool(annotations=READ_ONLY)
    async def china_export_trend(ctx: Context, period_from: Month, period_to: Month, classification_code: Edition,
                                cmd_code: Product | None = None, partner_code: Country | None = None,
                                flow_code: Literal["X", "M"] = "X") -> dict[str, Any]:
        """Get 1–36 monthly amounts, shares and evidence for China's exports (X) or imports (M).
        Omit product for all products and partner for World. Missing months remain null."""
        return await get(ctx, BASE + "/china-exports/trend", period_from=period_from,
                         period_to=period_to, classification_code=classification_code,
                         cmd_code=cmd_code, partner_code=partner_code, flow_code=flow_code)

    @server.tool(annotations=READ_ONLY)
    async def china_trade_balance(ctx: Context, period: Month | None = None, classification_code: Edition | None = None,
                                  cmd_code: Product | None = None,
                                  destination_grouping: Literal["country", "bloc", "eu", "asean", "continent"] = "country",
                                  months: Annotated[int, Field(ge=1, le=36)] = 1,
                                  tail_pct: Annotated[float, Field(ge=0, le=25)] = 0) -> dict[str, Any]:
        """Compare China's reported imports and exports in one HS edition and window.
        Return World and partner balances (exports minus imports), coverage and chart amounts.
        Unverified balances are null. Omit cmd_code to compare all products."""
        return await get(ctx, BASE + "/china-exports/balance", period=period, classification_code=classification_code,
                         cmd_code=cmd_code, destination_grouping=destination_grouping, months=months, tail_pct=tail_pct)

    @server.tool(annotations=READ_ONLY)
    async def china_trade_partner(ctx: Context, partner: Country | Literal[
                                      "eu", "asean", "africa", "americas", "asia", "europe", "oceania", "unclassified"],
                                  period: Month, classification_code: Edition, cmd_code: Product | None = None,
                                  months: Annotated[int, Field(ge=1, le=12)] = 1,
                                  product_prefix: Annotated[str, Field(pattern=r"^(?:[0-9]{2}){1,2}$")] | None = None,
                                  destination_grouping: Literal["country", "bloc", "eu", "asean", "continent"] = "country",
                                  ) -> dict[str, Any]:
        """Drill into a China trade partner's monthly flows, HS composition and year-on-year balance change.
        Regional keys must match destination_grouping. product_prefix drills the composition one HS level.
        Read both period coverage and matched products before interpreting contributions."""
        return await get(ctx, BASE + "/china-exports/partner", partner=partner, period=period,
                         classification_code=classification_code, cmd_code=cmd_code, months=months,
                         product_prefix=product_prefix, destination_grouping=destination_grouping)

    @server.tool(annotations=READ_ONLY)
    async def china_trade_matrix(ctx: Context, period: Month | None = None, classification_code: Edition | None = None,
                                 cmd_code: Product | None = None, months: Annotated[int, Field(ge=1, le=12)] = 1,
                                 destination_grouping: Literal["country", "bloc", "eu", "asean", "continent"] = "country",
                                 limit: Annotated[int, Field(ge=1, le=20)] = 12) -> dict[str, Any]:
        """Compare China-reported total trade, year-on-year USD change and trade balance by HS product and partner.
        Axes are ranked by observed current trade; each exact amount uses matching import and export coverage."""
        return await get(ctx, BASE + "/china-exports/matrix", period=period, classification_code=classification_code,
                         cmd_code=cmd_code, months=months, destination_grouping=destination_grouping, limit=limit)

    @server.tool(annotations=READ_ONLY)
    async def china_trade_structure(ctx: Context, period: Month | None = None, classification_code: Edition | None = None,
                                    scope_code: Product | None = None, hs_level: Literal[2, 4, 6] | None = None,
                                    flow_code: Literal["X", "M"] = "X",
                                    months: Annotated[int, Field(ge=1, le=36)] = 12,
                                    limit: Annotated[int, Field(ge=1, le=12)] = 6) -> dict[str, Any]:
        """Compare China's monthly World trade composition across the same HS edition.
        Top products stay fixed across time. Amounts are null for unknown products or unverified months."""
        return await get(ctx, BASE + "/china-exports/structure-trend", period=period, classification_code=classification_code,
                         scope_code=scope_code, hs_level=hs_level, flow_code=flow_code, months=months, limit=limit)

    @server.tool(annotations=READ_ONLY)
    async def china_trade_concentration(ctx: Context, period: Month | None = None, classification_code: Edition | None = None,
                                        cmd_code: Product | None = None, flow_code: Literal["X", "M"] = "X",
                                        months: Annotated[int, Field(ge=1, le=36)] = 12,
                                        limit: Annotated[int, Field(ge=1, le=50)] = 10) -> dict[str, Any]:
        """Read monthly top-3 and top-5 partner shares of China's reported World trade.
        Exact shares are null if unallocated World trade could change the sums. Lower bounds and ranked observations are separate."""
        return await get(ctx, BASE + "/china-exports/concentration", period=period, classification_code=classification_code,
                         cmd_code=cmd_code, flow_code=flow_code, months=months, limit=limit)

    @server.tool(annotations=READ_ONLY)
    async def china_trade_seasonality(ctx: Context, period: Month | None = None, classification_code: Edition | None = None,
                                      cmd_code: Product | None = None, partner_code: int = 0,
                                      flow_code: Literal["X", "M"] = "X",
                                      years: Annotated[int, Field(ge=1, le=5)] = 3) -> dict[str, Any]:
        """Compare calendar months of China's reported World or bilateral trade across years in one HS edition.
        Compare each month with the same month one year earlier. Missing and zero baselines have no YoY rate."""
        return await get(ctx, BASE + "/china-exports/seasonality", period=period, classification_code=classification_code,
                         cmd_code=cmd_code, partner_code=partner_code, flow_code=flow_code, years=years)

    @server.tool(annotations=READ_ONLY)
    async def regional_trade_flows(ctx: Context, regions: Annotated[list[Region], Field(min_length=2, max_length=8)] | None = None,
                                   cmd_code: Product | Literal["TOTAL"] = "TOTAL", classification_code: Edition = "H6",
                                   months: Annotated[int, Field(ge=1, le=12)] = 1, end_period: Month | None = None,
                                   origin: Region | None = None, destination: Region | None = None) -> dict[str, Any]:
        """Compare directed trade among selected regions using their reported exports.
        Unobserved flows are null. Partial sums are returned in observed_value_usd, with counts of covered pairs.
        Omit regions for China, US, EU and ASEAN. Specify both origin and destination for monthly file evidence."""
        return await get(ctx, BASE + "/analysis/regional-trade", regions=",".join(regions) if regions else None,
                         cmd_code=cmd_code, classification_code=classification_code, months=months,
                         end_period=end_period, origin=origin, destination=destination)

    return server


def _trusted_host(host: str) -> bool:
    try:
        ip_address(host)
        return True
    except ValueError:
        names = {"localhost", socket.gethostname().lower()}
        names.update(value.strip().lower() for value in os.getenv("TRADE_VIEW_MCP_ALLOWED_HOSTS", "").split(","))
        return bool(host) and host.lower() in names


class _Gateway:
    async def __call__(self, scope, receive, send):
        request = Request(scope)
        # Only operator-selected DNS names or IP literals may be used, including by non-browser clients.
        # Browser Origins must match that exact service origin (scheme, hostname and effective port).
        try:
            host = urlsplit("//" + request.headers.get("host", ""))
            destination = (scope["scheme"], host.hostname or "", host.port or (443 if scope["scheme"] == "https" else 80))
            origin_header = request.headers.get("origin")
            if origin_header is not None:
                origin = urlsplit(origin_header)
                source = (origin.scheme, origin.hostname or "", origin.port or (443 if origin.scheme == "https" else 80))
                if (source != destination or origin.username is not None or origin.password is not None
                        or origin.path or origin.query or origin.fragment or len(request.headers.getlist("origin")) != 1):
                    return await JSONResponse({"detail": "Untrusted MCP Origin"}, 403)(scope, receive, send)
            allowed = (len(request.headers.getlist("host")) == 1 and host.username is None and host.password is None
                       and not host.path and not host.query and not host.fragment and _trusted_host(destination[1]))
        except ValueError:
            allowed = False
        if not allowed:
            if "origin" in request.headers:
                return await JSONResponse({"detail": "Untrusted MCP Origin"}, 403)(scope, receive, send)
            return await JSONResponse({"detail": "Untrusted MCP Host"}, 421)(scope, receive, send)
        expected = [key for key in (os.getenv("TRADE_VIEW_MCP_API_KEY"), os.getenv("TRADE_VIEW_API_KEY")) if key]
        supplied = _api_key(request).encode()
        if expected and not any(hmac.compare_digest(supplied, key.encode()) for key in expected):
            return await JSONResponse({"detail": "A valid TradeView API key is required"}, 401,
                                      headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
        await scope["app"].state.trade_mcp_manager.handle_request(scope, receive, send)


def install_trade_mcp(app: FastAPI) -> None:
    for path in ("/mcp", "/mcp/"):
        app.router.routes.append(Route(path, endpoint=_Gateway(), methods=["GET", "POST", "DELETE"],
                                       include_in_schema=False, name="trade_mcp"))


@asynccontextmanager
async def trade_mcp_lifespan(app: FastAPI):
    # Re-enter the same registered FastAPI routes internally. The key is supplied by the
    # caller; this client has no privileged credentials and cannot send traffic off-host.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                 trust_env=False) as client:
        server = _make_server(client)
        server.streamable_http_app()
        app.state.trade_mcp_manager = server.session_manager
        async with server.session_manager.run():
            yield


def stdio_main() -> None:
    """Serve the same tool set over stdio, against an operator-configured running TradeView."""
    async def run():
        url = os.getenv("TRADE_VIEW_URL", "http://127.0.0.1:8718").rstrip("/")
        endpoint = urlsplit(url)
        if (endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment):
            raise ValueError("TRADE_VIEW_URL must be the HTTP(S) base URL of the TradeView service.")
        async with httpx.AsyncClient(base_url=url + "/", timeout=httpx.Timeout(180, connect=10),
                                     follow_redirects=False, trust_env=False) as client:
            await _make_server(client, stdio=True).run_stdio_async()
    asyncio.run(run())


if __name__ == "__main__":
    stdio_main()
