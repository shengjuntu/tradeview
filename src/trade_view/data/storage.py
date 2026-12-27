from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, RLock

import pandas as pd

from trade_view.common.symbols import normalize_symbol, normalize_ts_code

DAILY_VOLUME_UNIT = "shares"
DAILY_AMOUNT_UNIT = "CNY"
DAILY_PRICE_UNIT = "CNY"
UNADJUSTED = "unadjusted"
BAR_SCHEMA_VERSION = "2"

# Legacy consumers retain their column names. Since schema 2, volume is shares
# and amount is CNY; provider native units remain in the collection raw layer.
DAILY_BAR_COLUMNS = [
    "trade_date", "symbol", "name", "open", "high", "low", "close",
    "pre_close", "change", "pct_chg", "volume", "amount", "turnover_rate",
    "source", "updated_at", "ts_code", "provider", "adjustment",
    "volume_unit", "amount_unit", "price_unit", "bar_schema_version",
]
BAR_METADATA_COLUMNS = ["provider", "adjustment", "volume_unit", "amount_unit", "price_unit", "bar_schema_version"]
_PATH_LOCKS: dict[str, RLock] = {}
_PATH_LOCKS_GUARD = Lock()


@contextmanager
def parquet_path_lock(path: Path):
    """Serialize whole read-modify-write operations inside the server process."""
    key = str(Path(path).resolve())
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.setdefault(key, RLock())
    with lock:
        yield


def atomic_write_parquet(df: pd.DataFrame, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with parquet_path_lock(path):
        with NamedTemporaryFile(prefix=path.name + ".", suffix=".tmp", dir=path.parent, delete=False) as handle:
            tmp = Path(handle.name)
        try:
            df.to_parquet(tmp, index=False)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def ensure_compatible_daily_frames(old_df: pd.DataFrame, new_df: pd.DataFrame) -> None:
    """Refuse to splice unverified legacy units or unlike price series."""
    if old_df.empty or new_df.empty:
        return
    for col in BAR_METADATA_COLUMNS:
        def values(frame):
            if col not in frame:
                return {"unknown"}
            return set(frame[col].fillna("unknown").astype(str).str.lower().replace("", "unknown"))
        old_values, new_values = values(old_df), values(new_df)
        if old_values != new_values or "unknown" in old_values or len(old_values) != 1:
            raise ValueError(
                f"daily history metadata mismatch ({col}); existing file was preserved. "
                "Run an explicit full refresh into a backed-up dataset before changing provider, units or adjustment."
            )


def standardize_daily_bar(
    df: pd.DataFrame, symbol: str, name: str, source: str, *,
    adjustment: str = "unknown", volume_multiplier: float = 1.0,
    amount_multiplier: float = 1.0, volume_unit: str = "unknown", amount_unit: str = "unknown",
) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=DAILY_BAR_COLUMNS)
    df = df.copy().rename(columns={
        "date": "trade_date", "日期": "trade_date", "开盘": "open", "最高": "high",
        "最低": "low", "收盘": "close", "成交量": "volume", "vol": "volume",
        "成交额": "amount", "换手率": "turnover_rate", "涨跌额": "change", "涨跌幅": "pct_chg",
    })
    for col in ["open", "high", "low", "close", "volume", "amount", "change", "pct_chg", "turnover_rate", "pre_close"]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "trade_date" not in df:
        raise ValueError("trade_date column missing after normalization")
    # Numeric YYYYMMDD must not be interpreted as nanoseconds since epoch.
    raw_dates = df["trade_date"]
    df["trade_date"] = pd.to_datetime(raw_dates.astype(str), errors="coerce").dt.tz_localize(None)
    if df["trade_date"].isna().any():
        raise ValueError("invalid trade_date in daily history")
    ts_code = normalize_ts_code(symbol)
    if "ts_code" in df and not df["ts_code"].dropna().empty:
        returned_codes = {normalize_ts_code(str(value)) for value in df["ts_code"].dropna()}
        if returned_codes != {ts_code}:
            raise ValueError("upstream response contains a different stock identifier")
    df["symbol"] = normalize_symbol(ts_code)
    df["ts_code"] = ts_code
    df["name"] = name or df["symbol"].iloc[0]
    df["source"] = source
    df["provider"] = source
    df["adjustment"] = adjustment
    df["volume_unit"] = volume_unit
    df["amount_unit"] = amount_unit
    df["price_unit"] = "CNY"
    df["bar_schema_version"] = "2"
    if "volume" in df:
        df["volume"] = df["volume"] * volume_multiplier
    if "amount" in df:
        df["amount"] = df["amount"] * amount_multiplier
    df["updated_at"] = pd.Timestamp.now().tz_localize(None)
    df = df.sort_values("trade_date").drop_duplicates(subset=["trade_date"], keep="last")
    if "pre_close" not in df:
        df["pre_close"] = df["close"].shift(1)
    if "change" not in df:
        df["change"] = df["close"] - df["pre_close"]
    if "pct_chg" not in df:
        df["pct_chg"] = (df["change"] / df["pre_close"]) * 100
    for col in DAILY_BAR_COLUMNS:
        if col not in df:
            df[col] = pd.NA
    return df[DAILY_BAR_COLUMNS]
