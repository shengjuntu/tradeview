from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Iterable, Optional

import numpy as np
import pandas as pd

from .features import HAS_TALIB, TA_FEATURE_VERSION, build_feature_frame


EVENT_RULE_VERSION = "event_v2_talib"
STRUCTURE_EVENT_TYPES = [
    "consolidation",
    "breakout_attempt",
    "confirmed_breakout",
    "failed_breakout",
    "pullback_after_breakout",
]

PATTERN_EVENT_TYPES = [
    "candle_hammer",
    "candle_shooting_star",
    "candle_engulfing_bull",
    "candle_engulfing_bear",
    "candle_doji",
    "candle_morning_star",
    "candle_evening_star",
]

EVENT_LABELS = {
    "long_upper_shadow": "长上影",
    "long_lower_shadow": "长下影",
    "gap_up": "跳空高开",
    "gap_down": "跳空低开",
    "volume_expand": "放量",
    "volume_shrink": "缩量",
    "new_high_20d": "20日新高",
    "new_low_20d": "20日新低",
    "consolidation": "整理结构",
    "breakout_attempt": "突破尝试",
    "confirmed_breakout": "确认突破",
    "failed_breakout": "突破失败",
    "pullback_after_breakout": "突破后回踩",
    "candle_hammer": "锤子线",
    "candle_shooting_star": "流星线",
    "candle_engulfing_bull": "看涨吞没",
    "candle_engulfing_bear": "看跌吞没",
    "candle_doji": "十字星",
    "candle_morning_star": "晨星",
    "candle_evening_star": "暮星",
}


@dataclass
class EventRecord:
    symbol: str
    event_type: str
    event_level: str
    event_date: pd.Timestamp
    window_start: pd.Timestamp
    window_end: pd.Timestamp
    direction: str
    polarity: str
    phase: str
    strength: float
    confidence: float
    detector_name: str
    rule_version: str
    rule_params_json: dict[str, Any]
    features_json: dict[str, Any]
    summary: str
    source_bar_date: pd.Timestamp
    market_regime: Optional[str] = None
    sector_regime: Optional[str] = None
    parent_keys: Optional[list[str]] = None
    event_key: Optional[str] = None

    def to_row(self, event_id: str) -> tuple[Any, ...]:
        return (
            event_id,
            self.symbol,
            self.event_type,
            self.event_level,
            self.event_date,
            self.window_start,
            self.window_end,
            self.direction,
            self.polarity,
            self.phase,
            self.strength,
            self.confidence,
            self.market_regime,
            self.sector_regime,
            self.detector_name,
            self.rule_version,
            json.dumps(self.rule_params_json, ensure_ascii=False),
            json.dumps(self.features_json, ensure_ascii=False),
            self.summary,
            self.source_bar_date,
            True,
            pd.Timestamp.now().tz_localize(None),
            pd.Timestamp.now().tz_localize(None),
        )


def new_event_id(prefix: str = "kevt") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def normalize_daily_features(df: pd.DataFrame) -> pd.DataFrame:
    bars = build_feature_frame(df)
    if bars.empty:
        return bars
    bars.attrs["feature_version"] = TA_FEATURE_VERSION
    bars.attrs["talib_enabled"] = HAS_TALIB
    return bars


def _score(value: float, low: float, high: float) -> float:
    if pd.isna(value):
        return 0.0
    if high <= low:
        return 1.0 if value >= high else 0.0
    return float(max(0.0, min(1.0, (value - low) / (high - low))))


