from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional
import pandas as pd
from trade_view.common.symbols import normalize_ts_code
from trade_view.data.storage import standardize_daily_bar


class MarketDataAdapter(ABC):
    @abstractmethod
    def get_stock_basic(self) -> pd.DataFrame:
        raise NotImplementedError

    @abstractmethod
    def get_daily_bars(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        raise NotImplementedError

    def get_daily_basic(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        return pd.DataFrame()

    def get_trade_calendar(self, start_date: str, end_date: str) -> pd.DataFrame:
        return pd.DataFrame()


class TushareMarketDataAdapter(MarketDataAdapter):
    def __init__(self, token: Optional[str] = None) -> None:
        import os
        import tushare as ts
        token = token or os.environ.get("TUSHARE_TOKEN")
        if not token:
            raise ValueError("TUSHARE_TOKEN is required")
        self.pro = ts.pro_api(token)

    def get_stock_basic(self) -> pd.DataFrame:
        df = self.pro.stock_basic(exchange="", list_status="L", fields="ts_code,symbol,name")
        if "symbol" in df.columns:
            df["symbol"] = df["symbol"].astype(str).str.zfill(6)
        return df

    def get_daily_bars(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        ts_code = normalize_ts_code(symbol)
        df = self.pro.daily(ts_code=ts_code, start_date=start_date, end_date=end_date)
        return standardize_daily_bar(df, symbol=symbol, name=symbol, source="tushare", adjustment="unadjusted", volume_multiplier=100.0, amount_multiplier=1000.0, volume_unit="shares", amount_unit="CNY")



class LocalParquetBarStore:
    def __init__(self, daily_dir: Path) -> None:
        self.daily_dir = Path(daily_dir)

    def list_symbols(self) -> list[str]:
        return sorted(p.stem for p in self.daily_dir.glob("*.parquet"))

    def load_bars(self, symbol: str) -> pd.DataFrame:
        path = self.daily_dir / f"{str(symbol).zfill(6)}.parquet"
        if not path.exists():
            raise FileNotFoundError(path)
        df = pd.read_parquet(path)
        if "trade_date" not in df.columns and "date" in df.columns:
            df = df.rename(columns={"date": "trade_date"})
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce").dt.tz_localize(None)
        for col in ["open", "high", "low", "close", "volume", "amount"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        if "symbol" not in df.columns:
            df["symbol"] = str(symbol).zfill(6)
        if "name" not in df.columns:
            df["name"] = df["symbol"]
        return df.dropna(subset=["trade_date", "close"]).sort_values("trade_date").drop_duplicates("trade_date", keep="last").reset_index(drop=True)
