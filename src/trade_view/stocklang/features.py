from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.signal import find_peaks, savgol_filter

FEATURE_VERSION = "v3"


CORE_FEATURE_COLUMNS = [
    "symbol", "trade_date", "name", "close",
    "ret_1", "ret_5", "ret_10", "ret_20", "ret_60", "ret_120", "ret_250",
    "slope_pct_10", "slope_pct_20", "slope_pct_60",
    "r2_10", "r2_20", "r2_60",
    "ma_20", "ma_60", "ma_120",
    "ma_stack_score",
    "volatility_10", "volatility_20", "volatility_60",
    "atr_pct_14",
    "up_day_ratio_10", "up_day_ratio_20", "up_day_ratio_60",
    "direction_switch_count_10", "direction_switch_count_20",
    "efficiency_ratio_10", "efficiency_ratio_20", "efficiency_ratio_60",
    "range_pos_20", "range_pos_60", "range_pos_120", "range_pos_250",
    "pct_from_52w_high", "pct_from_52w_low",
    "max_drawdown_10", "max_drawdown_20", "max_drawdown_60", "max_drawdown_120",
    "rebound_from_recent_low_10", "rebound_from_recent_low_20", "rebound_from_recent_low_60",
    "steady_up_score", "steady_down_score", "low_position_score", "high_position_score",
    "bottoming_score", "breakout_score", "pullback_score", "choppy_score", "trend_quality_score",
    "trend_state_short", "trend_state_mid", "position_state", "volatility_state", "risk_state",
    "llm_tags_json", "llm_summary_short", "llm_summary_long",
    "feature_version",
]


def zscore_series(series: pd.Series) -> pd.Series:
    std = float(series.std(ddof=0))
    mean = float(series.mean())
    if not np.isfinite(std) or std <= 1e-12:
        return pd.Series(np.zeros(len(series)), index=series.index)
    return (series - mean) / std


def _rolling_linear_metrics(values: pd.Series, window: int) -> tuple[pd.Series, pd.Series]:
    x = np.arange(window, dtype=float)
    x_mean = x.mean()
    x_var = ((x - x_mean) ** 2).sum()

    def _slope(arr: np.ndarray) -> float:
        if np.isnan(arr).any():
            return np.nan
        y = arr.astype(float)
        y_mean = y.mean()
        return float(((x - x_mean) * (y - y_mean)).sum() / x_var)

    def _r2(arr: np.ndarray) -> float:
        if np.isnan(arr).any():
            return np.nan
        y = arr.astype(float)
        y_mean = y.mean()
        denom = ((y - y_mean) ** 2).sum()
        if denom <= 1e-12:
            return 0.0
        slope = ((x - x_mean) * (y - y_mean)).sum() / x_var
        intercept = y_mean - slope * x_mean
        fitted = intercept + slope * x
        ss_res = ((y - fitted) ** 2).sum()
        return float(max(0.0, 1.0 - ss_res / denom))

    return values.rolling(window).apply(_slope, raw=True), values.rolling(window).apply(_r2, raw=True)


def _efficiency_ratio(close: pd.Series, window: int) -> pd.Series:
    net = close.diff(window).abs()
    path = close.diff().abs().rolling(window).sum()
    return net / path.replace(0, np.nan)


def _direction_switch_count(close: pd.Series, window: int) -> pd.Series:
    sign = np.sign(close.diff()).replace(0, np.nan)
    switch = (sign != sign.shift(1)).astype(float)
    switch[(sign.isna()) | (sign.shift(1).isna())] = np.nan
    return switch.rolling(window).sum()


def _up_day_ratio(close: pd.Series, window: int) -> pd.Series:
    return (close.diff() > 0).astype(float).rolling(window).mean()


def _range_pos(close: pd.Series, window: int) -> pd.Series:
    low = close.rolling(window).min()
    high = close.rolling(window).max()
    return (close - low) / (high - low + 1e-12)


def _max_drawdown(close: pd.Series, window: int) -> pd.Series:
    def _calc(arr: np.ndarray) -> float:
        a = np.asarray(arr, dtype=float)
        if np.isnan(a).any():
            return np.nan
        peak = np.maximum.accumulate(a)
        dd = (a / peak) - 1.0
        return float(np.min(dd))
    return close.rolling(window).apply(_calc, raw=True)


