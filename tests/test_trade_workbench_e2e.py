"""REST/MCP parity. Set TRADE_VIEW_TEST_CHROMIUM to a browser executable for UI parity."""
import asyncio
import os
import socket

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from trade_view.comtrade.db.database import SessionLocal
from trade_view.comtrade.db.models import Availability, CollectionTask, DataFile
from trade_view.comtrade.services.storage import save_result
from trade_view.server.app import create_app


def _check_page(url, executable, key):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executable)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(url + "/console?trade_view=analysis&hs_code=850152&hs_version=H6"
                      "&end_period=202512&months=1#comtrade")
            page.locator("#connection-button").click()
            page.locator("#api-key-input").fill(key)
            page.locator("#save-connection").click()
            market = page.locator("#ta-market-rows tr").filter(has_text="USA")
            expect(market).to_contain_text("120")
            scatter = page.locator("#ta-scatter circle[data-reporter='840']")
            expect(scatter).to_have_attribute("aria-label", "USA · 进口额 120 美元 · 同比 20% · 中国份额 20%")
            scatter.press("Enter")
            expect(page.locator("#ta-effects")).to_contain_text("+4")
            page.locator("#ta-market-data").click()
            expect(page.locator("#ct-observations")).to_be_visible()
            page.locator("#ct-obs-partner").fill("156")
            page.locator("#ct-obs-from").fill("2025-11")
            page.locator("#ct-obs-to").fill("2025-12")
            page.locator("#ct-statistics summary").click()
            page.locator("#ct-stat-group").select_option("reporter")
            with page.expect_response(lambda r: "/api/v1/comtrade/statistics?" in r.url) as response:
                page.locator("#ct-stat-run").click()
            payload = response.value.json()
            expect(page.locator("#ct-stat-rows")).to_contain_text("24")
            expect(page.locator("#ct-stat-rows")).to_contain_text("—")
            return payload
        finally:
            browser.close()


async def _verify_optional_browser(app, executable, management_key, agent_key, filters):
    import uvicorn

    # The app and sample database already belong to the outer lifespan.
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, log_level="warning"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        service = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            for _ in range(500):
                if server.started:
                    break
                if service.done():
                    await service
                    raise RuntimeError("TradeView test server exited during startup")
                await asyncio.sleep(.02)
            else:
                raise RuntimeError("Timed out starting the TradeView test server")
            page_data = await asyncio.to_thread(_check_page, url, executable, management_key)
            transport = httpx.AsyncClient(headers={"X-API-Key": agent_key}, trust_env=False)
            async with transport, streamable_http_client(url + "/mcp", http_client=transport) as (r, w, _):
                async with ClientSession(r, w) as agent:
                    await agent.initialize()
                    result = await agent.call_tool("trade_statistics", {
                        **filters, "cmd_code": "850152", "classification_code": "H6",
                        "period_from": "202511", "group_by": "reporter", "page_size": page_data["page_size"],
                    })
                    assert not result.isError and result.structuredContent == page_data
            row = page_data["items"][0]
            assert row["status"] == "partial" and row["value_usd"] is None
            assert row["observed_value_usd"] == 24
            assert row["observed_reporter_months"] == 1 and row["expected_reporter_months"] == 2
        finally:
            server.should_exit = True
            await service


def _publish_month(db, period, values):
    code = f"test-840-{period}"
    rows = [
        {"period": int(period), "reporterCode": 840, "reporterDesc": "USA",
         "classificationCode": "H6", "flowCode": "M", "cmdCode": "850152",
         "aggrLevel": 6, "partner2Code": 0, "motCode": 0, "customsCode": "C00",
         "partnerCode": k, "partnerDesc": name, "primaryValue": value}
        for (k, name), value in zip(((0, "World"), (156, "China")), values)
    ]
    rows.append({**rows[0], "customsCode": "C10", "primaryValue": 99999})
    db.add(Availability(dataset_code=code, reporter_code=840, reporter_desc="USA",
                        period=period, classification_code="H6", total_records=len(rows)))
    task = CollectionTask(task_key=code, availability_dataset_code=code,
                          reporter_code=840, reporter_desc="USA", period=period,
                          classification_code="H6", breakdown_mode="plus",
                          expected_records=len(rows), returned_records=len(rows), status="completed")
    db.add(task)
    db.flush()
    stored = save_result(task, {"count": len(rows), "data": rows})
    task.file_path = stored["json_path"]
    for file_type, digest in (("parquet", "parquet_sha256"), ("json", "sha256")):
        db.add(DataFile(task_id=task.id, file_type=file_type, path=stored[f"{file_type}_path"],
                        sha256=stored[digest], records=len(rows), complete=True))