def detect_atomic_events(symbol: str, bars: pd.DataFrame) -> list[EventRecord]:
    events: list[EventRecord] = []
    if bars.empty:
        return events
    talib_enabled = bool(bars.attrs.get("talib_enabled", False))
    for row in bars.itertuples(index=False):
        d = pd.Timestamp(getattr(row, "trade_date"))
        base_kwargs = {
            "symbol": symbol,
            "event_level": "atomic",
            "event_date": d,
            "window_start": d,
            "window_end": d,
            "detector_name": "atomic_talib_v1" if talib_enabled else "atomic_basic_v1",
            "rule_version": EVENT_RULE_VERSION,
            "source_bar_date": d,
        }
        upper_shadow_ratio = _to_float(getattr(row, "upper_shadow_ratio"), np.nan)
        lower_shadow_ratio = _to_float(getattr(row, "lower_shadow_ratio"), np.nan)
        body_ratio = _to_float(getattr(row, "body_ratio"), np.nan)
        volume_ratio_5d = _to_float(getattr(row, "volume_ratio_5d"), np.nan)
        pct_change = _to_float(getattr(row, "pct_change"), 0.0)
        rsi_14 = _to_float(getattr(row, "rsi_14", np.nan), np.nan)
        adx_14 = _to_float(getattr(row, "adx_14", np.nan), np.nan)
        macd_hist = _to_float(getattr(row, "macd_hist", np.nan), np.nan)

        if pd.notna(upper_shadow_ratio) and upper_shadow_ratio >= 0.4 and body_ratio <= 0.35:
            events.append(EventRecord(event_type="long_upper_shadow", direction="down", polarity="bearish", phase="exhaustion", strength=_score(float(upper_shadow_ratio), 0.4, 0.7), confidence=0.9, rule_params_json={"upper_shadow_ratio_min": 0.4, "body_ratio_max": 0.35}, features_json={"upper_shadow_ratio": _to_float(upper_shadow_ratio), "body_ratio": _to_float(body_ratio), "rsi_14": rsi_14, "adx_14": adx_14}, summary="单日出现长上影，收盘承接一般", **base_kwargs))
        if pd.notna(lower_shadow_ratio) and lower_shadow_ratio >= 0.4 and body_ratio <= 0.35:
            events.append(EventRecord(event_type="long_lower_shadow", direction="up", polarity="bullish", phase="setup", strength=_score(float(lower_shadow_ratio), 0.4, 0.7), confidence=0.9, rule_params_json={"lower_shadow_ratio_min": 0.4, "body_ratio_max": 0.35}, features_json={"lower_shadow_ratio": _to_float(lower_shadow_ratio), "body_ratio": _to_float(body_ratio), "rsi_14": rsi_14, "adx_14": adx_14}, summary="单日出现长下影，下方承接增强", **base_kwargs))
        if pd.notna(volume_ratio_5d) and volume_ratio_5d >= 1.8:
            events.append(EventRecord(event_type="volume_expand", direction="up" if pct_change >= 0 else "down", polarity="bullish" if pct_change >= 0 else "bearish", phase="trigger", strength=_score(float(volume_ratio_5d), 1.8, 3.0), confidence=0.95, rule_params_json={"volume_ratio_5d_min": 1.8}, features_json={"volume_ratio_5d": volume_ratio_5d, "pct_change": pct_change, "obv": _to_float(getattr(row, "obv", np.nan), np.nan)}, summary="成交量相对5日均量显著放大", **base_kwargs))
        if pd.notna(volume_ratio_5d) and volume_ratio_5d <= 0.7:
            events.append(EventRecord(event_type="volume_shrink", direction="none", polarity="neutral", phase="setup", strength=_score(0.7 - float(volume_ratio_5d), 0.0, 0.4), confidence=0.85, rule_params_json={"volume_ratio_5d_max": 0.7}, features_json={"volume_ratio_5d": volume_ratio_5d}, summary="成交量相对5日均量明显收缩", **base_kwargs))
        if pd.notna(getattr(row, "rolling_high_20")) and getattr(row, "high") >= getattr(row, "rolling_high_20"):
            events.append(EventRecord(event_type="new_high_20d", direction="up", polarity="bullish", phase="trigger", strength=min(1.0, 0.6 + _score(_to_float(getattr(row, "distance_to_high_20"), 0.0) * -100, -2.0, 0.5) * 0.2 + _score(rsi_14, 50, 70) * 0.2), confidence=0.95, rule_params_json={"lookback": 20}, features_json={"high": _to_float(getattr(row, "high")), "rolling_high_20": _to_float(getattr(row, "rolling_high_20")), "rsi_14": rsi_14, "macd_hist": macd_hist}, summary="价格创出近20日新高", **base_kwargs))
        if pd.notna(getattr(row, "rolling_low_20")) and getattr(row, "low") <= getattr(row, "rolling_low_20"):
            events.append(EventRecord(event_type="new_low_20d", direction="down", polarity="bearish", phase="trigger", strength=min(1.0, 0.6 + _score(50 - (rsi_14 if pd.notna(rsi_14) else 50), 0, 20) * 0.2 + _score(-macd_hist if pd.notna(macd_hist) else 0.0, 0.0, 0.5) * 0.2), confidence=0.95, rule_params_json={"lookback": 20}, features_json={"low": _to_float(getattr(row, "low")), "rolling_low_20": _to_float(getattr(row, "rolling_low_20")), "rsi_14": rsi_14, "macd_hist": macd_hist}, summary="价格创出近20日新低", **base_kwargs))

        pattern_specs = [
            ("candle_hammer", _to_float(getattr(row, "cdl_hammer", 0), 0.0), "up", "bullish", "setup", "出现锤子线形态，低位承接值得关注"),
            ("candle_shooting_star", _to_float(getattr(row, "cdl_shooting_star", 0), 0.0), "down", "bearish", "exhaustion", "出现流星线形态，高位分歧加大"),
            ("candle_doji", _to_float(getattr(row, "cdl_doji", 0), 0.0), "none", "neutral", "setup", "出现十字星形态，市场暂时犹豫"),
            ("candle_morning_star", _to_float(getattr(row, "cdl_morning_star", 0), 0.0), "up", "bullish", "setup", "出现晨星形态，反转迹象增强"),
            ("candle_evening_star", _to_float(getattr(row, "cdl_evening_star", 0), 0.0), "down", "bearish", "failure", "出现暮星形态，转弱风险上升"),
        ]
        engulf = _to_float(getattr(row, "cdl_engulfing", 0), 0.0)
        if engulf > 0:
            pattern_specs.append(("candle_engulfing_bull", engulf, "up", "bullish", "trigger", "出现看涨吞没形态，买盘力量增强"))
        elif engulf < 0:
            pattern_specs.append(("candle_engulfing_bear", engulf, "down", "bearish", "trigger", "出现看跌吞没形态，抛压增强"))

        for event_type, raw_signal, direction, polarity, phase, summary in pattern_specs:
            if pd.isna(raw_signal) or abs(raw_signal) < 1:
                continue
            events.append(
                EventRecord(
                    event_type=event_type,
                    direction=direction,
                    polarity=polarity,
                    phase=phase,
                    strength=min(1.0, abs(float(raw_signal)) / 100.0),
                    confidence=0.88 if talib_enabled else 0.72,
                    rule_params_json={"source": "TA-Lib" if talib_enabled else "fallback"},
                    features_json={
                        "pattern_signal": _to_float(raw_signal),
                        "body_ratio": _to_float(body_ratio),
                        "upper_shadow_ratio": _to_float(upper_shadow_ratio),
                        "lower_shadow_ratio": _to_float(lower_shadow_ratio),
                        "rsi_14": rsi_14,
                    },
                    summary=summary,
                    **base_kwargs,
                )
            )

    for idx in range(1, len(bars)):
        prev = bars.iloc[idx - 1]
        row = bars.iloc[idx]
        d = pd.Timestamp(row["trade_date"])
        base_kwargs = {
            "symbol": symbol,
            "event_level": "atomic",
            "event_date": d,
            "window_start": d,
            "window_end": d,
            "detector_name": "atomic_talib_v1" if talib_enabled else "atomic_basic_v1",
            "rule_version": EVENT_RULE_VERSION,
            "source_bar_date": d,
        }
        if pd.notna(prev["high"]) and row["low"] > prev["high"]:
            events.append(EventRecord(event_type="gap_up", direction="up", polarity="bullish", phase="trigger", strength=_score((row["low"] / prev["high"] - 1.0) * 100.0, 0.0, 4.0), confidence=0.95, rule_params_json={"definition": "low > prev_high"}, features_json={"prev_high": _to_float(prev["high"]), "low": _to_float(row["low"]), "gap_up_pct": _to_float(row.get("gap_up_pct"), np.nan)}, summary="当日形成向上跳空缺口", **base_kwargs))
        if pd.notna(prev["low"]) and row["high"] < prev["low"]:
            events.append(EventRecord(event_type="gap_down", direction="down", polarity="bearish", phase="trigger", strength=_score((1.0 - row["high"] / prev["low"]) * 100.0, 0.0, 4.0), confidence=0.95, rule_params_json={"definition": "high < prev_low"}, features_json={"prev_low": _to_float(prev["low"]), "high": _to_float(row["high"]), "gap_down_pct": _to_float(row.get("gap_down_pct"), np.nan)}, summary="当日形成向下跳空缺口", **base_kwargs))
    return events