def _atr_pct(df: pd.DataFrame, window: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    atr = tr.rolling(window).mean()
    return atr / df["close"]


def _savgol_or_rolling(series: pd.Series, window: int = 11, polyorder: int = 2) -> pd.Series:
    arr = pd.to_numeric(series, errors="coerce").astype(float)
    if len(arr) < 5:
        return arr.copy()
    valid_window = min(window, len(arr) if len(arr) % 2 == 1 else len(arr) - 1)
    if valid_window < 5:
        valid_window = 5 if len(arr) >= 5 else len(arr)
    if valid_window % 2 == 0:
        valid_window -= 1
    smoothed = savgol_filter(arr.to_numpy(dtype=float), window_length=valid_window, polyorder=min(polyorder, valid_window - 2), mode="interp")
    return pd.Series(smoothed, index=series.index)


def detect_pivots(df: pd.DataFrame, distance: int = 5) -> pd.DataFrame:
    close = pd.to_numeric(df["close"], errors="coerce")
    smoothed = _savgol_or_rolling(close)
    vol = close.pct_change().rolling(20).std().median()
    prominence = max(0.01, float(close.median() * max(0.015, min(0.08, (vol if pd.notna(vol) else 0.02) * 4))))
    peaks, _ = find_peaks(smoothed.to_numpy(), distance=distance, prominence=prominence)
    valleys, _ = find_peaks((-smoothed).to_numpy(), distance=distance, prominence=prominence)
    rows = []
    for idx in peaks:
        rows.append({"pivot_idx": int(idx), "pivot_date": df.iloc[idx]["trade_date"], "pivot_type": "HIGH", "pivot_price": float(df.iloc[idx].get("high", df.iloc[idx]["close"]))})
    for idx in valleys:
        rows.append({"pivot_idx": int(idx), "pivot_date": df.iloc[idx]["trade_date"], "pivot_type": "LOW", "pivot_price": float(df.iloc[idx].get("low", df.iloc[idx]["close"]))})
    pivots = pd.DataFrame(rows)
    if pivots.empty:
        return pivots
    pivots = pivots.sort_values(["pivot_idx", "pivot_type"]).reset_index(drop=True)
    compressed = []
    for row in pivots.to_dict("records"):
        if not compressed:
            compressed.append(row)
            continue
        prev = compressed[-1]
        if row["pivot_type"] == prev["pivot_type"]:
            if row["pivot_type"] == "HIGH" and row["pivot_price"] >= prev["pivot_price"]:
                compressed[-1] = row
            elif row["pivot_type"] == "LOW" and row["pivot_price"] <= prev["pivot_price"]:
                compressed[-1] = row
        else:
            compressed.append(row)
    return pd.DataFrame(compressed)


def compute_features(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.tz_localize(None)
    out = out.dropna(subset=["trade_date", "close"]).sort_values("trade_date").drop_duplicates("trade_date", keep="last").reset_index(drop=True)
    close = out["close"].astype(float)

    for n in [1, 5, 10, 20, 60, 120, 250]:
        out[f"ret_{n}"] = close.pct_change(n)

    for n in [20, 60, 120]:
        out[f"ma_{n}"] = close.rolling(n).mean()

    out["ma_stack_score"] = (
        (close > out["ma_20"]).astype(float)
        + (out["ma_20"] > out["ma_60"]).astype(float)
        + (out["ma_60"] > out["ma_120"]).astype(float)
        + (close > out["ma_60"]).astype(float)
    )

    for n in [10, 20, 60]:
        slope, r2 = _rolling_linear_metrics(np.log(close), n)
        out[f"slope_pct_{n}"] = slope
        out[f"r2_{n}"] = r2
        out[f"volatility_{n}"] = close.pct_change().rolling(n).std()
        out[f"up_day_ratio_{n}"] = _up_day_ratio(close, n)
        out[f"direction_switch_count_{n}"] = _direction_switch_count(close, n)
        out[f"efficiency_ratio_{n}"] = _efficiency_ratio(close, n)

    out["atr_pct_14"] = _atr_pct(out, 14)

    for n in [20, 60, 120, 250]:
        out[f"range_pos_{n}"] = _range_pos(close, n)

    out["pct_from_52w_high"] = close / close.rolling(250).max() - 1.0
    out["pct_from_52w_low"] = close / close.rolling(250).min() - 1.0

    for n in [10, 20, 60, 120]:
        out[f"max_drawdown_{n}"] = _max_drawdown(close, n)
    for n in [10, 20, 60]:
        out[f"rebound_from_recent_low_{n}"] = close / close.rolling(n).min() - 1.0

    # Scores (computed per-symbol first, then later comparable enough for ranking)
    out["steady_up_score"] = (
        0.9 * zscore_series(out["slope_pct_20"].fillna(0))
        + 0.8 * zscore_series(out["r2_20"].fillna(0))
        + 0.8 * zscore_series(out["efficiency_ratio_20"].fillna(0))
        + 0.6 * zscore_series(out["up_day_ratio_20"].fillna(0))
        + 0.5 * zscore_series(out["ret_20"].fillna(0))
        - 0.7 * zscore_series(out["volatility_20"].fillna(0))
        - 0.8 * zscore_series(out["max_drawdown_20"].fillna(0).abs())
    )
    out["steady_down_score"] = (
        0.9 * zscore_series((-out["slope_pct_20"]).fillna(0))
        + 0.8 * zscore_series(out["r2_20"].fillna(0))
        + 0.8 * zscore_series(out["efficiency_ratio_20"].fillna(0))
        + 0.5 * zscore_series((-out["ret_20"]).fillna(0))
        + 0.6 * zscore_series(out["max_drawdown_20"].fillna(0).abs())
    )
    out["low_position_score"] = (
        (1.0 - out["range_pos_120"].fillna(0.5))
        + 0.8 * (1.0 - out["range_pos_250"].fillna(0.5))
        + 0.6 * (-out["pct_from_52w_high"].fillna(0))
    )
    out["high_position_score"] = (
        out["range_pos_120"].fillna(0.5)
        + 0.8 * out["range_pos_250"].fillna(0.5)
        + 0.6 * out["pct_from_52w_low"].fillna(0)
    )
    out["bottoming_score"] = (
        0.9 * zscore_series((1 - out["range_pos_120"].fillna(0.5)))
        + 0.8 * zscore_series(out["slope_pct_10"].fillna(0))
        + 0.7 * zscore_series(out["ret_10"].fillna(0))
        + 0.8 * zscore_series(out["rebound_from_recent_low_20"].fillna(0))
        + 0.6 * zscore_series(out["r2_10"].fillna(0))
        - 0.6 * zscore_series(out["max_drawdown_10"].fillna(0).abs())
    )
    out["breakout_score"] = (
        0.9 * zscore_series(out["ret_10"].fillna(0))
        + 0.8 * zscore_series(out["atr_pct_14"].fillna(0))
        + 0.6 * zscore_series(out["range_pos_20"].fillna(0))
    )
    out["pullback_score"] = (
        0.8 * zscore_series((-out["ret_5"]).fillna(0))
        + 0.7 * zscore_series((out["ma_stack_score"]).fillna(0))
        + 0.5 * zscore_series((1 - out["range_pos_20"]).fillna(0.5))
    )
    out["choppy_score"] = (
        1.0 * zscore_series(out["volatility_20"].fillna(0))
        + 0.7 * zscore_series(out["direction_switch_count_20"].fillna(0))
        - 0.7 * zscore_series(out["efficiency_ratio_20"].fillna(0))
    )
    out["trend_quality_score"] = out["steady_up_score"] - out["choppy_score"]

    out["trend_state_short"] = np.select(
        [
            out["steady_up_score"] > 1.0,
            out["steady_down_score"] > 1.0,
            out["choppy_score"] > 1.0,
        ],
        ["UP_STEADY", "DOWN_STEADY", "RANGE_WIDE"],
        default="RANGE_TIGHT",
    )
    out["trend_state_mid"] = np.select(
        [
            (out["bottoming_score"] > 1.0) & (out["range_pos_120"] < 0.4),
            out["steady_up_score"] > 1.0,
            out["steady_down_score"] > 1.0,
        ],
        ["BOTTOMING", "UP_STEADY", "DOWN_STEADY"],
        default="RANGE_TIGHT",
    )
    out["position_state"] = np.select(
        [out["range_pos_120"] < 0.2, out["range_pos_120"] < 0.4, out["range_pos_120"] > 0.8, out["range_pos_120"] > 0.65],
        ["LOW_120D", "MID_LOW", "HIGH_120D", "MID_HIGH"],
        default="MID",
    )
    out["volatility_state"] = np.select(
        [out["volatility_20"] > out["volatility_20"].rolling(250, min_periods=20).median() * 1.5, out["volatility_20"] < out["volatility_20"].rolling(250, min_periods=20).median() * 0.8],
        ["HIGH", "LOW"],
        default="MEDIUM",
    )
    out["risk_state"] = np.select(
        [out["max_drawdown_20"] < -0.15, out["atr_pct_14"] > out["atr_pct_14"].rolling(250, min_periods=20).median() * 1.8],
        ["BREAKDOWN_RISK", "HIGH_VOL"],
        default="NORMAL",
    )

    tags = []
    short_summaries = []
    long_summaries = []
    for _, row in out.iterrows():
        row_tags: list[str] = []
        if row["trend_state_short"] == "UP_STEADY":
            row_tags.append("稳步上升")
        elif row["trend_state_short"] == "DOWN_STEADY":
            row_tags.append("持续下降")
        else:
            row_tags.append("震荡")
        if row["position_state"] in {"LOW_120D", "MID_LOW"}:
            row_tags.append("低位")
        elif row["position_state"] in {"HIGH_120D", "MID_HIGH"}:
            row_tags.append("高位")
        if row["trend_state_mid"] == "BOTTOMING":
            row_tags.append("低位转强候选")
        if row["risk_state"] == "HIGH_VOL":
            row_tags.append("高波动")
        tags.append(json.dumps(row_tags, ensure_ascii=False))
        short_summaries.append(f"近20日{row_tags[0]}，当前位置为{row['position_state']}，风险状态为{row['risk_state']}。")
        long_summaries.append(
            f"近20日{row_tags[0]}，20日收益率为{(row['ret_20'] or 0):.2%}，20日效率比为{(row['efficiency_ratio_20'] or 0):.2f}，"
            f"当前处于{row['position_state']}，中期状态为{row['trend_state_mid']}，风险状态为{row['risk_state']}。"
        )
    out["llm_tags_json"] = tags
    out["llm_summary_short"] = short_summaries
    out["llm_summary_long"] = long_summaries
    out["feature_version"] = FEATURE_VERSION

    for col in CORE_FEATURE_COLUMNS:
        if col not in out.columns:
            out[col] = pd.NA
    return out[CORE_FEATURE_COLUMNS].copy()
