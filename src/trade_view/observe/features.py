from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

try:  # pragma: no cover - optional dependency
    import talib  # type: ignore
    HAS_TALIB = True
except Exception:  # pragma: no cover - optional dependency
    talib = None
    HAS_TALIB = False


TA_FEATURE_VERSION = "ta_feature_v1"


def _series(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df.columns:
        return pd.Series(np.nan, index=df.index, dtype="float64")
    return pd.to_numeric(df[col], errors="coerce")


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False, min_periods=span).mean()


def _sma(series: pd.Series, window: int) -> pd.Series:
    return series.rolling(window, min_periods=window).mean()


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    parts = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    )
    return parts.max(axis=1)


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    tr = _true_range(high, low, close)
    return tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    diff = close.diff()
    up = diff.clip(lower=0)
    down = -diff.clip(upper=0)
    avg_up = up.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_down = down.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_up / avg_down.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _macd(close: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    ema12 = _ema(close, 12)
    ema26 = _ema(close, 26)
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False, min_periods=9).mean()
    hist = macd - signal
    return macd, signal, hist


def _bbands(close: pd.Series, period: int = 20, std_dev: float = 2.0) -> tuple[pd.Series, pd.Series, pd.Series]:
    mid = close.rolling(period, min_periods=period).mean()
    std = close.rolling(period, min_periods=period).std(ddof=0)
    upper = mid + std_dev * std
    lower = mid - std_dev * std
    return upper, mid, lower


def _obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    direction = np.sign(close.diff().fillna(0.0))
    direction = direction.replace(0, np.nan).ffill().fillna(0.0)
    return (direction * volume.fillna(0.0)).cumsum()


def _mfi(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, period: int = 14) -> pd.Series:
    tp = (high + low + close) / 3.0
    rmf = tp * volume
    prev_tp = tp.shift(1)
    pos = rmf.where(tp > prev_tp, 0.0)
    neg = rmf.where(tp < prev_tp, 0.0)
    pos_sum = pos.rolling(period, min_periods=period).sum()
    neg_sum = neg.rolling(period, min_periods=period).sum()
    ratio = pos_sum / neg_sum.replace(0, np.nan)
    return 100 - (100 / (1 + ratio))


def _adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    tr = _true_range(high, low, close)
    atr = tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus_di = 100 * pd.Series(plus_dm, index=high.index).ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr.replace(0, np.nan)
    minus_di = 100 * pd.Series(minus_dm, index=high.index).ewm(alpha=1 / period, adjust=False, min_periods=period).mean() / atr.replace(0, np.nan)
    dx = ((plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)) * 100
    return dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def _add_basic_pattern_fallbacks(out: pd.DataFrame) -> None:
    # 100/-100 conventions roughly match TA-Lib pattern outputs
    bull_engulf = (
        (out["close"].shift(1) < out["open"].shift(1))
        & (out["close"] > out["open"])
        & (out["open"] <= out[["open", "close"]].shift(1).min(axis=1))
        & (out["close"] >= out[["open", "close"]].shift(1).max(axis=1))
    )
    bear_engulf = (
        (out["close"].shift(1) > out["open"].shift(1))
        & (out["close"] < out["open"])
        & (out["open"] >= out[["open", "close"]].shift(1).max(axis=1))
        & (out["close"] <= out[["open", "close"]].shift(1).min(axis=1))
    )
    out["cdl_engulfing"] = np.select([bull_engulf, bear_engulf], [100, -100], default=0)
    out["cdl_hammer"] = np.where(
        (out["lower_shadow_ratio"] >= 0.5)
        & (out["upper_shadow_ratio"] <= 0.2)
        & (out["body_ratio"] <= 0.35)
        & (out["close_pos_in_range"] >= 0.55),
        100,
        0,
    )
    out["cdl_shooting_star"] = np.where(
        (out["upper_shadow_ratio"] >= 0.5)
        & (out["lower_shadow_ratio"] <= 0.2)
        & (out["body_ratio"] <= 0.35)
        & (out["close_pos_in_range"] <= 0.45),
        -100,
        0,
    )
    out["cdl_doji"] = np.where(out["body_ratio"] <= 0.1, 100, 0)
    out["cdl_morning_star"] = 0
    out["cdl_evening_star"] = 0


