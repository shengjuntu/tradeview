# TradeView

TradeView is a self-hosted platform for analyzing global trade flows, tracking tariff changes, and tracing supply chains with input-output tables.

**How much of an export's value comes from imported inputs?** For every ¥100 of exports from China's machinery and equipment sector in 2023, TradeView's model attributes **¥22.75** to imported inputs. Domestic suppliers accounted for ¥13.41 of that total, more than the exporting sector imported directly.

[Reproduce the estimate](#trace-the-imports-behind-exports) offline with the bundled data, or explore your own data through the web console, REST API, and Model Context Protocol (MCP) tools.

[Quick start](#quick-start) · [Data sources](#data-sources) · [REST API](#query-monthly-trade) · [MCP tools](#connect-an-ai-assistant) · [Development](#development) · [License](#license)

## What you can investigate

| Research question | Where to start |
| --- | --- |
| Which markets are buying more of a product? | Look up its Harmonized System (HS) code, rank import markets over comparable months, and inspect supplier shares. |
| What changed in China's trade balance? | Follow the import and export flows in a Sankey diagram, select a partner, and break down the year-over-year change by product. |
| When did a tariff change take effect? | Compare annual WITS schedules, then look for dated measures in imported WTO–IMF records. Annual differences alone cannot establish an effective date. |
| How dependent is an industry on foreign suppliers? | Use input-output tables to separate direct purchases from imports embedded in domestic supply chains. |

TradeView stores collected data locally. Monthly research queries return each value alongside its coverage status and available source identifiers.

## Quick start

Use **Python 3.10 or later**. If you already have the source, start in the repository root and skip the first two commands.

```sh
git clone https://github.com/shengjuntu/tradeview.git
cd tradeview
python -m venv .venv
```

Activate it with `source .venv/bin/activate` on macOS or Linux, or `.\.venv\Scripts\Activate.ps1` in Windows PowerShell. Then install the package and start the server.

```sh
python -m pip install -e .
trade-view-server run --config config/settings.yaml
```

Open the [web console](http://127.0.0.1:8718/console), [interactive API docs](http://127.0.0.1:8718/docs), or [health check](http://127.0.0.1:8718/api/v1/system/health). The console opens on the stock market page. Go directly to [global trade](http://127.0.0.1:8718/console#comtrade) or [input-output tables](http://127.0.0.1:8718/input-output/) for the trade research tools.

The web interface and most linked guides are in Chinese.

## Trace the imports behind exports

After installation, run this example in Python. It needs no server or API key. The bundled 2023 table from China's National Bureau of Statistics groups machinery, transport equipment, electronics, electrical equipment, and other equipment under sector `S09`.

```python
from trade_view.input_output import nbs
from trade_view.input_output.linkages import analyse

table = nbs.compile_table(2023)
exports = analyse(table, "S09")["exports"]

print(f"Direct imports     {exports['direct'] / exports['base']:.2%}")
print(f"Indirect imports   {exports['indirect'] / exports['base']:.2%}")
print(f"Total import share {exports['share']:.2%}")
```

| Imported inputs | Share of sector export value |
| --- | ---: |
| Purchased directly by the exporting sector | 9.34% |
| Purchased upstream by domestic suppliers | 13.41% |
| **Total** | **22.75%** |

The model holds input requirements per unit of output fixed. Individual exporters may source inputs differently from the sector average.

Compare the [underlying results by sector and year](examples/input-output/China-IOT-2002-2023.csv) or inspect the [calculation](src/trade_view/input_output/linkages.py). Sector codes can change meaning across editions. Check the [classification notes](docs/INPUT-OUTPUT.md) before comparing years.

## Input-output workbench

TradeView 5.40 through 5.46 add a dedicated input-output workflow. Select several source-years and submit collection jobs together, inspect bounded previews of the archived original files, open a standard matrix view for `Z`, `Y`, `A`, `L`, and `x`, compare multiple years with SVG curves, screen industries with basic forward and backward linkage indicators, calculate economic input-output footprints, bind validated environmental satellite accounts with registered provenance, audit account coverage, rank environmental contributions by share, compare and export multi-year environmental footprints, decompose environmental changes across intensity, technology, and final demand effects, and compare installed MRIO sources. The matrix summary reports dimensions, total output, coefficient range, and multiplier range before loading a window of cells.

The standardization and Leontief calculations use [`pymrio`](https://github.com/IndEcol/pymrio) 0.8. TradeView keeps source-specific parsers, units, classifications, checksums, and validation rules around that common calculation layer. Install the optional group explicitly when working from a minimal environment.

```sh
python -m pip install -e ".[mrio]"
```

The first-stage API is documented in [the input-output guide](docs/INPUT-OUTPUT.md). Other trade modules remain separate while this workbench is being expanded with annual comparisons, curves, and additional MRIO applications.

## Data sources

Open [Global Trade](http://127.0.0.1:8718/console#comtrade) (全球贸易) to switch between UN Comtrade, China Customs, Global Trade Alert and tariff history. Start with a six-digit HS code in the trade data or market analysis view, then follow it into policy or tariff research. Select markets in each source because their country codes differ.

The tariff view reads local records first. Use **更新 WITS** to fetch rates or **导入 WTO–IMF 文件** to import changes. A dot marks a zero rate and a dash marks a missing observation. The year-over-year comparison requires two consecutive years with the same HS edition and rate type.

| Source | What you can do | Getting started |
| --- | --- | --- |
| [UN Comtrade](docs/COMTRADE.md) | Collect monthly imports and exports, compare partners, and inspect product concentration and seasonality. | Configure a subscription key in the [trade console](http://127.0.0.1:8718/console#comtrade). |
| [China Customs](docs/CUSTOMS-IMPORT.md) | Review monthly scope, currency, and revisions before archiving a table. | [Import](http://127.0.0.1:8718/console?trade_view=customs#comtrade) a CSV or XLSX export. |
| [WITS and WTO–IMF](docs/TARIFFS.md) | Compare annual tariffs across markets and review individual changes by implementation date. | [Query WITS](http://127.0.0.1:8718/console?trade_view=tariffs#comtrade) on demand or supply a WTO–IMF file. |
| [Global Trade Alert](docs/GTA.md) | Compare policy announcements with monthly trade around the announcement or implementation date. | Enter a GTA key in the [policy workspace](http://127.0.0.1:8718/console?trade_view=gta#comtrade) or set `TRADE_VIEW_GTA_API_KEY`. |
| [Input-output tables](docs/INPUT-OUTPUT.md) | Estimate import content, trace value added, and compare production stages across economies. | Try the offline example above or import the bundled [Eurostat FIGARO 2020 archive](examples/input-output/FIGARO-2020.zip). |

Optional modules cover Chinese equities, company filings, commodity prices, and overseas market indicators. Install the extras you need, for example `python -m pip install -e ".[tushare,prices,overseas]"`. Tushare collection reads `TUSHARE_TOKEN`.

## Keep A-share data current

With the Tushare extra installed and `TUSHARE_TOKEN` set, the server refreshes listed stocks and the trading calendar in the background. It checks for the current trading day’s daily bars from 15:00 Shanghai time. If the provider has yet to publish them, it retries about every 30 seconds until 17:00. An additional check at 17:05 picks up revisions to earlier batches. The browser can stay closed.

Accounts with separate A-share daily RT access can set `collection.stock_auto.realtime` to `true` and restart the server. Intraday snapshots refresh about every five seconds during trading sessions and stay out of the historical candle store. See [automatic updates and permissions](docs/STOCK-AUTO.md) for intervals, optional indicators and status endpoints.

## Query monthly trade

With the server running, this request asks for the value of China's soybean imports from all partners in January 2024. The six-digit code `120190` excludes seed soybeans.

```python
import httpx

response = httpx.get(
    "http://127.0.0.1:8718/api/v1/research-trade/monthly",
    params={
        "source": "un_comtrade",
        "metric": "trade_value",
        "reporter_code": 156,
        "partner_code": 0,
        "flow_code": "M",
        "classification_code": "H6",
        "cmd_code": "120190",
        "period": "202401",
    },
)
response.raise_for_status()
record = response.json()
print(record["coverage"]["local"], record["value"], record["unit"])
```

A fresh installation prints `missing None USD`. This endpoint reads the local collection. Once you collect the relevant month, repeat the query and inspect `record["evidence"]` for source files and revision information. A reported zero stays `0`. An unverified value stays `null` in JSON.

The monthly endpoint currently supports the Comtrade `trade_value` metric for China as reporter. For other reporters, check [available metrics](http://127.0.0.1:8718/api/v1/research-trade/capabilities) or use the broader [trade analysis endpoints](docs/TRADE_ANALYSIS_MCP.md). See the [research API contract](docs/RESEARCH-TRADE-V1.md) for coverage and unit definitions.

## Connect an AI assistant

Point an MCP client at `http://127.0.0.1:8718/mcp` using Streamable HTTP. The read-only tools query the same local trade data as the console. For clients that use stdio, launch `trade-view-mcp` with `TRADE_VIEW_URL` set to the running server's base URL.

> For HS 120190, which markets had the largest increase in import value from January–June 2023 to January–June 2024? Rank them by the change in US dollars. Show which markets you excluded because of missing months.

Use `search_hs` to confirm the product and `rank_import_markets` to compare markets. The publication catalog returned by `list_trade_availability` can include months you have yet to download. See the [tool reference and client configuration](docs/TRADE_ANALYSIS_MCP.md).

## Configuration and storage

- [config/settings.yaml](config/settings.yaml) defaults to `127.0.0.1:8718`. Run `trade-view-server doctor --config config/settings.yaml --json` to check the resolved paths and package version.
- By default, TradeView stores data under `stock_data/` and logs under `outputs/logs/`. Run one server process per data directory. Stop it and back up the directory before [upgrading](docs/UPGRADE_V5.md).
- Set a stable, private `TRADE_VIEW_APP_SECRET_KEY` before saving a Comtrade subscription key. Keep it across restarts and upgrades so the server can read saved credentials.
- To require an API key, set `TRADE_VIEW_API_KEY` in the server environment and send it as `X-API-Key` on REST requests. Give MCP clients a separate `TRADE_VIEW_MCP_API_KEY`. Setting the MCP key alone leaves the management API unprotected.
- Keep credentials, private datasets, and runtime databases out of version control.

## Development

Install the development dependencies and run the test suite from the repository root.

```sh
python -m pip install -e ".[dev,tushare]"
python -m pytest -q
```

Start with the [server routes](src/trade_view/server/routes/), [Comtrade collector](src/trade_view/comtrade/), [tariff comparisons](src/trade_view/tariffs/), [input-output models](src/trade_view/input_output/), or [tests](tests/).

## License

Copyright © 2026 [shengjuntu](https://github.com/shengjuntu). TradeView is distributed under the [MIT License](LICENSE).

The [Global Trade Collector](src/trade_view/comtrade/LICENSE), [Bootstrap](src/trade_view/hs_catalog/static/vendor/bootstrap.LICENSE.txt), and [Unicode data](src/trade_view/gta/UNICODE-LICENSE.txt) retain their own notices. Third-party datasets and API access remain subject to each provider's terms.
