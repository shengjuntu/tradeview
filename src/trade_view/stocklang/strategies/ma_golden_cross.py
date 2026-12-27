from __future__ import annotations

import pandas as pd
from trade_view.stocklang.domain import StrategyEvaluation


class MAGoldenCrossStrategy:
    name = "ma_golden_cross"
    description = "短周期均线金叉"

    def evaluate(self, bars: pd.DataFrame, snapshot: dict, segments: list[dict], context: dict | None = None) -> StrategyEvaluation:
        ma20 = float(snapshot.get("ma_20") or 0)
        ma60 = float(snapshot.get("ma_60") or 0)
        close = float(snapshot.get("close") or 0)
        satisfied, failed = [], []
        if close > ma20 > 0:
            satisfied.append("收盘站上 MA20")
        else:
            failed.append("收盘未站上 MA20")
        if ma20 > ma60 > 0:
            satisfied.append("MA20 在 MA60 之上")
        else:
            failed.append("MA20 尚未强于 MA60")
        score = float(snapshot.get("trend_quality_score", 0) or 0)
        matched = len(failed) == 0 and score > 0
        return StrategyEvaluation(self.name, matched, score, satisfied, failed, {"ma_20": ma20, "ma_60": ma60}, "均线金叉态势明确" if matched else "均线金叉条件不足")
