from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List
import json
import numpy as np
import pandas as pd


@dataclass
class MarketProfileResult:
    profile: Dict[str, object]
    json_path: Path


class MarketProfileAggregator:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _distribution_stats(series: pd.Series) -> Dict[str, float]:
        clean = pd.to_numeric(series, errors="coerce").dropna()
        if clean.empty:
            return {}
        return {
            "count": int(clean.count()),
            "mean": float(clean.mean()),
            "median": float(clean.median()),
            "std": float(clean.std(ddof=1)) if len(clean) > 1 else 0.0,
            "min": float(clean.min()),
            "p10": float(clean.quantile(0.10)),
            "p25": float(clean.quantile(0.25)),
            "p50": float(clean.quantile(0.50)),
            "p75": float(clean.quantile(0.75)),
            "p90": float(clean.quantile(0.90)),
            "max": float(clean.max()),
        }

    def _market_labels(self, snapshot: pd.DataFrame) -> Dict[str, str]:
        adv_ratio = (snapshot["pct_chg_1d"] > 0).mean()
        avg_ret = snapshot["pct_chg_1d"].mean()
        high_vol_ratio = snapshot["high_volatility"].mean()

        if adv_ratio >= 0.60 and avg_ret >= 0.8:
            bias = "bullish"
        elif adv_ratio <= 0.40 and avg_ret <= -0.8:
            bias = "bearish"
        else:
            bias = "mixed"

        if avg_ret >= 1.2 and (snapshot["return_5d"] > 0).mean() >= 0.55:
            strength = "strong"
        elif avg_ret <= -1.2 and (snapshot["return_5d"] < 0).mean() >= 0.55:
            strength = "weak"
        else:
            strength = "normal"

        if high_vol_ratio >= 0.35:
            vol = "expanding"
        elif high_vol_ratio <= 0.18:
            vol = "shrinking"
        else:
            vol = "normal"
        return {
            "market_bias": bias,
            "market_strength": strength,
            "market_volatility": vol,
        }

    def build(self, snapshot: pd.DataFrame, trade_date: str) -> MarketProfileResult:
        if snapshot.empty:
            raise ValueError("Snapshot is empty; cannot build market profile")
        snapshot = snapshot.copy()
        profile = {
            "trade_date": str(pd.to_datetime(trade_date).date()),
            "universe_size": int(len(snapshot)),
            "returns_distribution": {
                "pct_chg_1d": self._distribution_stats(snapshot["pct_chg_1d"]),
                "return_5d": self._distribution_stats(snapshot["return_5d"]),
                "return_20d": self._distribution_stats(snapshot["return_20d"]),
            },
            "market_breadth": {
                "advancers": int((snapshot["pct_chg_1d"] > 0).sum()),
                "decliners": int((snapshot["pct_chg_1d"] < 0).sum()),
                "flat": int((snapshot["pct_chg_1d"] == 0).sum()),
                "up_ratio": float((snapshot["pct_chg_1d"] > 0).mean()),
                "big_up_ratio_3pct": float((snapshot["pct_chg_1d"] >= 3).mean()),
                "big_up_ratio_5pct": float((snapshot["pct_chg_1d"] >= 5).mean()),
                "big_down_ratio_3pct": float((snapshot["pct_chg_1d"] <= -3).mean()),
                "big_down_ratio_5pct": float((snapshot["pct_chg_1d"] <= -5).mean()),
            },
            "volatility_structure": {
                "amplitude": self._distribution_stats(snapshot["amplitude"]),
                "high_volatility_ratio": float(snapshot["high_volatility"].mean()),
                "long_upper_shadow_ratio": float(snapshot["long_upper_shadow"].mean()),
                "long_lower_shadow_ratio": float(snapshot["long_lower_shadow"].mean()),
                "large_body_bull_ratio": float(snapshot["large_body_bull"].mean()),
                "large_body_bear_ratio": float(snapshot["large_body_bear"].mean()),
            },
            "volume_structure": {
                "volume_ratio_5d": self._distribution_stats(snapshot["volume_ratio_5d"]),
                "volume_expand_ratio": float((snapshot["volume_ratio_5d"] >= 1.5).mean()),
                "volume_shrink_ratio": float((snapshot["volume_ratio_5d"] <= 0.7).mean()),
                "extreme_volume_expand_ratio": float((snapshot["volume_ratio_5d"] >= 2.0).mean()),
            },
            "trend_structure": {
                "new_high_20d_ratio": float(snapshot["new_high_20d"].mean()),
                "new_low_20d_ratio": float(snapshot["new_low_20d"].mean()),
                "close_above_ma5_ratio": float(snapshot["close_above_ma5"].mean()),
                "close_above_ma20_ratio": float(snapshot["close_above_ma20"].mean()),
                "continuous_up_ratio": float((snapshot["streak_up"] >= 2).mean()),
                "continuous_down_ratio": float((snapshot["streak_down"] >= 2).mean()),
            },
        }
        profile["labels"] = self._market_labels(snapshot)
        path = self.output_dir / f"market_profile_{pd.to_datetime(trade_date).strftime('%Y-%m-%d')}.json"
        with path.open("w", encoding="utf-8") as f:
            json.dump(profile, f, ensure_ascii=False, indent=2)
        return MarketProfileResult(profile=profile, json_path=path)
