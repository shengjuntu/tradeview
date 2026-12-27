from __future__ import annotations

from dataclasses import asdict
from typing import Protocol
import pandas as pd

from trade_view.stocklang.domain import StrategyEvaluation


class Strategy(Protocol):
    name: str
    description: str

    def evaluate(self, bars: pd.DataFrame, snapshot: dict, segments: list[dict], context: dict | None = None) -> StrategyEvaluation:
        ...


class StrategyRegistry:
    def __init__(self) -> None:
        self._items: dict[str, Strategy] = {}

    def register(self, strategy: Strategy) -> None:
        self._items[strategy.name] = strategy

    def get(self, name: str) -> Strategy:
        return self._items[name]

    def names(self) -> list[str]:
        return sorted(self._items)

    def items(self):
        return self._items.items()
