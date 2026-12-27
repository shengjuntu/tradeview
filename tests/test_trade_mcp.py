import asyncio
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from trade_view.server.trade_mcp import install_trade_mcp, trade_mcp_lifespan

TOOLS = {"search_hs", "list_trade_reporters", "list_trade_availability", "query_trade_records",
         "trade_statistics", "rank_import_markets", "get_import_market", "china_export_products",
         "china_export_destinations", "china_export_trend", "china_trade_balance", "china_trade_partner",
         "china_trade_matrix", "china_trade_structure", "china_trade_concentration", "china_trade_seasonality",
         "regional_trade_flows"}
TOKEN = "test-trade-management-key"


def _app():
    app = FastAPI(lifespan=trade_mcp_lifespan)
    install_trade_mcp(app)

    @app.get("/api/v1/comtrade/observations")
    def observations(cmd_code="", x_api_key: str | None = Header(None)):
        # The underlying REST endpoint still has its own authentication.
        if x_api_key not in {TOKEN, "mcp-reader"}:
            raise HTTPException(401)
        if cmd_code == "99":
            raise HTTPException(503, "sensitive upstream error path /private/collector.db")
        return {"items": [{"cmd_code": cmd_code, "primary_value": 123, "file_id": 11}], "total": 1}

    return app


def test_official_streamable_http_client_lists_and_calls_readonly_tools(monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_API_KEY", TOKEN)
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", "mcp-reader")
    app = _app()

    async def verify():
        for endpoint, token in (("/mcp", TOKEN), ("/mcp/", "mcp-reader")):
            # Repeated lifespans must create fresh transport managers for the same app.
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8718",
                headers={"Authorization": f"Bearer {token}"}
            ) as client:
                async with streamable_http_client("http://127.0.0.1:8718" + endpoint, http_client=client) as (r, w, _):
                    async with ClientSession(r, w) as session:
                        assert (await session.initialize()).serverInfo.name.startswith("TradeView")
                        tools = (await session.list_tools()).tools
                        assert {t.name for t in tools} == TOOLS
                        assert all(t.annotations.readOnlyHint and t.outputSchema for t in tools)
                        result = await session.call_tool("query_trade_records", {"cmd_code": "010121", "page_size": 5})
                        assert not result.isError and result.structuredContent["items"][0]["cmd_code"] == "010121"
                        bad = await session.call_tool("query_trade_records", {"cmd_code": "99"})
                        assert bad.isError and "503" in bad.content[0].text and "/private" not in bad.content[0].text
                        assert (await session.call_tool("query_trade_records", {"page_size": 20000})).isError

    asyncio.run(verify())


def test_mcp_rejects_mismatched_origin_host_and_missing_key(monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_API_KEY", TOKEN)
    monkeypatch.setenv("TRADE_VIEW_MCP_ALLOWED_HOSTS", "trade.example.org")
    app = _app()
    with TestClient(app, base_url="http://192.168.0.234:8718") as client:
        # All RPC methods including discovery require a configured management key.
        for path in ("/mcp", "/mcp/"):
            for verb in ("get", "post", "delete"):
                assert getattr(client, verb)(path).status_code == 401
        auth = {"X-API-Key": TOKEN}
        for origin in ("http://unrelated.example", "http://192.168.0.234:9999", "null", "http://localhost:bad"):
            assert client.post("/mcp", json={}, headers={**auth, "origin": origin}).status_code == 403
        assert client.post("/mcp", json={}, headers={**auth, "host": "foreign.example"}).status_code == 421
        assert client.post("/mcp", json={}, headers={**auth, "host": "foreign.example",
                           "origin": "http://foreign.example"}).status_code == 403
        for host in ("192.168.0.234:8718", "trade.example.org"):
            response = client.post("/mcp", headers={**auth, "host": host, "origin": "http://" + host,
                                   "accept": "application/json, text/event-stream"},
                                   json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert response.status_code == 200 and response.json()["result"] == {}


def test_official_stdio_client_reaches_configured_tradeview_path_and_preserves_key():
    observed = []

    class RestService(BaseHTTPRequestHandler):
        def do_GET(self):
            observed.append((self.path, self.headers.get("X-API-Key")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"items": [{"dataset_code": "local", "raw_json": "not exported"}],
                                         "total": 1}).encode())

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), RestService) as local:
        thread = Thread(target=local.serve_forever, daemon=True)
        thread.start()

        async def verify():
            params = StdioServerParameters(command=sys.executable, args=["-m", "trade_view.server.trade_mcp"],
                env={"PYTHONPATH": os.pathsep.join(str(Path(p).resolve()) for p in sys.path),
                     "TRADE_VIEW_API_KEY": TOKEN, "TRADE_VIEW_MCP_API_KEY": "mcp-reader", "TRADE_VIEW_URL": f"http://127.0.0.1:{local.server_port}/desk"})
            async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
                await session.initialize()
                assert {t.name for t in (await session.list_tools()).tools} == TOOLS
                page = await session.call_tool("list_trade_availability", {"period": "202512", "page_size": 1})
                assert not page.isError and page.structuredContent["items"][0]["dataset_code"] == "local"
                assert "raw_json" not in page.structuredContent["items"][0]
        try:
            asyncio.run(verify())
        finally:
            local.shutdown()
            thread.join()

    assert len(observed) == 1 and observed[0][0].startswith("/desk/api/v1/comtrade/availability?")
    assert "period=202512" in observed[0][0] and observed[0][1] == "mcp-reader"


def test_mcp_read_key_alone_and_keyless_local_mode(monkeypatch):
    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", "dedicated")
    with TestClient(_app(), base_url="http://127.0.0.1:8718") as client:
        assert client.post("/mcp").status_code == 401
        params = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
        headers = {"accept": "application/json, text/event-stream"}
        assert client.post("/mcp", json=params, headers={**headers, "x-api-key": "dedicated"}).status_code == 200
        monkeypatch.delenv("TRADE_VIEW_MCP_API_KEY")
        assert client.post("/mcp", json=params, headers=headers).status_code == 200
