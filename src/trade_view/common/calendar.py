from __future__ import annotations

from datetime import datetime
from typing import Optional
import pandas as pd


def parse_date(value: Optional[str]) -> pd.Timestamp:
    if value is None:
        return pd.Timestamp(datetime.now().date())
    return pd.to_datetime(value)


def format_yyyymmdd(value: pd.Timestamp) -> str:
    return pd.Timestamp(value).strftime("%Y%m%d")
