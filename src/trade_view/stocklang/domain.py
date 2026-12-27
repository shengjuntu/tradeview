from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class StrategyEvaluation:
    strategy_name: str
    matched: bool
    score: float
    satisfied: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    key_values: dict[str, Any] = field(default_factory=dict)
    explanation: str = ""


@dataclass(slots=True)
class QueryResultItem:
    symbol: str
    name: str
    trade_date: str
    final_score: float
    matched_reasons: list[str]
    summary: str