def build_feature_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if out.empty:
        return out
    out["trade_date"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.tz_localize(None)
    for col in ["open", "high", "low", "close", "volume", "pre_close", "amount", "turnover_rate"]:
        out[col] = _series(out, col)
    out = out.dropna(subset=["trade_date", "open", "high", "low", "close"]).sort_values("trade_date").reset_index(drop=True)
    if out.empty:
        return out

    out["pre_close"] = out["pre_close"].fillna(out["close"].shift(1))
    out["range"] = (out["high"] - out["low"]).clip(lower=0)
    out["range_pct"] = out["range"] / out["pre_close"].replace(0, np.nan)
    out["body"] = (out["close"] - out["open"]).abs()
    out["body_ratio"] = out["body"] / out["range"].replace(0, np.nan)
    out["upper_shadow"] = out["high"] - out[["open", "close"]].max(axis=1)
    out["lower_shadow"] = out[["open", "close"]].min(axis=1) - out["low"]
    out["upper_shadow_ratio"] = out["upper_shadow"] / out["range"].replace(0, np.nan)
    out["lower_shadow_ratio"] = out["lower_shadow"] / out["range"].replace(0, np.nan)
    out["close_pos_in_range"] = (out["close"] - out["low"]) / out["range"].replace(0, np.nan)
    out["pct_change"] = (out["close"] / out["pre_close"].replace(0, np.nan) - 1.0) * 100.0
    prev_high = out["high"].shift(1)
    prev_low = out["low"].shift(1)
    out["gap_up_pct"] = (out["low"] / prev_high.replace(0, np.nan) - 1.0) * 100.0
    out["gap_down_pct"] = (out["high"] / prev_low.replace(0, np.nan) - 1.0) * 100.0
    out["volume_ma5"] = out["volume"].rolling(5, min_periods=2).mean()
    out["volume_ma20"] = out["volume"].rolling(20, min_periods=5).mean()
    out["volume_ratio_5d"] = out["volume"] / out["volume_ma5"].replace(0, np.nan)
    out["volume_ratio_20d"] = out["volume"] / out["volume_ma20"].replace(0, np.nan)
    out["rolling_high_20"] = out["high"].rolling(20, min_periods=5).max()
    out["rolling_low_20"] = out["low"].rolling(20, min_periods=5).min()
    out["rolling_high_60"] = out["high"].rolling(60, min_periods=10).max()
    out["rolling_low_60"] = out["low"].rolling(60, min_periods=10).min()
    out["distance_to_high_20"] = out["close"] / out["rolling_high_20"].replace(0, np.nan) - 1.0
    out["distance_to_low_20"] = out["close"] / out["rolling_low_20"].replace(0, np.nan) - 1.0

    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    volume = out["volume"].fillna(0.0).astype(float)

    if HAS_TALIB:
        out["sma_5"] = talib.SMA(close.values, timeperiod=5)
        out["sma_10"] = talib.SMA(close.values, timeperiod=10)
        out["sma_20"] = talib.SMA(close.values, timeperiod=20)
        out["sma_60"] = talib.SMA(close.values, timeperiod=60)
        out["ema_5"] = talib.EMA(close.values, timeperiod=5)
        out["ema_10"] = talib.EMA(close.values, timeperiod=10)
        out["ema_20"] = talib.EMA(close.values, timeperiod=20)
        out["atr_14"] = talib.ATR(high.values, low.values, close.values, timeperiod=14)
        out["natr_14"] = talib.NATR(high.values, low.values, close.values, timeperiod=14)
        upper, middle, lower = talib.BBANDS(close.values, timeperiod=20, nbdevup=2, nbdevdn=2)
        out["bb_upper"] = upper
        out["bb_middle"] = middle
        out["bb_lower"] = lower
        out["rsi_14"] = talib.RSI(close.values, timeperiod=14)
        macd, macd_signal, macd_hist = talib.MACD(close.values, fastperiod=12, slowperiod=26, signalperiod=9)
        out["macd"] = macd
        out["macd_signal"] = macd_signal
        out["macd_hist"] = macd_hist
        out["adx_14"] = talib.ADX(high.values, low.values, close.values, timeperiod=14)
        out["obv"] = talib.OBV(close.values, volume.values)
        out["mfi_14"] = talib.MFI(high.values, low.values, close.values, volume.values, timeperiod=14)
        out["cdl_hammer"] = talib.CDLHAMMER(out["open"].values, high.values, low.values, close.values)
        out["cdl_shooting_star"] = talib.CDLSHOOTINGSTAR(out["open"].values, high.values, low.values, close.values)
        out["cdl_engulfing"] = talib.CDLENGULFING(out["open"].values, high.values, low.values, close.values)
        out["cdl_doji"] = talib.CDLDOJI(out["open"].values, high.values, low.values, close.values)
        out["cdl_morning_star"] = talib.CDLMORNINGSTAR(out["open"].values, high.values, low.values, close.values)
        out["cdl_evening_star"] = talib.CDLEVENINGSTAR(out["open"].values, high.values, low.values, close.values)
    else:
        out["sma_5"] = _sma(close, 5)
        out["sma_10"] = _sma(close, 10)
        out["sma_20"] = _sma(close, 20)
        out["sma_60"] = _sma(close, 60)
        out["ema_5"] = _ema(close, 5)
        out["ema_10"] = _ema(close, 10)
        out["ema_20"] = _ema(close, 20)
        out["atr_14"] = _atr(high, low, close, 14)
        out["natr_14"] = out["atr_14"] / close.replace(0, np.nan) * 100.0
        bb_upper, bb_middle, bb_lower = _bbands(close, 20, 2.0)
        out["bb_upper"] = bb_upper
        out["bb_middle"] = bb_middle
        out["bb_lower"] = bb_lower
        out["rsi_14"] = _rsi(close, 14)
        macd, macd_signal, macd_hist = _macd(close)
        out["macd"] = macd
        out["macd_signal"] = macd_signal
        out["macd_hist"] = macd_hist
        out["adx_14"] = _adx(high, low, close, 14)
        out["obv"] = _obv(close, volume)
        out["mfi_14"] = _mfi(high, low, close, volume, 14)
        _add_basic_pattern_fallbacks(out)

    out["bb_width"] = out["bb_upper"] - out["bb_lower"]
    out["bb_width_pct"] = out["bb_width"] / out["bb_middle"].replace(0, np.nan)
    out["atr_ratio_20"] = out["atr_14"] / out["atr_14"].rolling(20, min_periods=5).mean().replace(0, np.nan)
    out["bb_width_ratio_20"] = out["bb_width_pct"] / out["bb_width_pct"].rolling(20, min_periods=5).mean().replace(0, np.nan)
    out["close_above_sma_20"] = (out["close"] > out["sma_20"]).astype("Int64")
    out["close_above_ema_20"] = (out["close"] > out["ema_20"]).astype("Int64")
    out["ma_spread_5_20"] = (out["ema_5"] / out["ema_20"].replace(0, np.nan) - 1.0) * 100.0
    out["macd_hist_increasing"] = (out["macd_hist"] > out["macd_hist"].shift(1)).astype("Int64")
    out["adx_trending_up"] = (out["adx_14"] > out["adx_14"].shift(1)).astype("Int64")
    out["small_body_flag"] = (out["body_ratio"] <= 0.2).astype(int)
    out["narrow_range_flag"] = (
        (out["range_pct"] <= out["range_pct"].rolling(20, min_periods=5).mean() * 0.7).fillna(False)
    ).astype(int)
    out["bb_squeeze_flag"] = (
        (out["bb_width_ratio_20"] <= 0.8).fillna(False)
    ).astype(int)
    out["atr_contract_flag"] = (
        (out["atr_ratio_20"] <= 0.85).fillna(False)
    ).astype(int)
    return out


def talib_install_hint() -> str:
    return (
        "Install TA-Lib for stronger feature extraction. Official wrapper supports `python -m pip install TA-Lib`; "
        "binary wheels include the C library on many platforms, and Conda users can install `libta-lib` plus `TA-Lib`."
    )
