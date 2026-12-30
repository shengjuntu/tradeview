"""Navigation, chart semantics and live refresh in the integrated trade console."""
import os
import re
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from trade_view.server.routes import console, customs, gta, tariffs


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("TRADE_VIEW_API_KEY", raising=False)
    desk = FastAPI()
    for module in (console, customs, gta, tariffs):
        desk.include_router(module.router)
    desk.mount("/static", StaticFiles(directory=console.WEB_DIR))
    desk.mount("/hs-catalog/static", StaticFiles(directory=console.HS_TEMPLATES.parent / "static"))
    app = FastAPI()
    app.mount("/desk", desk)
    with TestClient(app) as session:
        yield session


def test_single_console_for_existing_bookmarks(client):
    for path in ["console", "customs", "gta", "tariffs"]:
        for ending in ("", "/"):
            response = client.get("/desk/" + path + ending)
            assert response.status_code == 200
            html = response.text
            name = "" if path == "console" else path
            assert f'data-trade-entry="{name}"' in html
            assert 'src="/desk/static/trade-workspace.js' in html
            assert html.count('data-page="comtrade"') == 1
            assert re.findall('data-trade-section="(.*?)"', html) == ["comtrade", "customs", "gta", "tariffs"]
            assert "<aside" in html and html.count("<body") == 1
            ids = re.findall(r'\sid="([^"]+)"', html)
            assert len(ids) == len(set(ids))


def _history():
    return {
        "annual": [
            {"year": year, "edition": edition, "kind": "MFN", "rate": rate, "minimum": rate,
             "maximum": rate, "lines": 2, "non_ad_valorem": 0}
            for year, edition, rate in [(2021, "H5", 0), (2023, "H5", 2), (2024, "H6", 4)]
        ],
        "series": {"empty": False, "checked": "2025-01-01T00:00:00Z"},
        "choices": [], "actions": [], "total": 0, "page": 1,
    }


@pytest.mark.skipif(not os.environ.get("TRADE_VIEW_TEST_CHROMIUM"), reason="optional Chromium check")
def test_switch_sources_and_poll_table(client):
    from playwright.sync_api import expect, sync_playwright

    errors, unexpected = [], []
    calls = 0
    revision = {
        "revision_id": 13, "filename": "sample.csv", "scope_version": 1, "row_count": 1,
        "scope": {"period": "202503", "flow_code": "X", "partner_code": "502", "currency": "USD",
                  "classification_code": "H6", "hs_level": 6, "covered_codes": ["010121"]},
        "rows": [{"cmd_code": "010121", "source_row": 2, "amount": "5"}],
    }

    def serve(route):
        nonlocal calls
        path = urlsplit(route.request.url).path
        if not path.startswith("/desk/api/v1/"):
            response = client.get(path)
            return route.fulfill(status=response.status_code, body=response.content,
                                 content_type=response.headers["content-type"])
        name = path.removeprefix("/desk/api/v1/")
        data = {
            "system/health": {"status": "ok"},
            "comtrade/sync/status": {"enabled": False, "supported": False},
            "comtrade/reporters": [],
            "gta/settings": {"mode": "missing", "configured": False},
            "customs/imports": {"items": [revision]},
            "customs/imports/13": revision,
            "comtrade/observations": {"items": [], "total": 0, "coverage": {"files": 0}},
            "tariffs/history": _history(),
            "tariffs/catalogue": {"recent": [], "imports": []},
        }
        if name == "comtrade/tasks":
            calls += 1
            rows = [{"id": i, "reporter_desc": "中国" if calls == 1 else "Long reporter name " * 3,
                     "period": "202601", "last_error": f"update {calls}"} for i in range(35)]
            data[name] = {"items": rows, "total": len(rows)}
        if name not in data or route.request.method != "GET":
            unexpected.append(name)
            return route.abort()
        route.fulfill(json={"ok": True, "data": data[name]})

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["TRADE_VIEW_TEST_CHROMIUM"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.route("**/*", serve)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(5000)
        page.goto("http://testserver/desk/console?trade_view=analysis#comtrade")
        page.evaluate("window.originalConsole = document.body")
        page.fill("#ta-code", "850152")
        page.click('[data-tariff-from="ta-code"]')
        expect(page.locator("#tf-hs")).to_have_value("850152")
        expect(page.locator("#tf-plot circle")).to_have_count(1)
        expect(page.locator("#tf-plot")).to_contain_text("—")
        expect(page.locator("#tf-metrics strong").nth(1)).to_have_text("—")
        page.go_back()
        expect(page.locator("#ta-code")).to_have_value("850152")
        page.go_forward()
        expect(page.locator("#trade-tariffs")).to_be_visible()
        page.fill("#tf-start", "2021")
        page.click("#tf-query-local")
        expect(page.locator("#tf-key")).to_contain_text("2021")
        page.click("#tf-gta")
        expect(page.locator("#gta-hs")).to_have_value("850152")
        page.click("#gta-tariffs")
        expect(page.locator("#tf-start")).to_have_value("2021")
        page.click('[data-trade-section="customs"]')
        expect(page.locator("#trade-customs")).to_be_visible()
        page.click('[data-trade-section="comtrade"]')
        expect(page.locator("#ct-analysis")).to_be_visible()
        assert page.evaluate("window.originalConsole === document.body")
        assert "/desk/console?" in page.url
        page.click('[data-trade-section="customs"]')
        page.get_by_role("button", name="查看", exact=True).click()
        expect(page.locator("#customs-detail-rows a")).to_have_count(3)
        page.locator("#customs-detail-rows a").first.click()
        expect(page.locator("#ct-obs-code")).to_have_value("010121")
        expect(page.locator("#ct-obs-reporter")).to_have_value("156")
        expect(page.locator("#ct-obs-from")).to_have_value("2025-03")
        expect(page.locator("#ct-obs-partner")).to_have_value("")
        assert "partner_code=502" not in page.url
        page.go_back()
        expect(page.locator("#customs-detail")).to_be_visible()
        assert "revision=13" in page.url
        page.click('[data-trade-section="comtrade"]')
        page.click("#ct-show-ledger")
        page.click("#ct-details > summary")
        head = page.locator("#ct-head th").first
        expect(head).to_be_visible()
        page.evaluate("""() => {
            window.firstHeader = document.querySelector('#ct-head th');
            const area = firstHeader.closest('.table-scroll');
            area.scrollLeft = 85;
            area.scrollTop = 90;
            area.scrollIntoView({block:'center'});
        }""")
        measure = """() => Array.from(document.querySelectorAll('#ct-head th'), th => {
            const box = th.getBoundingClientRect();
            return [box.x,box.y,box.width];
        })"""
        before = page.evaluate(measure)
        page.locator("#ct-details").dispatch_event("toggle")
        expect(page.locator("#ct-rows tr").first).to_contain_text("update 2")
        assert page.evaluate("window.firstHeader === document.querySelector('#ct-head th')")
        assert page.evaluate(measure) == before
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto("http://testserver/desk/tariffs/")
        expect(page.locator("#tf-hs")).to_have_value("")
        expect(page.locator("#tf-no-title")).to_contain_text("选择要查询的商品")
        page.goto("http://testserver/desk/tariffs/?hs_code=010121&start=2021&end=2024")
        expect(page.locator("#tf-hs")).to_have_value("010121")
        assert "/desk/console?" in page.url and "trade_view=tariffs" in page.url
        for tab in ["tariffs", "customs", "gta", "comtrade"]:
            page.click(f'[data-trade-section="{tab}"]')
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
        assert not errors and not unexpected, (errors, unexpected)
