from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import pandas as pd


CHI_NEXT_REFORM_DATE = date(2020, 8, 24)
SSE_STAR_START_DATE = date(2019, 7, 22)


@dataclass(frozen=True)
class LimitRule:
    limit_pct: float
    board_name: str


def _to_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if pd.isna(value):
        return date.today()
    return pd.to_datetime(value).date()


def infer_exchange(symbol: str) -> str:
    symbol = str(symbol)
    if symbol.startswith(("600", "601", "603", "605", "688", "689")):
        return "SH"
    if symbol.startswith(("000", "001", "002", "003", "300", "301")):
        return "SZ"
    if symbol.startswith(("4", "8", "92")):
        return "BJ"
    return "UNKNOWN"


def infer_board(symbol: str, trade_date: Any) -> str:
    symbol = str(symbol)
    d = _to_date(trade_date)
    if symbol.startswith(("688", "689")) and d >= SSE_STAR_START_DATE:
        return "STAR"
    if symbol.startswith(("300", "301")) and d >= CHI_NEXT_REFORM_DATE:
        return "CHINEXT"
    if symbol.startswith(("4", "8", "92")):
        return "BSE"
    return "MAIN"


def is_st_name(name: str | None) -> bool:
    if not name:
        return False
    n = str(name).upper().replace(" ", "")
    return "ST" in n or "*ST" in n


def get_limit_rule(symbol: str, trade_date: Any, name: str | None = None, is_st: bool | None = None) -> LimitRule:
    if bool(is_st) or is_st_name(name):
        return LimitRule(limit_pct=5.0, board_name="ST")
    board = infer_board(symbol, trade_date)
    if board in {"STAR", "CHINEXT"}:
        return LimitRule(limit_pct=20.0, board_name=board)
    if board == "BSE":
        return LimitRule(limit_pct=30.0, board_name=board)
    return LimitRule(limit_pct=10.0, board_name=board)


def calc_limit_up_price(pre_close: float | None, limit_pct: float) -> float | None:
    if pre_close is None or pd.isna(pre_close) or float(pre_close) <= 0:
        return None
    return round(float(pre_close) * (1.0 + limit_pct / 100.0), 2)


def is_limit_up_close(close: float | None, limit_up_price: float | None, tick: float = 0.01) -> bool:
    if close is None or limit_up_price is None or pd.isna(close):
        return False
    return float(close) >= float(limit_up_price) - tick


def touched_limit_up(high: float | None, limit_up_price: float | None, tick: float = 0.01) -> bool:
    if high is None or limit_up_price is None or pd.isna(high):
        return False
    return float(high) >= float(limit_up_price) - tick


def classify_status_tag(open_p: float | None, high: float | None, low: float | None, close: float | None, limit_up_price: float | None, is_limit_close: bool, touched: bool, tick: float = 0.01) -> str:
    if limit_up_price is None:
        return "unknown"
    values = [open_p, high, low, close]
    if all(v is not None and not pd.isna(v) and abs(float(v) - float(limit_up_price)) <= tick for v in values):
        return "one_word_board"
    if is_limit_close and touched:
        return "sealed_board"
    if touched and not is_limit_close:
        return "broken_board"
    return "normal"


def compute_auto_score(board_count: int | None, turnover_rate: float | None, amount: float | None, market_bias: str | None = None) -> float:
    score = 50.0
    if board_count:
        score += min(float(board_count) * 8.0, 24.0)
    if turnover_rate is not None and not pd.isna(turnover_rate):
        tr = float(turnover_rate)
        if 5 <= tr <= 25:
            score += 10.0
        elif tr > 35:
            score -= 5.0
    if amount is not None and not pd.isna(amount):
        amt = float(amount)
        if 3e8 <= amt <= 5e9:
            score += 8.0
        elif amt < 1e8:
            score -= 6.0
    if market_bias == "risk_on":
        score += 5.0
    elif market_bias == "risk_off":
        score -= 5.0
    return round(max(0.0, min(100.0, score)), 2)
