# TA-Lib Feature Layer V8

This version strengthens `observe-scan-events` with a dedicated feature layer.

## What changed

- Added `src/trade_view/observe/features.py`
- `scan_symbol_events(...)` now builds a unified feature frame first
- Prefers TA-Lib when available, falls back to Pandas/Numpy implementations otherwise
- Strengthens structural event detection with:
  - EMA/SMA
  - ATR/NATR
  - BBANDS and squeeze-like contraction
  - RSI
  - MACD / MACD histogram
  - ADX
  - OBV / MFI
- Adds candlestick pattern recognition events:
  - `candle_hammer`
  - `candle_shooting_star`
  - `candle_engulfing_bull`
  - `candle_engulfing_bear`
  - `candle_doji`
  - `candle_morning_star`
  - `candle_evening_star`

## Install TA-Lib (recommended)

Official wrapper supports:

```bash
python -m pip install TA-Lib
```

Project extra:

```bash
pip install -e .[ta_features]
```

If TA-Lib is unavailable, the project still runs and falls back to basic feature implementations.

## Notes

This version does **not** change the overall architecture.

Pipeline remains:

```text
sync-daily
-> observe-scan-events
-> observe-scan-narrative
-> observe-analyze-narrative
-> observe-gui
```

TA-Lib only strengthens the feature and event layers.
