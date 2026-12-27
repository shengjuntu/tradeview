from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Optional, Any

import pandas as pd

from .events import EVENT_LABELS

NARRATIVE_RULE_VERSION = "narrative_candidate_v1"
NARRATIVE_CANDIDATE_LABELS = {
    "weak_to_strong_candidate": "弱转强候选",
    "strong_to_weak_candidate": "强转弱候选",
    "pullback_confirmation_candidate": "回踩确认候选",
    "high_level_divergence_candidate": "高位分歧候选",
    "bottom_base_completed_candidate": "底部蓄势完成候选",
    "isolated_impulse_up_candidate": "孤立脉冲上涨候选",
}


@dataclass
class NarrativeCandidate:
    symbol: str
    candidate_type: str
    event_date: date
    window_start: Optional[date]
    window_end: Optional[date]
    phase: Optional[str]
    direction: Optional[str]
    polarity: Optional[str]
    strength: float
    confidence: float
    summary: str
    features: dict
    evidence_events: list[dict]
    rule_version: str = NARRATIVE_RULE_VERSION

    def to_row(self, candidate_id: str) -> tuple[Any, ...]:
        ts = pd.Timestamp.now().tz_localize(None)
        return (
            candidate_id,
            self.symbol,
            self.candidate_type,
            pd.Timestamp(self.event_date).tz_localize(None) if not isinstance(self.event_date, pd.Timestamp) else self.event_date.tz_localize(None) if self.event_date.tz is not None else self.event_date,
            pd.Timestamp(self.window_start).tz_localize(None) if self.window_start else None,
            pd.Timestamp(self.window_end).tz_localize(None) if self.window_end else None,
            self.phase,
            self.direction,
            self.polarity,
            float(self.strength),
            float(self.confidence),
            self.summary,
            json.dumps(self.features, ensure_ascii=False),
            json.dumps(self.evidence_events, ensure_ascii=False),
            self.rule_version,
            ts,
        )


