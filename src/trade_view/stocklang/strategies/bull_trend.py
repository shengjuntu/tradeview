from __future__ import annotations

import pandas as pd
from trade_view.stocklang.domain import StrategyEvaluation


class BullTrendStrategy:
    name = "bull_trend"
    description = "稳步上升的多头趋势股"

    def evaluate(self, bars: pd.DataFrame, snapshot: dict, segments: list[dict], context: dict | None = None) -> StrategyEvaluation:
        satisfied, failed = [], []
        if snapshot.get("trend_state_short") == "UP_STEADY":
            satisfied.append("短期趋势为 UP_STEADY")
        else:
            failed.append("短期趋势不是 UP_STEADY")
        if snapshot.get("ma_stack_score", 0) >= 3:
            satisfied.append("均线呈多头排列")
        else:
            failed.append("均线多头排列不完整")
        if float(snapshot.get("max_drawdown_20", 0) or 0) > -0.08:
            satisfied.append("近期回撤受控")
        else:
            failed.append("近期回撤偏大")
        score = float(snapshot.get("steady_up_score", 0) or 0)
        matched = len(failed) <= 1 and score > 0.5
        return StrategyEvaluation(
            strategy_name=self.name,
            matched=matched,
            score=score,
            satisfied=satisfied,
            failed=failed,
            key_values={"steady_up_score": score, "ma_stack_score": snapshot.get("ma_stack_score")},
            explanation="符合多头趋势" if matched else "多头趋势不够扎实",
        )