def detect_structural_events(symbol: str, bars: pd.DataFrame) -> tuple[list[EventRecord], list[tuple[str, str, str]]]:
    events: list[EventRecord] = []
    links: list[tuple[str, str, str]] = []
    if bars.empty or len(bars) < 8:
        return events, links

    bases: list[dict[str, Any]] = []
    breakout_candidates: list[dict[str, Any]] = []
    confirmed_events: list[dict[str, Any]] = []
    seen_windows: set[tuple[int, int]] = set()

    for idx in range(4, len(bars)):
        best_base: Optional[dict[str, Any]] = None
        for length in range(15, 4, -1):
            start = idx - length + 1
            if start < 0:
                continue
            window = bars.iloc[start:idx + 1].copy()
            base_high = float(window["high"].max())
            base_low = float(window["low"].min())
            if base_low <= 0:
                continue
            amp = base_high / base_low - 1.0
            small_ratio = float(window["small_body_flag"].mean()) if "small_body_flag" in window.columns else 0.0
            narrow_ratio = float(window["narrow_range_flag"].mean()) if "narrow_range_flag" in window.columns else 0.0
            bb_squeeze_ratio = float(window["bb_squeeze_flag"].mean()) if "bb_squeeze_flag" in window.columns else 0.0
            atr_contract_ratio = float(window["atr_contract_flag"].mean()) if "atr_contract_flag" in window.columns else 0.0
            avg_vol_ratio = float(window["volume_ratio_5d"].dropna().mean()) if window["volume_ratio_5d"].notna().any() else np.nan
            adx_mean = float(window["adx_14"].dropna().mean()) if "adx_14" in window.columns and window["adx_14"].notna().any() else np.nan
            base_ok = amp <= 0.14 and (
                small_ratio >= 0.25
                or narrow_ratio >= 0.25
                or bb_squeeze_ratio >= 0.3
                or atr_contract_ratio >= 0.3
                or (pd.notna(avg_vol_ratio) and avg_vol_ratio <= 1.05)
            )
            if base_ok:
                best_base = {
                    "start": start,
                    "end": idx,
                    "start_date": pd.Timestamp(window.iloc[0]["trade_date"]),
                    "end_date": pd.Timestamp(window.iloc[-1]["trade_date"]),
                    "base_high": base_high,
                    "base_low": base_low,
                    "amp": amp,
                    "days": int(length),
                    "small_ratio": small_ratio,
                    "narrow_ratio": narrow_ratio,
                    "bb_squeeze_ratio": bb_squeeze_ratio,
                    "atr_contract_ratio": atr_contract_ratio,
                    "adx_mean": adx_mean,
                }
                break
        if best_base and (best_base["start"], best_base["end"]) not in seen_windows:
            seen_windows.add((best_base["start"], best_base["end"]))
            event_key = f"consolidation:{best_base['start']}:{best_base['end']}"
            strength = float(min(1.0, (0.18 - best_base["amp"]) / 0.18 * 0.35 + best_base["small_ratio"] * 0.15 + best_base["narrow_ratio"] * 0.15 + best_base["bb_squeeze_ratio"] * 0.2 + best_base["atr_contract_ratio"] * 0.15))
            events.append(
                EventRecord(
                    symbol=symbol,
                    event_type="consolidation",
                    event_level="structural",
                    event_date=best_base["end_date"],
                    window_start=best_base["start_date"],
                    window_end=best_base["end_date"],
                    direction="none",
                    polarity="neutral",
                    phase="setup",
                    strength=max(0.05, strength),
                    confidence=0.84,
                    detector_name="structure_talib_v1",
                    rule_version=EVENT_RULE_VERSION,
                    rule_params_json={"amp_threshold": 0.14, "min_days": 5, "max_days": 15, "use_bb_squeeze": True, "use_atr_contract": True},
                    features_json={"base_high": best_base["base_high"], "base_low": best_base["base_low"], "base_amp": best_base["amp"] * 100.0, "base_days": best_base["days"], "small_ratio": best_base["small_ratio"], "narrow_ratio": best_base["narrow_ratio"], "bb_squeeze_ratio": best_base["bb_squeeze_ratio"], "atr_contract_ratio": best_base["atr_contract_ratio"], "adx_mean": best_base["adx_mean"]},
                    summary=f"近{best_base['days']}日形成整理结构，振幅约{best_base['amp'] * 100:.1f}%且波动收敛",
                    source_bar_date=best_base["end_date"],
                    event_key=event_key,
                )
            )
            bases.append(best_base)

    for idx in range(1, len(bars)):
        row = bars.iloc[idx]
        row_date = pd.Timestamp(row["trade_date"])
        recent_bases = [b for b in bases if 0 <= idx - b["end"] <= 5]
        if not recent_bases:
            continue
        base = sorted(recent_bases, key=lambda x: (idx - x["end"], -x["days"]))[0]
        base_high = float(base["base_high"])
        close_above = float(row["close"] / base_high - 1.0) if base_high > 0 else 0.0
        intraday_break = float(row["high"] / base_high - 1.0) if base_high > 0 else 0.0
        volume_ratio = _to_float(row.get("volume_ratio_5d"), np.nan)
        close_pos = _to_float(row.get("close_pos_in_range"), np.nan)
        bb_width_ratio = _to_float(row.get("bb_width_ratio_20"), np.nan)
        adx_14 = _to_float(row.get("adx_14"), np.nan)
        adx_up = _to_float(row.get("adx_trending_up"), 0.0)
        macd_hist = _to_float(row.get("macd_hist"), np.nan)
        ema20 = _to_float(row.get("ema_20"), np.nan)
        weak_close = close_above < 0.01
        weak_pos = pd.isna(close_pos) or close_pos < 0.7
        weak_vol = pd.isna(volume_ratio) or volume_ratio < 1.5
        if intraday_break > 0 and (weak_close or weak_pos or weak_vol):
            event_key = f"breakout_attempt:{base['start']}:{idx}"
            strength = min(1.0, _score(intraday_break * 100, 0.0, 6.0) * 0.35 + _score(volume_ratio, 1.0, 2.2) * 0.2 + _score(close_pos, 0.5, 0.9) * 0.15 + _score(bb_width_ratio, 0.9, 1.4) * 0.15 + _score(adx_14, 18, 28) * 0.15)
            events.append(
                EventRecord(
                    symbol=symbol,
                    event_type="breakout_attempt",
                    event_level="structural",
                    event_date=row_date,
                    window_start=base["start_date"],
                    window_end=row_date,
                    direction="up",
                    polarity="bullish" if close_above >= 0 else "mixed",
                    phase="trigger",
                    strength=strength,
                    confidence=0.78,
                    detector_name="structure_talib_v1",
                    rule_version=EVENT_RULE_VERSION,
                    rule_params_json={"confirm_margin": 0.01, "volume_ratio_5d_min": 1.5, "bb_width_ratio_preferred": 1.0},
                    features_json={"base_high": base_high, "intraday_break_pct": intraday_break * 100.0, "close_above_base_pct": close_above * 100.0, "volume_ratio_5d": volume_ratio, "close_pos_in_range": close_pos, "base_days": base["days"], "bb_width_ratio_20": bb_width_ratio, "adx_14": adx_14, "macd_hist": macd_hist},
                    summary="价格尝试突破整理上沿，但收盘确认仍不足",
                    source_bar_date=row_date,
                    event_key=event_key,
                    parent_keys=[f"consolidation:{base['start']}:{base['end']}"]
                )
            )
            breakout_candidates.append({"type": "attempt", "idx": idx, "date": row_date, "base": base, "event_key": event_key})
        if close_above >= 0.01 and pd.notna(close_pos) and close_pos >= 0.7 and pd.notna(volume_ratio) and volume_ratio >= 1.5:
            hold_ok = True
            if idx + 2 < len(bars):
                future = bars.iloc[idx + 1: idx + 3]
                if not future.empty and (future["close"] < base_high * 0.995).any():
                    hold_ok = False
            event_key = f"confirmed_breakout:{base['start']}:{idx}"
            strength = min(1.0, _score(close_above * 100, 1.0, 6.0) * 0.25 + _score(volume_ratio, 1.5, 3.0) * 0.25 + _score(close_pos, 0.7, 1.0) * 0.15 + _score(bb_width_ratio, 1.0, 1.8) * 0.1 + _score(adx_14, 18, 35) * 0.15 + _score(macd_hist, 0.0, 0.5) * 0.1)
            events.append(
                EventRecord(
                    symbol=symbol,
                    event_type="confirmed_breakout",
                    event_level="structural",
                    event_date=row_date,
                    window_start=base["start_date"],
                    window_end=row_date,
                    direction="up",
                    polarity="bullish",
                    phase="confirmation",
                    strength=strength,
                    confidence=0.88 if hold_ok else 0.78,
                    detector_name="structure_talib_v1",
                    rule_version=EVENT_RULE_VERSION,
                    rule_params_json={"confirm_margin": 0.01, "close_pos_min": 0.7, "volume_ratio_5d_min": 1.5, "adx_preferred": 20},
                    features_json={"base_high": base_high, "close_above_base_pct": close_above * 100.0, "intraday_break_pct": intraday_break * 100.0, "volume_ratio_5d": volume_ratio, "close_pos_in_range": close_pos, "base_days": base["days"], "hold_ok": hold_ok, "bb_width_ratio_20": bb_width_ratio, "adx_14": adx_14, "adx_trending_up": adx_up, "macd_hist": macd_hist, "ema_20": ema20},
                    summary="放量站上整理平台上沿，突破得到确认",
                    source_bar_date=row_date,
                    event_key=event_key,
                    parent_keys=[f"consolidation:{base['start']}:{base['end']}"],
                )
            )
            confirmed_events.append({"idx": idx, "date": row_date, "base": base, "event_key": event_key})
            prior_attempts = [x for x in breakout_candidates if x["type"] == "attempt" and x["base"]["start"] == base["start"] and 0 <= idx - x["idx"] <= 5]
            if prior_attempts:
                links.append((event_key, prior_attempts[-1]["event_key"], "confirms"))

    for idx in range(len(bars)):
        row = bars.iloc[idx]
        row_date = pd.Timestamp(row["trade_date"])
        for conf in list(confirmed_events):
            days_after = idx - conf["idx"]
            if days_after < 1 or days_after > 10:
                continue
            base_high = float(conf["base"]["base_high"])
            volume_ratio = _to_float(row.get("volume_ratio_5d"), np.nan)
            close_price = _to_float(row.get("close"), np.nan)
            low_price = _to_float(row.get("low"), np.nan)
            atr_ratio = _to_float(row.get("atr_ratio_20"), np.nan)
            ema20 = _to_float(row.get("ema_20"), np.nan)
            rsi_14 = _to_float(row.get("rsi_14"), np.nan)
            if pd.isna(close_price) or pd.isna(low_price):
                continue
            if 1 <= days_after <= 5 and close_price < base_high * 0.995:
                event_key = f"failed_breakout:{conf['base']['start']}:{idx}"
                strength = min(1.0, _score((base_high / max(close_price, 1e-9) - 1.0) * 100.0, 0.5, 6.0) * 0.55 + _score(volume_ratio, 1.0, 2.5) * 0.2 + _score(atr_ratio, 1.0, 1.6) * 0.15 + _score(55 - (rsi_14 if pd.notna(rsi_14) else 55), 0, 20) * 0.1)
                events.append(
                    EventRecord(
                        symbol=symbol,
                        event_type="failed_breakout",
                        event_level="structural",
                        event_date=row_date,
                        window_start=conf["base"]["start_date"],
                        window_end=row_date,
                        direction="down",
                        polarity="bearish",
                        phase="failure",
                        strength=strength,
                        confidence=0.84,
                        detector_name="structure_talib_v1",
                        rule_version=EVENT_RULE_VERSION,
                        rule_params_json={"failure_days_max": 5, "fall_back_margin": 0.005},
                        features_json={"base_high": base_high, "failed_after_days": days_after, "close_below_base_pct": (close_price / base_high - 1.0) * 100.0, "volume_ratio_5d": volume_ratio, "atr_ratio_20": atr_ratio, "rsi_14": rsi_14},
                        summary=f"突破后{days_after}日内跌回平台，突破失败",
                        source_bar_date=row_date,
                        event_key=event_key,
                        parent_keys=[conf["event_key"]],
                    )
                )
                links.append((event_key, conf["event_key"], "invalidates"))
            if 2 <= days_after <= 10 and low_price <= base_high * 1.02 and close_price >= base_high * 0.995 and pd.notna(volume_ratio) and volume_ratio <= 1.2:
                event_key = f"pullback_after_breakout:{conf['base']['start']}:{idx}"
                support_ok = (pd.isna(ema20) or close_price >= ema20 * 0.985)
                strength = min(1.0, _score(1.2 - volume_ratio, 0.0, 0.6) * 0.3 + _score((1.02 - low_price / base_high) * 100.0, 0.0, 4.0) * 0.15 + _score(1.1 - (atr_ratio if pd.notna(atr_ratio) else 1.1), 0.0, 0.4) * 0.15 + (0.2 if support_ok else 0.0) + _score(rsi_14, 45, 65) * 0.2)
                events.append(
                    EventRecord(
                        symbol=symbol,
                        event_type="pullback_after_breakout",
                        event_level="structural",
                        event_date=row_date,
                        window_start=conf["date"],
                        window_end=row_date,
                        direction="mixed",
                        polarity="bullish",
                        phase="continuation",
                        strength=strength,
                        confidence=0.8,
                        detector_name="structure_talib_v1",
                        rule_version=EVENT_RULE_VERSION,
                        rule_params_json={"pullback_days_min": 2, "pullback_days_max": 10, "base_break_tolerance": 0.01, "ema20_support": True},
                        features_json={"base_high": base_high, "pullback_days": days_after, "low_vs_base_pct": (low_price / base_high - 1.0) * 100.0, "close_vs_base_pct": (close_price / base_high - 1.0) * 100.0, "volume_ratio_5d": volume_ratio, "atr_ratio_20": atr_ratio, "ema_20": ema20, "support_ok": support_ok, "rsi_14": rsi_14},
                        summary=f"突破后第{days_after}日出现缩量回踩，结构保持完整",
                        source_bar_date=row_date,
                        event_key=event_key,
                        parent_keys=[conf["event_key"]],
                    )
                )
                links.append((event_key, conf["event_key"], "follows"))
    return _dedupe_events(events), links