def test_same_verified_market_returned_over_rest_and_mcp(tmp_path, monkeypatch):
    config = tmp_path / "settings.yaml"
    config.write_text(f"paths:\n  data_dir: {tmp_path / 'data'}\n  outputs_dir: {tmp_path / 'outputs'}\n")
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_DATA_DIR", str(tmp_path / "comtrade"))
    monkeypatch.delenv("TRADE_VIEW_COMTRADE_URL", raising=False)
    management_key = "local-market-test"
    agent_key = "local-read-only-test"
    monkeypatch.setenv("TRADE_VIEW_API_KEY", management_key)
    monkeypatch.setenv("TRADE_VIEW_MCP_API_KEY", agent_key)
    app = create_app(str(config))

    async def verify():
        async with app.router.lifespan_context(app):
            with SessionLocal() as db:
                _publish_month(db, "202412", [100, 20])
                _publish_month(db, "202512", [120, 24])
                db.commit()
            url = "http://127.0.0.1"
            params = {"cmd_code": "850152", "classification_code": "H6", "months": 1,
                      "end_period": "202512", "partner_code": 156}
            route = "/api/v1/comtrade/analysis/"
            async with httpx.AsyncClient(base_url=url, transport=httpx.ASGITransport(app)) as client:
                assert (await client.get(route + "markets", params=params)).status_code == 401
                assert (await client.post("/mcp", json={})).status_code == 401
                client.headers["X-API-Key"] = management_key
                ranking = (await client.get(route + "markets", params=params)).raise_for_status().json()
                detail = (await client.get(route + "market/840", params=params)).raise_for_status().json()
                selection = {"reporter_code": 840, "partner_code": 156,
                             "period_from": "202512", "period_to": "202512"}
                stats = await client.get("/api/v1/comtrade/statistics",
                                         params={**selection, "hs_code": "850152", "hs_version": "H6"})
                grouped = stats.raise_for_status().json()
                assert ranking["items"][0]["current_usd"] == 120
                assert detail["market"]["partner_base_usd"] == 20
                assert detail["effects"]["partner_delta_usd"] == 4
                assert grouped["items"][0]["value_usd"] == 24
                client.headers["X-API-Key"] = agent_key
                assert (await client.get("/api/v1/comtrade/settings")).status_code == 401
                assert (await client.post("/api/v1/comtrade/metadata/availability/sync")).status_code == 401
                async with streamable_http_client(url + "/mcp", http_client=client) as (reader, writer, _):
                    async with ClientSession(reader, writer) as agent:
                        await agent.initialize()
                        names = {tool.name for tool in (await agent.list_tools()).tools}
                        assert {"query_trade_records", "rank_import_markets", "get_import_market"} <= names
                        result = await agent.call_tool("rank_import_markets", params)
                        assert not result.isError and result.structuredContent == ranking
                        scatter = (await client.get(route + "markets", params={**params, "include_scatter":True})).raise_for_status().json()
                        result = await agent.call_tool("rank_import_markets", {**params, "include_scatter":True})
                        assert not result.isError and result.structuredContent == scatter
                        result = await agent.call_tool("get_import_market", {**params, "reporter_code": 840})
                        assert not result.isError and result.structuredContent == detail
                        result = await agent.call_tool("trade_statistics", {
                            **selection, "cmd_code": "850152", "classification_code": "H6",
                        })
                        assert not result.isError and result.structuredContent == grouped
            executable = os.getenv("TRADE_VIEW_TEST_CHROMIUM")
            if executable:
                await _verify_optional_browser(app, executable, management_key, agent_key, selection)

    asyncio.run(verify())
