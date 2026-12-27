from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd


@dataclass
class PriceStats:
    symbol: str
    base_trade_date: Optional[pd.Timestamp]
    base_price: Optional[float]
    latest_trade_date: Optional[pd.Timestamp]
    latest_price: Optional[float]
    pct_change_since_add: Optional[float]
    max_gain_since_add: Optional[float]
    max_drawdown_since_add: Optional[float]
    days_watched: int


class TradeViewMarketData:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.daily_dir = self.data_dir / "daily"

    def daily_path(self, symbol: str) -> Path:
        return self.daily_dir / f"{str(symbol).zfill(6)}.parquet"

    def read_daily(self, symbol: str) -> pd.DataFrame:
        path = self.daily_path(symbol)
        if not path.exists():
            return pd.DataFrame(columns=["trade_date", "open", "high", "low", "close", "volume"])
        df = pd.read_parquet(path).copy()
        if df.empty:
            return df
        if "trade_date" not in df.columns and "date" in df.columns:
            df = df.rename(columns={"date": "trade_date"})
        df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.tz_localize(None)
        for col in ["open", "high", "low", "close", "volume"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.sort_values("trade_date").drop_duplicates(subset=["trade_date"], keep="last")
        return df

    def get_price_stats_since(self, symbol: str, added_at: pd.Timestamp) -> PriceStats:
        df = self.read_daily(symbol)
        if df.empty:
            return PriceStats(symbol=str(symbol), base_trade_date=None, base_price=None, latest_trade_date=None, latest_price=None,
                              pct_change_since_add=None, max_gain_since_add=None, max_drawdown_since_add=None, days_watched=0)

        added_at = pd.Timestamp(added_at).tz_localize(None) if pd.Timestamp(added_at).tzinfo else pd.Timestamp(added_at)
        future_mask = df["trade_date"] >= added_at.normalize()
        if future_mask.any():
            base_idx = df.index[future_mask][0]
        else:
            base_idx = df.index[-1]
        base_row = df.loc[base_idx]
        window = df.loc[base_idx:].copy()
        if window.empty:
            window = df.tail(1).copy()
        latest_row = window.iloc[-1]
        base_price = float(base_row["close"]) if pd.notna(base_row["close"]) else None
        latest_price = float(latest_row["close"]) if pd.notna(latest_row["close"]) else None
        pct_change = None
        max_gain = None
        max_drawdown = None
        days_watched = max(len(window) - 1, 0)
        if base_price and base_price != 0:
            pct_change = (latest_price / base_price - 1.0) * 100 if latest_price is not None else None
            if "high" in window.columns and window["high"].notna().any():
                max_gain = (float(window["high"].max()) / base_price - 1.0) * 100
            else:
                max_gain = (float(window["close"].max()) / base_price - 1.0) * 100
            close_series = pd.to_numeric(window["close"], errors="coerce").dropna()
            if not close_series.empty:
                rolling_peak = close_series.cummax().replace(0, np.nan)
                drawdown = (close_series / rolling_peak - 1.0) * 100
                max_drawdown = float(drawdown.min())

        return PriceStats(
            symbol=str(symbol),
            base_trade_date=pd.Timestamp(base_row["trade_date"]),
            base_price=base_price,
            latest_trade_date=pd.Timestamp(latest_row["trade_date"]),
            latest_price=latest_price,
            pct_change_since_add=pct_change,
            max_gain_since_add=max_gain,
            max_drawdown_since_add=max_drawdown,
            days_watched=days_watched,
        )