def _dedupe_events(events: list[EventRecord]) -> list[EventRecord]:
    seen: set[tuple[str, str, str]] = set()
    result: list[EventRecord] = []
    for event in sorted(events, key=lambda x: (x.event_date, x.event_level, x.event_type, x.window_start, x.window_end)):
        key = (event.event_type, str(event.event_date.date()), str(event.window_start.date()))
        if key in seen:
            continue
        seen.add(key)
        if not event.event_key:
            event.event_key = f"{event.event_type}:{event.event_date.date()}:{event.window_start.date()}"
        result.append(event)
    return result


def scan_symbol_events(symbol: str, daily_bars: pd.DataFrame) -> tuple[list[EventRecord], list[tuple[str, str, str]], dict[str, Any]]:
    bars = normalize_daily_features(daily_bars)
    if bars.empty:
        return [], [], {"bars_count": 0, "events_count": 0, "feature_version": TA_FEATURE_VERSION, "talib_enabled": HAS_TALIB}
    atomic_events = detect_atomic_events(symbol, bars)
    structural_events, links = detect_structural_events(symbol, bars)
    events = atomic_events + structural_events
    pattern_count = sum(1 for e in atomic_events if e.event_type in PATTERN_EVENT_TYPES)
    return events, links, {
        "bars_count": int(len(bars)),
        "events_count": int(len(events)),
        "pattern_events_count": int(pattern_count),
        "feature_version": str(bars.attrs.get("feature_version") or TA_FEATURE_VERSION),
        "talib_enabled": bool(bars.attrs.get("talib_enabled", HAS_TALIB)),
        "end_date": pd.Timestamp(bars.iloc[-1]["trade_date"]),
    }


