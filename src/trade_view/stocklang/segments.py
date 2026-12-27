from __future__ import annotations

import json
import math
import pandas as pd
import numpy as np

from .features import detect_pivots

SEGMENT_VERSION = "v3"


def _rolling_r2(arr: np.ndarray) -> float:
    if len(arr) < 3:
        return 0.0
    x = np.arange(len(arr), dtype=float)
    y = np.asarray(arr, dtype=float)
    y_mean = y.mean()
    denom = ((y - y_mean) ** 2).sum()
    if denom <= 1e-12:
        return 0.0
    slope, intercept = np.polyfit(x, y, 1)
    fitted = slope * x + intercept
    ss_res = ((y - fitted) ** 2).sum()
    return float(max(0.0, 1.0 - ss_res / denom))


def _max_drawdown(arr: np.ndarray) -> float:
    peak = np.maximum.accumulate(arr)
    dd = arr / peak - 1.0
    return float(np.min(dd))


def build_segments(df: pd.DataFrame, min_bars: int = 4) -> pd.DataFrame:
    pivots = detect_pivots(df)
    if len(pivots) < 2:
        return pd.DataFrame(columns=[
            "symbol","segment_id","start_date","end_date","bars","start_price","end_price","high_price","low_price",
            "pct_change","annualized_slope","r2","volatility","efficiency_ratio","max_drawdown",
            "segment_type","segment_strength","breakout_flag","breakdown_flag","pullback_flag","reversal_flag","base_flag",
            "prev_segment_type","next_segment_type","segment_tags_json","segment_summary","segment_version",
        ])
    rows = []
    symbol = str(df["symbol"].iloc[0]).zfill(6)
    for idx in range(1, len(pivots)):
        a = pivots.iloc[idx - 1]
        b = pivots.iloc[idx]
        i0, i1 = int(a["pivot_idx"]), int(b["pivot_idx"])
        if i1 - i0 + 1 < min_bars:
            continue
        seg_df = df.iloc[i0:i1+1].copy()
        close = seg_df["close"].astype(float)
        start_price = float(close.iloc[0])
        end_price = float(close.iloc[-1])
        pct_change = end_price / start_price - 1.0
        bars = len(seg_df)
        annualized_slope = float(np.log(max(end_price, 1e-9) / max(start_price, 1e-9)) / max(bars, 1) * 252)
        r2 = _rolling_r2(np.log(close.values))
        rets = close.pct_change().dropna()
        volatility = float(rets.std(ddof=0)) if len(rets) else 0.0
        path = float(close.diff().abs().sum())
        efficiency = abs(end_price - start_price) / path if path > 1e-12 else 0.0
        max_dd = _max_drawdown(close.values)
        high_price = float(seg_df["high"].max()) if "high" in seg_df.columns else float(close.max())
        low_price = float(seg_df["low"].min()) if "low" in seg_df.columns else float(close.min())

        if pct_change > 0.08 and r2 > 0.55 and efficiency > 0.4 and max_dd > -0.08:
            seg_type = "UP_STEADY"
        elif pct_change > 0.12 and volatility > 0.03:
            seg_type = "UP_ACCEL"
        elif pct_change < -0.08 and r2 > 0.55 and efficiency > 0.4:
            seg_type = "DOWN_STEADY"
        elif pct_change < -0.12 and volatility > 0.03:
            seg_type = "DOWN_ACCEL"
        elif abs(pct_change) < 0.06 and volatility < 0.02:
            seg_type = "RANGE_TIGHT"
        else:
            seg_type = "RANGE_WIDE"

        if a["pivot_type"] == "LOW" and b["pivot_type"] == "HIGH" and pct_change > 0 and r2 > 0.45 and i0 > 0:
            seg_type = "REVERSAL_UP" if pct_change > 0.05 else seg_type
        if a["pivot_type"] == "HIGH" and b["pivot_type"] == "LOW" and pct_change < 0 and r2 > 0.45 and i0 > 0:
            seg_type = "REVERSAL_DOWN" if pct_change < -0.05 else seg_type

        row = {
            "symbol": symbol,
            "segment_id": f"{symbol}_{idx:04d}",
            "start_date": seg_df["trade_date"].iloc[0],
            "end_date": seg_df["trade_date"].iloc[-1],
            "bars": bars,
            "start_price": start_price,
            "end_price": end_price,
            "high_price": high_price,
            "low_price": low_price,
            "pct_change": pct_change,
            "annualized_slope": annualized_slope,
            "r2": r2,
            "volatility": volatility,
            "efficiency_ratio": efficiency,
            "max_drawdown": max_dd,
            "segment_type": seg_type,
            "segment_strength": abs(pct_change) * (1 + r2),
            "breakout_flag": bool(seg_type in {"UP_ACCEL", "REVERSAL_UP"} and end_price >= high_price * 0.99),
            "breakdown_flag": bool(seg_type in {"DOWN_ACCEL", "REVERSAL_DOWN"} and end_price <= low_price * 1.01),
            "pullback_flag": bool(seg_type in {"RANGE_WIDE"} and pct_change < 0),
            "reversal_flag": bool(seg_type in {"REVERSAL_UP", "REVERSAL_DOWN"}),
            "base_flag": bool(seg_type == "RANGE_TIGHT"),
            "prev_segment_type": None,
            "next_segment_type": None,
            "segment_tags_json": json.dumps([seg_type], ensure_ascii=False),
            "segment_summary": f"{seg_df['trade_date'].iloc[0].date()} 到 {seg_df['trade_date'].iloc[-1].date()} 为 {seg_type} 段，涨跌幅 {pct_change:.2%}。",
            "segment_version": SEGMENT_VERSION,
        }
        rows.append(row)
    segs = pd.DataFrame(rows)
    if segs.empty:
        return segs
    segs = segs.sort_values(["symbol", "start_date"]).reset_index(drop=True)
    segs["prev_segment_type"] = segs["segment_type"].shift(1)
    segs["next_segment_type"] = segs["segment_type"].shift(-1)
    return segs