class NarrativeCandidateDetector:
    name = "base"
    version = "1.0"

    def detect(self, symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
        raise NotImplementedError


def _parse_jsonish(v: Any) -> dict:
    if v is None:
        return {}
    if isinstance(v, dict):
        return v
    try:
        if pd.isna(v):
            return {}
    except Exception:
        pass
    if isinstance(v, str) and v.strip():
        try:
            data = json.loads(v)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def normalize_events_df(events_df: pd.DataFrame) -> pd.DataFrame:
    df = events_df.copy() if events_df is not None else pd.DataFrame()
    if df.empty:
        return df
    if "event_date" in df.columns:
        df["event_date"] = pd.to_datetime(df["event_date"], errors="coerce").dt.tz_localize(None)
    if "window_start" in df.columns:
        df["window_start"] = pd.to_datetime(df["window_start"], errors="coerce").dt.tz_localize(None)
    if "window_end" in df.columns:
        df["window_end"] = pd.to_datetime(df["window_end"], errors="coerce").dt.tz_localize(None)
    if "features_json" in df.columns:
        df["features"] = df["features_json"].apply(_parse_jsonish)
    else:
        df["features"] = [{} for _ in range(len(df))]
    return df.sort_values(["event_date", "created_at"], ascending=[False, False], na_position="last").reset_index(drop=True)


def latest_event(events_df: pd.DataFrame, event_type: str, lookback_days: int | None = None, as_of_date: Any = None) -> Optional[dict]:
    if events_df is None or events_df.empty:
        return None
    df = events_df[events_df["event_type"] == event_type].copy()
    if df.empty:
        return None
    if as_of_date is not None:
        as_of = pd.Timestamp(as_of_date).tz_localize(None)
        df = df[df["event_date"] <= as_of]
    if lookback_days is not None and not df.empty:
        end_date = pd.Timestamp(as_of_date).tz_localize(None) if as_of_date is not None else pd.Timestamp(df["event_date"].max()).tz_localize(None)
        start_date = end_date - pd.Timedelta(days=int(lookback_days))
        df = df[df["event_date"] >= start_date]
    if df.empty:
        return None
    row = df.iloc[0]
    return {col: row[col] for col in df.columns}


def get_recent_events(events_df: pd.DataFrame, event_type: str, lookback_days: int, as_of_date: Any = None) -> list[dict]:
    if events_df is None or events_df.empty:
        return []
    end_date = pd.Timestamp(as_of_date).tz_localize(None) if as_of_date is not None else pd.Timestamp(events_df["event_date"].max()).tz_localize(None)
    start_date = end_date - pd.Timedelta(days=int(lookback_days))
    df = events_df[(events_df["event_type"] == event_type) & (events_df["event_date"] >= start_date) & (events_df["event_date"] <= end_date)].copy()
    return [{col: row[col] for col in df.columns} for _, row in df.sort_values(["event_date", "created_at"], ascending=[False, False]).iterrows()]


def _score(value: float, low: float, high: float) -> float:
    if value is None:
        return 0.0
    try:
        if pd.isna(value):
            return 0.0
    except Exception:
        pass
    if high <= low:
        return 1.0 if value >= high else 0.0
    return float(max(0.0, min(1.0, (float(value) - low) / (high - low))))


def _latest_close(bars_df: pd.DataFrame) -> float | None:
    if bars_df is None or bars_df.empty or "close" not in bars_df.columns:
        return None
    try:
        return float(pd.to_numeric(bars_df["close"], errors="coerce").dropna().iloc[-1])
    except Exception:
        return None


def _event_ref(ev: Optional[dict]) -> Optional[dict]:
    if not ev:
        return None
    label = EVENT_LABELS.get(str(ev.get("event_type")), str(ev.get("event_type")))
    event_date = ev.get("event_date")
    if pd.notna(event_date):
        event_date = pd.Timestamp(event_date).strftime("%Y-%m-%d")
    return {"event_type": ev.get("event_type"), "label": label, "event_date": event_date, "summary": ev.get("summary")}


def _candidate_date_from(*events: Optional[dict], fallback: Any = None):
    for ev in events:
        if ev and pd.notna(ev.get("event_date")):
            return pd.Timestamp(ev.get("event_date")).date()
    if fallback is not None:
        return pd.Timestamp(fallback).date()
    return pd.Timestamp.now().date()


def _base_high(ev: Optional[dict]) -> Optional[float]:
    if not ev:
        return None
    return _parse_jsonish(ev.get("features") if isinstance(ev.get("features"), dict) else ev.get("features_json")).get("base_high")


def _base_days(ev: Optional[dict]) -> Optional[int]:
    if not ev:
        return None
    val = _parse_jsonish(ev.get("features") if isinstance(ev.get("features"), dict) else ev.get("features_json")).get("base_days")
    try:
        return int(val) if val is not None else None
    except Exception:
        return None


class WeakToStrongCandidateDetector(NarrativeCandidateDetector):
    name = "weak_to_strong_candidate"

    def detect(self, symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
        cons = latest_event(events_df, "consolidation", 20)
        attempt = latest_event(events_df, "breakout_attempt", 7)
        confirm = latest_event(events_df, "confirmed_breakout", 7)
        vol = latest_event(events_df, "volume_expand", 7)
        fail = latest_event(events_df, "failed_breakout", 7)
        score = 0.0
        evidence = []
        if cons:
            score += 0.25; evidence.append(_event_ref(cons))
        trigger = confirm or attempt
        if trigger:
            score += 0.35; evidence.append(_event_ref(trigger))
        if vol:
            score += 0.20; evidence.append(_event_ref(vol))
        if fail is None:
            score += 0.10
        latest_close = _latest_close(bars_df)
        base_high = _base_high(cons)
        if latest_close is not None and base_high:
            score += 0.10 * (1.0 if latest_close >= base_high else 0.3)
        if score < 0.55:
            return []
        strength = min(1.0, score)
        confidence = min(1.0, 0.55 + (0.1 if confirm else 0.0) + (0.08 if cons else 0.0) + (0.07 if vol else 0.0))
        parts = []
        if cons:
            bd = _base_days(cons)
            if bd:
                parts.append(f"近{bd}日整理后")
        if confirm:
            parts.append("出现确认突破")
        elif attempt:
            parts.append("出现突破尝试")
        if vol:
            parts.append("伴随放量")
        summary = ("，".join(parts) + "，弱转强候选成立") if parts else "结构开始转强，弱转强候选成立"
        return [NarrativeCandidate(symbol, self.name, _candidate_date_from(confirm, attempt, vol, cons, fallback=bars_df.iloc[-1]["trade_date"] if not bars_df.empty else None), cons.get("window_start").date() if cons and pd.notna(cons.get("window_start")) else None, (confirm or attempt or cons).get("event_date").date() if (confirm or attempt or cons) and pd.notna((confirm or attempt or cons).get("event_date")) else None, "confirmation" if confirm else "trigger", "up", "bullish", strength, confidence, summary, {"base_high": base_high, "latest_close": latest_close, "score": score}, [e for e in evidence if e], NARRATIVE_RULE_VERSION)]


class StrongToWeakCandidateDetector(NarrativeCandidateDetector):
    name = "strong_to_weak_candidate"

    def detect(self, symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
        confirm = latest_event(events_df, "confirmed_breakout", 12)
        high = latest_event(events_df, "new_high_20d", 7)
        fail = latest_event(events_df, "failed_breakout", 7)
        upper = latest_event(events_df, "long_upper_shadow", 5)
        vol = latest_event(events_df, "volume_expand", 5)
        score = 0.0
        evidence = []
        if confirm or high:
            score += 0.22; evidence.append(_event_ref(confirm or high))
        if fail:
            score += 0.38; evidence.append(_event_ref(fail))
        if upper:
            score += 0.20; evidence.append(_event_ref(upper))
        if vol:
            score += 0.15; evidence.append(_event_ref(vol))
        latest_close = _latest_close(bars_df)
        base_high = _base_high(confirm)
        if latest_close is not None and base_high:
            if latest_close < base_high:
                score += 0.10
        if score < 0.5:
            return []
        strength = min(1.0, score)
        confidence = min(1.0, 0.5 + (0.18 if fail else 0.0) + (0.1 if upper else 0.0))
        summary = "前期强势后出现明显分歧，强转弱候选成立" if fail or upper else "强势结构开始松动，强转弱候选成立"
        anchor = fail or upper or high or confirm
        return [NarrativeCandidate(symbol, self.name, _candidate_date_from(anchor, fallback=bars_df.iloc[-1]["trade_date"] if not bars_df.empty else None), confirm.get("window_start").date() if confirm and pd.notna(confirm.get("window_start")) else None, pd.Timestamp(anchor.get("event_date")).date() if anchor and pd.notna(anchor.get("event_date")) else None, "failure" if fail else "exhaustion", "down", "bearish", strength, confidence, summary, {"base_high": base_high, "latest_close": latest_close, "score": score}, [e for e in evidence if e], NARRATIVE_RULE_VERSION)]


class PullbackConfirmationCandidateDetector(NarrativeCandidateDetector):
    name = "pullback_confirmation_candidate"

    def detect(self, symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
        confirm = latest_event(events_df, "confirmed_breakout", 12)
        pullback = latest_event(events_df, "pullback_after_breakout", 12)
        shrink = latest_event(events_df, "volume_shrink", 7)
        if not confirm or not pullback:
            return []
        evidence = [_event_ref(confirm), _event_ref(pullback)]
        score = 0.40 + 0.30
        if shrink:
            score += 0.15; evidence.append(_event_ref(shrink))
        features = _parse_jsonish(pullback.get("features") if isinstance(pullback.get("features"), dict) else pullback.get("features_json"))
        low_vs = features.get("low_vs_base_pct")
        if low_vs is not None:
            score += 0.15 * (1.0 if float(low_vs) >= -1.0 else 0.5)
        strength = min(1.0, score)
        confidence = min(1.0, 0.68 + (0.12 if shrink else 0.0))
        summary = "突破后缩量回踩，回踩确认候选成立" if shrink else "突破后回踩不破位，回踩确认候选成立"
        return [NarrativeCandidate(symbol, self.name, _candidate_date_from(pullback), confirm.get("window_start").date() if pd.notna(confirm.get("window_start")) else None, pd.Timestamp(pullback.get("event_date")).date(), "continuation", "up", "bullish", strength, confidence, summary, {"score": score, **features}, [e for e in evidence if e], NARRATIVE_RULE_VERSION)]


class HighLevelDivergenceCandidateDetector(NarrativeCandidateDetector):
    name = "high_level_divergence_candidate"

    def detect(self, symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
        high = latest_event(events_df, "new_high_20d", 7)
        upper = latest_event(events_df, "long_upper_shadow", 5)
        vol = latest_event(events_df, "volume_expand", 5)
        fail = latest_event(events_df, "failed_breakout", 7)
        score = 0.0
        evidence = []
        if high:
            score += 0.25; evidence.append(_event_ref(high))
        if upper:
            score += 0.25; evidence.append(_event_ref(upper))
        if vol:
            score += 0.20; evidence.append(_event_ref(vol))
        if fail:
            score += 0.20; evidence.append(_event_ref(fail))
        if score < 0.55:
            return []
        summary = "高位冲高后分歧明显，具备高位分歧候选特征"
        return [NarrativeCandidate(symbol, self.name, _candidate_date_from(fail, upper, high), None, pd.Timestamp((fail or upper or high).get("event_date")).date(), "exhaustion" if not fail else "failure", "down", "bearish", min(1.0, score), min(1.0, 0.58 + (0.14 if fail else 0.0)), summary, {"score": score}, [e for e in evidence if e], NARRATIVE_RULE_VERSION)]


class BottomBaseCompletedCandidateDetector(NarrativeCandidateDetector):
    name = "bottom_base_completed_candidate"

    def detect(self, symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
        cons = latest_event(events_df, "consolidation", 25)
        if not cons:
            return []
        new_low = latest_event(events_df, "new_low_20d", 10)
        lower = latest_event(events_df, "long_lower_shadow", 10)
        features = _parse_jsonish(cons.get("features") if isinstance(cons.get("features"), dict) else cons.get("features_json"))
        base_days = features.get("base_days") or 0
        base_amp = features.get("base_amp") or 99
        score = 0.0
        evidence = [_event_ref(cons)]
        score += 0.35 * _score(base_days, 6, 15)
        score += 0.25 * _score(14 - float(base_amp), 0.0, 10.0)
        if new_low is None:
            score += 0.20
        if lower:
            score += 0.15; evidence.append(_event_ref(lower))
        if score < 0.5:
            return []
        summary = "底部整理趋于完成，具备底部蓄势完成候选特征"
        return [NarrativeCandidate(symbol, self.name, _candidate_date_from(lower, cons), cons.get("window_start").date() if pd.notna(cons.get("window_start")) else None, cons.get("window_end").date() if pd.notna(cons.get("window_end")) else None, "setup", "up", "bullish", min(1.0, score), min(1.0, 0.55 + (0.08 if lower else 0.0)), summary, {"score": score, **features}, [e for e in evidence if e], NARRATIVE_RULE_VERSION)]


class IsolatedImpulseUpCandidateDetector(NarrativeCandidateDetector):
    name = "isolated_impulse_up_candidate"

    def detect(self, symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
        vol = latest_event(events_df, "volume_expand", 3)
        high = latest_event(events_df, "new_high_20d", 3)
        cons = latest_event(events_df, "consolidation", 15)
        confirm = latest_event(events_df, "confirmed_breakout", 10)
        if not vol or (cons is not None or confirm is not None):
            return []
        score = 0.45
        evidence = [_event_ref(vol)]
        if high:
            score += 0.20; evidence.append(_event_ref(high))
        latest_close = _latest_close(bars_df)
        if bars_df is not None and not bars_df.empty and len(bars_df) >= 2:
            prev_close = pd.to_numeric(bars_df["close"], errors="coerce").iloc[-2]
            if pd.notna(prev_close) and latest_close is not None and prev_close > 0:
                score += 0.20 * _score((latest_close / float(prev_close) - 1.0) * 100.0, 2.0, 8.0)
        score += 0.15
        if score < 0.6:
            return []
        summary = "近期出现孤立脉冲上涨，结构支撑不足"
        return [NarrativeCandidate(symbol, self.name, _candidate_date_from(high, vol), None, pd.Timestamp((high or vol).get("event_date")).date(), "trigger", "up", "mixed", min(1.0, score), 0.68, summary, {"score": score, "latest_close": latest_close}, [e for e in evidence if e], NARRATIVE_RULE_VERSION)]


def detect_narrative_candidates(symbol: str, bars_df: pd.DataFrame, events_df: pd.DataFrame, context: dict | None = None) -> list[NarrativeCandidate]:
    events_df = normalize_events_df(events_df)
    detectors = [
        WeakToStrongCandidateDetector(),
        StrongToWeakCandidateDetector(),
        PullbackConfirmationCandidateDetector(),
        HighLevelDivergenceCandidateDetector(),
        BottomBaseCompletedCandidateDetector(),
        IsolatedImpulseUpCandidateDetector(),
    ]
    out: list[NarrativeCandidate] = []
    for detector in detectors:
        try:
            out.extend(detector.detect(symbol, bars_df, events_df, context=context))
        except Exception:
            continue
    out.sort(key=lambda x: (x.event_date, x.confidence, x.strength), reverse=True)
    return out