def latest_structure_snapshot(events_df: pd.DataFrame) -> dict[str, Any]:
    if events_df is None or events_df.empty:
        return {"current_structure": None, "recent_event_summary": None, "recent_events": []}
    df = events_df.copy()
    df["event_date"] = pd.to_datetime(df["event_date"], errors="coerce")
    structural = df[df["event_level"] == "structural"].sort_values(["event_date", "created_at"], ascending=[False, False])
    current_structure = None
    recent_summary = None
    recent_events = []
    if not structural.empty:
        recent = structural.head(3).copy()
        current_structure = EVENT_LABELS.get(str(recent.iloc[0]["event_type"]), str(recent.iloc[0]["event_type"]))
        parts = []
        for _, row in recent.iterrows():
            label = EVENT_LABELS.get(str(row["event_type"]), str(row["event_type"]))
            event_date = pd.Timestamp(row["event_date"]).strftime("%Y-%m-%d") if pd.notna(row["event_date"]) else ""
            parts.append(f"{event_date} {label}")
            recent_events.append({
                "event_type": str(row["event_type"]),
                "label": label,
                "event_date": event_date,
                "summary": str(row.get("summary") or ""),
            })
        recent_summary = "；".join(parts)
    return {"current_structure": current_structure, "recent_event_summary": recent_summary, "recent_events": recent_events}


def _to_float(v: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if pd.isna(v):
            return default
    except Exception:
        pass
    try:
        return float(v)
    except Exception:
        return default
