"""Canonical equity identifiers shared by provider adapters.

Explicit exchange-qualified identifiers are preserved (including exchange index
codes). Bare identifiers must be six digits and use the A-share prefix rules.
"""
from __future__ import annotations

import re

_QUALIFIED = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$")
_BARE = re.compile(r"^\d{6}$")


def normalize_ts_code(value: str) -> str:
    text = str(value).strip().upper()
    match = _QUALIFIED.fullmatch(text)
    if match:
        return text
    if not _BARE.fullmatch(text):
        raise ValueError("stock code must be six digits or six digits followed by .SH, .SZ or .BJ")
    if text.startswith(("4", "8", "92")):
        return f"{text}.BJ"
    if text.startswith("6"):
        return f"{text}.SH"
    if text.startswith(("0", "3")):
        return f"{text}.SZ"
    raise ValueError("cannot infer exchange from stock code; provide an explicit .SH, .SZ or .BJ suffix")


def normalize_symbol(value: str) -> str:
    return normalize_ts_code(value).split(".", 1)[0]


def to_baostock_code(value: str) -> str:
    symbol, exchange = normalize_ts_code(value).split(".", 1)
    return f"{exchange.lower()}.{symbol}"
