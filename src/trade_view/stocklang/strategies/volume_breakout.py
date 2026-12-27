from __future__ import annotations

import pandas as pd
from trade_view.stocklang.domain import StrategyEvaluation


class VolumeBreakoutStrategy:
    name = "volume_breakout"
    description = "放量突破"

    def evaluate(self, bars: pd.DataFrame, snapshot: dict, segments: list[dict], context: dict | None = None) -> StrategyEvaluation:
        satisfied, failed = [], []
        if float(snapshot.get("breakout_score", 0) or 0) > 0.5:
            satisfied.append("突破分数较高")
        else:
            failed.append("突破分数偏低")
        if float(snapshot.get("range_pos_20", 0.5) or 0.5) > 0.8:
            satisfied.append("接近短周期区间上沿")
        else:
            failed.append("未处于短周期强势位置")
        if float(snapshot.get("atr_pct_14", 0) or 0) > 0:
            satisfied.append("有足够波动性支撑突破")
        score = float(snapshot.get("breakout_score", 0) or 0)
        matched = len(failed) <= 1 and score > 0.5
        return StrategyEvaluation(self.name, matched, score, satisfied, failed, {"breakout_score": score}, "存在放量突破特征" if matched else "放量突破证据不足")
