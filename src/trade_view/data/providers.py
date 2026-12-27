from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Optional
import os
import pandas as pd

from .storage import standardize_daily_bar
from trade_view.common.symbols import normalize_ts_code, normalize_symbol, to_baostock_code


_SYMBOL_CANDIDATES = [
    "symbol",
    "code",
    "ts_code",
    "代码",
    "A股代码",
    "证券代码",
    "股票代码",
]

_NAME_CANDIDATES = [
    "name",
    "名称",
    "A股简称",
    "证券简称",
    "股票简称",
    "简称",
]


def _clean_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(col).strip() for col in df.columns]
    return df


def _pick_existing_column(df: pd.DataFrame, candidates: list[str]) -> Optional[str]:
    for col in candidates:
        if col in df.columns:
            return col
    return None


def _normalize_stock_list(df: pd.DataFrame, provider_name: str) -> pd.DataFrame:
    if df is None:
        raise ValueError(f"{provider_name} returned None for stock list")
    if not isinstance(df, pd.DataFrame):
        raise TypeError(f"{provider_name} returned unsupported stock list type: {type(df)!r}")

    df = _clean_columns(df)
    if df.empty and len(df.columns) == 0:
        raise ValueError(
            f"{provider_name} returned an empty stock list with no columns. "
            "Please verify the provider token/network status, or switch provider."
        )

    symbol_col = _pick_existing_column(df, _SYMBOL_CANDIDATES)
    name_col = _pick_existing_column(df, _NAME_CANDIDATES)

    if symbol_col is None and "ts_code" in df.columns:
        symbol_col = "ts_code"
    if symbol_col is None:
        raise ValueError(
            f"{provider_name} stock list does not contain a recognizable symbol column. "
            f"Available columns: {list(df.columns)}"
        )

    if name_col is None:
        name_col = symbol_col

    result = df[[symbol_col, name_col]].copy()
    result.columns = ["symbol", "name"]
    result = result.dropna(subset=["symbol"])
    result["symbol"] = result["symbol"].map(lambda v: normalize_symbol(str(v).strip()))
    result["name"] = result["name"].astype(str).str.strip()
    result = result.dropna(subset=["symbol"])
    result = result[result["symbol"] != ""]
    result["name"] = result["name"].replace({"": pd.NA}).fillna(result["symbol"])
    return result.drop_duplicates("symbol").reset_index(drop=True)


def _to_ts_code(symbol: str) -> str:
    return normalize_ts_code(symbol)


class DataProvider(ABC):
    name: str

    @abstractmethod
    def get_stock_list(self) -> pd.DataFrame:
        raise NotImplementedError

    @abstractmethod
    def fetch_daily(self, symbol: str, name: str, start_date: str, end_date: str) -> pd.DataFrame:
        raise NotImplementedError


class AkshareProvider(DataProvider):
    name = "akshare"

    def __init__(self) -> None:
        import akshare as ak
        self.ak = ak

    def get_stock_list(self) -> pd.DataFrame:
        stock_df = self.ak.stock_info_a_code_name()
        return _normalize_stock_list(stock_df, provider_name=self.name)

    def fetch_daily(self, symbol: str, name: str, start_date: str, end_date: str) -> pd.DataFrame:
        df = self.ak.stock_zh_a_hist(symbol=normalize_symbol(symbol), period="daily", start_date=start_date, end_date=end_date, adjust="qfq")
        return standardize_daily_bar(df, symbol=symbol, name=name, source=self.name, adjustment="qfq", volume_multiplier=100.0, volume_unit="shares", amount_unit="CNY")


class TushareProvider(DataProvider):
    name = "tushare"

    def __init__(self, token: Optional[str] = None) -> None:
        import tushare as ts
        token = token or os.environ.get("TUSHARE_TOKEN")
        if not token:
            raise ValueError("Tushare token is required. Set TUSHARE_TOKEN or pass --token.")
        self.pro = ts.pro_api(token)

    def get_stock_list(self) -> pd.DataFrame:
        df = self.pro.stock_basic(exchange="", list_status="L", fields="ts_code,symbol,name")
        if isinstance(df, pd.DataFrame) and len(df) >= 6000:
            raise ValueError("stock_basic reached the documented row limit; use the partitioned collection API")
        return _normalize_stock_list(df, provider_name=self.name)

    def fetch_daily(self, symbol: str, name: str, start_date: str, end_date: str) -> pd.DataFrame:
        ts_code = _to_ts_code(symbol)
        df = self.pro.daily(ts_code=ts_code, start_date=start_date, end_date=end_date, fields="ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount")
        if len(df) >= 6000:
            raise ValueError("daily reached the documented row limit; use the partitioned collection API")
        if not df.empty and "vol" in df.columns:
            df = df.rename(columns={"vol": "volume"})
        return standardize_daily_bar(df, symbol=symbol, name=name, source=self.name, adjustment="unadjusted", volume_multiplier=100.0, amount_multiplier=1000.0, volume_unit="shares", amount_unit="CNY")


class BaostockProvider(DataProvider):
    name = "baostock"

    def __init__(self) -> None:
        import baostock as bs
        self.bs = bs
        lg = self.bs.login()
        if lg.error_code != "0":
            raise ConnectionError(f"baostock login failed: {lg.error_msg}")

    def get_stock_list(self) -> pd.DataFrame:
        rs = self.bs.query_all_stock(day=datetime.now().strftime("%Y-%m-%d"))
        records = []
        while rs.error_code == "0" and rs.next():
            row = rs.get_row_data()
            code = row[0]
            if code.startswith(("sh.", "sz.", "bj.")):
                name = row[1] if len(row) > 1 else code.split(".", 1)[1]
                records.append({"symbol": code.split(".", 1)[1], "name": name})
        return _normalize_stock_list(pd.DataFrame(records), provider_name=self.name)

    def fetch_daily(self, symbol: str, name: str, start_date: str, end_date: str) -> pd.DataFrame:
        bs_code = to_baostock_code(symbol)
        start_fmt = pd.to_datetime(start_date).strftime("%Y-%m-%d")
        end_fmt = pd.to_datetime(end_date).strftime("%Y-%m-%d")
        rs = self.bs.query_history_k_data_plus(bs_code, "date,open,high,low,close,preclose,volume,amount,pctChg", start_date=start_fmt, end_date=end_fmt, frequency="d", adjustflag="2")
        records = []
        while rs.error_code == "0" and rs.next():
            records.append(rs.get_row_data())
        df = pd.DataFrame(records, columns=["trade_date", "open", "high", "low", "close", "pre_close", "volume", "amount", "pct_chg"])
        return standardize_daily_bar(df, symbol=symbol, name=name, source=self.name, adjustment="qfq", volume_unit="shares", amount_unit="CNY")


def build_provider(name: str, token: Optional[str] = None) -> DataProvider:
    lower = name.lower()
    if lower == "akshare":
        return AkshareProvider()
    if lower == "tushare":
        return TushareProvider(token=token)
    if lower == "baostock":
        return BaostockProvider()
    raise ValueError(f"Unsupported provider: {name}")
