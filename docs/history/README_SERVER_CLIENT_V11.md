# TradeView Server/Client V11

This version service-izes the app in single-user local mode.

## What changed
- Added local FastAPI server under `src/trade_view/server/`
- Added HTTP client under `src/trade_view/clients/http_client.py`
- CLI commands now call the local REST server
- Observe GUI now uses `RemoteObserveService` and queries the server
- DuckDB stays internal to the server app

## New CLI commands

```bash
trade-view server-run
trade-view server-health
```

## Suggested startup flow

```bash
trade-view server-run
```

In another shell:

```bash
trade-view server-health
trade-view sync-daily --mode incremental --end 20260418
trade-view observe-scan-events --all-watch --recent-days 240
trade-view observe-gui
```

## Config
The server uses:

```yaml
server:
  host: 127.0.0.1
  port: 8718
  base_url: http://127.0.0.1:8718
  timeout: 180
```

## Dependencies
Added:
- fastapi
- uvicorn
- requests

Install/update with your preferred method, e.g.:

```bash
pip install -e .
```

## Notes
This is a synchronous first-cut service layer. Long operations still run inline through REST.
A later version can move heavy scan/analyze operations to proper background jobs.
