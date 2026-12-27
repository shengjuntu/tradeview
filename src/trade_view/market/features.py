from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional
import numpy as np
import pandas as pd


@dataclass
class SnapshotFeatureConfig:
    ma_windows: tuple[int, int] = (5, 20)
    return_windows: tuple[int, int] = (5, 20)
    volume_window: int = 5
    high_low_window: int = 20
    volatility_threshold: float = 0.07
    long_shadow_threshold: float = 0.4
    body_threshold: float = 0.6


def _streak(series: pd.Series, positive: bool = True) -> int:
    count = 0
    iterable = series.fillna(0).tolist()[::-1]
    for val in iterable:
        if positive and val > 0:
            count += 1
        elif (not positive) and val < 0:
            count += 1
        else:
            break
    return count


def build_snapshot_row(df: pd.DataFrame, trade_date: pd.Timestamp, cfg: SnapshotFeatureConfig) -> Optional[Dict[str, object]]:
    df = df.copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df.sort_values("trade_date")
    if trade_date not in set(df["trade_date"]):
        return None
    idx = df.index[df["trade_date"] == trade_date][-1]
    pos = df.index.get_loc(idx)
    row = df.iloc[pos]
    history = df.iloc[: pos + 1].copy()
    if len(history) < max(cfg.return_windows + cfg.ma_windows + (cfg.high_low_window, cfg.volume_window)):
        return None

    close = history["close"].astype(float)
    high = history["high"].astype(float)
    low = history["low"].astype(float)
    open_ = history["open"].astype(float)
    volume = history["volume"].astype(float)

    current_close = float(close.iloc[-1])
    current_open = float(open_.iloc[-1])
    current_high = float(high.iloc[-1])
    current_low = float(low.iloc[-1])
    prev_close = float(close.iloc[-2]) if len(close) >= 2 else np.nan

    amplitude = (current_high - current_low) / prev_close if prev_close and not np.isnan(prev_close) else np.nan
    body = abs(current_close - current_open)
    total_range = current_high - current_low
    body_pct = body / total_range if total_range > 0 else 0.0
    upper_shadow_pct = (current_high - max(current_open, current_close)) / total_range if total_range > 0 else 0.0
    lower_shadow_pct = (min(current_open, current_close) - current_low) / total_range if total_range > 0 else 0.0

    ma5 = close.rolling(cfg.ma_windows[0]).mean().iloc[-1]
    ma20 = close.rolling(cfg.ma_windows[1]).mean().iloc[-1]
    ret5 = close.pct_change(cfg.return_windows[0]).iloc[-1] * 100
    ret20 = close.pct_change(cfg.return_windows[1]).iloc[-1] * 100
    vol_ratio = volume.iloc[-1] / volume.rolling(cfg.volume_window).mean().iloc[-1]

    high_window = high.tail(cfg.high_low_window)
    low_window = low.tail(cfg.high_low_window)

    pct_chg_1d = ((current_close - prev_close) / prev_close) * 100 if prev_close and not np.isnan(prev_close) else np.nan
    daily_returns = close.pct_change().tail(10)

    return {
        "trade_date": trade_date,
        "symbol": row.get("symbol", ""),
        "name": row.get("name", row.get("symbol", "")),
        "close": current_close,
        "pct_chg_1d": pct_chg_1d,
        "return_5d": ret5,
        "return_20d": ret20,
        "amplitude": amplitude,
        "body_pct": body_pct,
        "upper_shadow_pct": upper_shadow_pct,
        "lower_shadow_pct": lower_shadow_pct,
        "volume_ratio_5d": vol_ratio,
        "close_above_ma5": bool(current_close >= ma5),
        "close_above_ma20": bool(current_close >= ma20),
        "new_high_20d": bool(current_high >= high_window.max()),
        "new_low_20d": bool(current_low <= low_window.min()),
        "streak_up": _streak(daily_returns, positive=True),
        "streak_down": _streak(daily_returns, positive=False),
        "high_volatility": bool(amplitude >= cfg.volatility_threshold) if pd.notna(amplitude) else False,
        "long_upper_shadow": bool(upper_shadow_pct >= cfg.long_shadow_threshold),
        "long_lower_shadow": bool(lower_shadow_pct >= cfg.long_shadow_threshold),
        "large_body_bull": bool((current_close > current_open) and (body_pct >= cfg.body_threshold)),
        "large_body_bear": bool((current_close < current_open) and (body_pct >= cfg.body_threshold)),
    }
