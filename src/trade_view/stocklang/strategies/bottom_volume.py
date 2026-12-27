from __future__ import annotations

import pandas as pd
from trade_view.stocklang.domain import StrategyEvaluation


class BottomVolumeStrategy:
    name = "bottom_volume"
    description = "低位放量企稳"

    def evaluate(self, bars: pd.DataFrame, snapshot: dict, segments: list[dict], context: dict | None = None) -> StrategyEvaluation:
        satisfied, failed = [], []
        if snapshot.get("position_state") in {"LOW_120D", "MID_LOW"}:
            satisfied.append("位置偏低")
        else:
            failed.append("位置不低")
        if float(snapshot.get("bottoming_score", 0) or 0) > 0.5:
            satisfied.append("底部修复分数较高")
        else:
            failed.append("底部修复分数不足")
        if snapshot.get("trend_state_mid") == "BOTTOMING":
            satisfied.append("中期状态为 BOTTOMING")
        score = float(snapshot.get("bottoming_score", 0) or 0)
        matched = len(failed) <= 1 and score > 0.5
        return StrategyEvaluation(self.name, matched, score, satisfied, failed, {"bottoming_score": score}, "存在低位企稳特征" if matched else "低位企稳条件不足")
