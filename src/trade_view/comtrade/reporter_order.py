"""Reproducible Comtrade collection order from a packaged GDP snapshot."""

import json
from importlib.resources import files

from sqlalchemy import case


_snapshot = json.loads(files("trade_view.comtrade").joinpath("reporter_gdp.json").read_text(encoding="utf-8"))
GDP_YEAR = _snapshot["year"]
FALLBACK_RANK = 10000
REPORTER_RANKS = {
    code: rank
    for rank, (_, _, codes) in enumerate(_snapshot["reporters"], start=1)
    for code in codes
}


def rank_for_insert(context):
    return REPORTER_RANKS.get(context.get_current_parameters()["reporter_code"], FALLBACK_RANK)


def rank_expression(reporter_code):
    return case(REPORTER_RANKS, value=reporter_code, else_=FALLBACK_RANK)
