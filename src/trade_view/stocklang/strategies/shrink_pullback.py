from __future__ import annotations

import pandas as pd
from trade_view.stocklang.domain import StrategyEvaluation


class ShrinkPullbackStrategy:
    name = "shrink_pullback"
    description = "上升趋势中的缩量回调"

    def evaluate(self, bars: pd.DataFrame, snapshot: dict, segments: list[dict], context: dict | None = None) -> StrategyEvaluation:
        satisfied, failed = [], []
        if snapshot.get("trend_state_mid") in {"UP_STEADY", "BOTTOMING"}:
            satisfied.append("中期状态支持回调买点")
        else:
            failed.append("中期状态不支持回调买点")
        if float(snapshot.get("pullback_score", 0) or 0) > 0.2:
            satisfied.append("存在回调特征")
        else:
            failed.append("回调特征不明显")
        if float(snapshot.get("ma_stack_score", 0) or 0) >= 2:
            satisfied.append("均线结构尚可")
        else:
            failed.append("均线结构偏弱")
        score = float(snapshot.get("pullback_score", 0) or 0)
        matched = len(failed) <= 1 and score > 0.2
        return StrategyEvaluation(self.name, matched, score, satisfied, failed, {"pullback_score": score}, "符合缩量回踩思路" if matched else "不符合缩量回踩")
