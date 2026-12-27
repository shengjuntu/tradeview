from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from threading import Lock
from typing import Dict, List, Optional
import logging
import time
import os

import pandas as pd

from .providers import build_provider
from .storage import DAILY_BAR_COLUMNS, BAR_METADATA_COLUMNS, atomic_write_parquet, ensure_compatible_daily_frames, parquet_path_lock
from trade_view.common.symbols import normalize_symbol

LOGGER = logging.getLogger(__name__)

# 常见数值列。只对存在的列做 to_numeric，不强依赖固定 schema。
_NUMERIC_CANDIDATE_COLUMNS = {
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change",
    "pct_chg",
    "volume",
    "amount",
    "turnover_rate",
}


class RateLimiter:
    def __init__(self, min_interval: float = 0.5) -> None:
        self.min_interval = float(min_interval)
        self.last_req = 0.0
        self.lock = Lock()

    def acquire(self) -> None:
        with self.lock:
            now = time.monotonic()
            elapsed = now - self.last_req
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            self.last_req = time.monotonic()


@dataclass
class SyncResult:
    symbol: str
    success: bool
    rows: int
    message: str


class DailySyncService:
    def __init__(self, data_dir: Path, provider_name: str, token: Optional[str] = None, req_interval: float = 0.5, workers: int = 4, overlap_days: int = 5) -> None:
        self.data_dir = Path(data_dir)
        self.daily_dir = self.data_dir / "daily"
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        self.provider_name = provider_name
        self._token = token
        self._provider = None
        self.rate_limiter = RateLimiter(req_interval)
        self.workers = max(1, min(int(workers), 32))
        self.overlap_days = max(1, min(int(overlap_days), 365))
        self._provider_lock = Lock()
        self.stock_list_path = self.data_dir / f"stock_list_{provider_name}.parquet"

    @property
    def provider(self):
        with self._provider_lock:
            if self._provider is None:
                self._provider = build_provider(self.provider_name, token=self._token)
            return self._provider

    def refresh_stock_list(self) -> pd.DataFrame:
        self.rate_limiter.acquire()
        stock_df = self.provider.get_stock_list().dropna(subset=["symbol"]).copy()
        stock_df["symbol"] = stock_df["symbol"].astype(str).str.zfill(6)
        stock_df["name"] = stock_df["name"].fillna(stock_df["symbol"])
        stock_df["updated_at"] = pd.Timestamp.now().tz_localize(None)
        atomic_write_parquet(stock_df, self.stock_list_path)
        LOGGER.info("Saved stock list: %s rows -> %s", len(stock_df), self.stock_list_path)
        return stock_df

    def load_stock_list(self, refresh: bool = False) -> pd.DataFrame:
        if refresh or not self.stock_list_path.exists():
            return self.refresh_stock_list()
        return pd.read_parquet(self.stock_list_path)

    def _normalize_daily_df(self, df: pd.DataFrame) -> pd.DataFrame:
        """最小规范化：统一列名、trade_date 类型、常见数值列类型，并补齐缺列。"""
        out = df.copy()

        if "trade_date" not in out.columns and "date" in out.columns:
            out = out.rename(columns={"date": "trade_date"})

        for col in DAILY_BAR_COLUMNS:
            if col not in out.columns:
                out[col] = pd.NA

        if "trade_date" in out.columns:
            out["trade_date"] = pd.to_datetime(out["trade_date"].astype(str), errors="coerce").dt.tz_localize(None)

        for col in _NUMERIC_CANDIDATE_COLUMNS:
            if col in out.columns:
                out[col] = pd.to_numeric(out[col], errors="coerce")

        return out[DAILY_BAR_COLUMNS]

    def _concat_daily_frames(self, old_df: pd.DataFrame, new_df: pd.DataFrame) -> pd.DataFrame:
        """避免 pandas 对全 NA 列 concat 时的 FutureWarning，并保持最终 schema 稳定。"""
        old_norm = self._normalize_daily_df(old_df)
        new_norm = self._normalize_daily_df(new_df)
        ensure_compatible_daily_frames(old_norm, new_norm)

        # 临时排除全 NA 列，规避 pandas FutureWarning；合并后再恢复标准列顺序。
        frames = [x.loc[:, ~x.isna().all(axis=0)] for x in (old_norm, new_norm)]
        combined = pd.concat(frames, ignore_index=True, sort=False)

        for col in DAILY_BAR_COLUMNS:
            if col not in combined.columns:
                combined[col] = pd.NA

        combined = combined[DAILY_BAR_COLUMNS]
        if "trade_date" in combined.columns:
            combined["trade_date"] = pd.to_datetime(combined["trade_date"], errors="coerce").dt.tz_localize(None)
            combined = combined.dropna(subset=["trade_date"])
            combined = combined.sort_values("trade_date").drop_duplicates(subset=["trade_date"], keep="last")

        return combined

    def _safe_error(self, exc: Exception) -> str:
        message = str(exc)
        for secret in (self._token, os.environ.get("TUSHARE_TOKEN")):
            if secret:
                message = message.replace(secret, "[REDACTED]")
        return message

    def _download_range(self, symbol: str, name: str, start_date: str, end_date: str) -> SyncResult:
        symbol = normalize_symbol(symbol)
        try:
            self.rate_limiter.acquire()
            df = self.provider.fetch_daily(symbol=symbol, name=name, start_date=start_date, end_date=end_date)
            if df.empty:
                return SyncResult(symbol=symbol, success=False, rows=0, message="empty")
            path = self.daily_dir / f"{symbol}.parquet"
            atomic_write_parquet(self._normalize_daily_df(df), path)
            return SyncResult(symbol=symbol, success=True, rows=len(df), message=f"saved -> {path.name}")
        except Exception as exc:
            LOGGER.warning("Failed to download %s: %s", symbol, self._safe_error(exc))
            return SyncResult(symbol=symbol, success=False, rows=0, message=self._safe_error(exc))

    def sync_full(self, start_date: str, end_date: str, limit: Optional[int] = None, refresh_list: bool = False, progress_callback=None) -> pd.DataFrame:
        stocks = self.load_stock_list(refresh=refresh_list)
        if limit:
            stocks = stocks.head(limit)
        results: List[Dict[str, object]] = []
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            futures = {
                ex.submit(self._download_range, row.symbol, row.name, start_date, end_date): row.symbol
                for row in stocks.itertuples(index=False)
            }
            for fut in as_completed(futures):
                res = fut.result()
                results.append(res.__dict__)
                if progress_callback is not None:
                    try:
                        progress_callback(res)
                    except Exception:
                        LOGGER.exception("progress_callback failed for %s", res.symbol)
        return pd.DataFrame(results, columns=["symbol", "success", "rows", "message"]).sort_values(["success", "symbol"], ascending=[False, True])

    def _download_incremental(self, symbol: str, name: str, end_date: str) -> SyncResult:
        symbol = normalize_symbol(symbol)
        path = self.daily_dir / f"{symbol}.parquet"
        # Hold one per-file lock through read, request, merge and replace. The
        # server is the single data owner; this prevents concurrent jobs losing
        # one another's updates while still permitting different symbols.
        with parquet_path_lock(path):
            try:
                end = pd.to_datetime(str(end_date), errors="raise").normalize()
                start_date = "20180101"
                old_df = None
                adjusted = False
                if path.exists():
                    try:
                        old_df = self._normalize_daily_df(pd.read_parquet(path))
                    except Exception as exc:
                        raise ValueError("existing daily file is unreadable; it was preserved. Restore a backup or explicitly refresh this symbol") from exc
                    if not old_df.empty:
                        if old_df["trade_date"].isna().any():
                            raise ValueError("existing daily file has invalid trade dates; it was preserved")
                        last_day = old_df["trade_date"].max()
                        first_day = old_df["trade_date"].min()
                        if end < last_day:
                            raise ValueError("incremental end_date is earlier than existing history; use a scoped history repair")
                        # Fail before making a remote request if legacy units or
                        # adjustment are unverified. Never infer from source.
                        ensure_compatible_daily_frames(old_df, old_df)
                        adjusted = str(old_df["adjustment"].iloc[0]).lower() in {"qfq", "hfq"}
                        # Adjusted history can change before the recent overlap
                        # after a corporate action, so refresh its entire span.
                        start_date = (first_day if adjusted else max(first_day, last_day - timedelta(days=self.overlap_days))).strftime("%Y%m%d")
                self.rate_limiter.acquire()
                new_df = self.provider.fetch_daily(symbol=symbol, name=name, start_date=start_date, end_date=end.strftime("%Y%m%d"))
                if new_df is None or new_df.empty:
                    return SyncResult(symbol=symbol, success=False, rows=0, message="empty upstream response; existing file preserved")
                new_df = self._normalize_daily_df(new_df)
                if new_df["trade_date"].isna().any() or (new_df["trade_date"] > end).any():
                    raise ValueError("upstream daily dates are invalid or outside request scope")
                if old_df is not None and not old_df.empty:
                    if adjusted:
                        required_dates = set(old_df["trade_date"])
                        if not required_dates.issubset(set(new_df["trade_date"])):
                            raise ValueError("adjusted refresh did not cover existing history; existing file preserved")
                    combined = self._concat_daily_frames(old_df, new_df)
                else:
                    combined = new_df
                atomic_write_parquet(combined[DAILY_BAR_COLUMNS], path)
                return SyncResult(symbol=symbol, success=True, rows=len(new_df), message=f"updated -> {path.name}")
            except Exception as exc:
                message = self._safe_error(exc)
                LOGGER.warning("Failed incremental update for %s: %s", symbol, message)
                return SyncResult(symbol=symbol, success=False, rows=0, message=message)

    def sync_incremental(self, end_date: str, limit: Optional[int] = None, refresh_list: bool = False, progress_callback=None) -> pd.DataFrame:
        stocks = self.load_stock_list(refresh=refresh_list)
        if limit:
            stocks = stocks.head(limit)
        results: List[Dict[str, object]] = []
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            futures = {
                ex.submit(self._download_incremental, row.symbol, row.name, end_date): row.symbol
                for row in stocks.itertuples(index=False)
            }
            for fut in as_completed(futures):
                res = fut.result()
                results.append(res.__dict__)
                if progress_callback is not None:
                    try:
                        progress_callback(res)
                    except Exception:
                        LOGGER.exception("progress_callback failed for %s", res.symbol)
        return pd.DataFrame(results, columns=["symbol", "success", "rows", "message"]).sort_values(["success", "symbol"], ascending=[False, True])

    def validate_local_daily(self) -> pd.DataFrame:
        rows = []
        for file_path in sorted(self.daily_dir.glob("*.parquet")):
            try:
                df = pd.read_parquet(file_path)
                if df.empty:
                    rows.append({"symbol": file_path.stem, "status": "empty", "rows": 0})
                    continue
                if "trade_date" not in df.columns and "date" in df.columns:
                    df = df.rename(columns={"date": "trade_date"})
                trade_dates = pd.to_datetime(df["trade_date"], errors="coerce").sort_values()
                trade_dates = trade_dates.dropna()
                if trade_dates.empty:
                    rows.append({"symbol": file_path.stem, "status": "error: missing trade_date", "rows": 0})
                    continue
                rows.append({
                    "symbol": file_path.stem,
                    "status": "ok",
                    "rows": len(df),
                    "start_date": trade_dates.iloc[0],
                    "end_date": trade_dates.iloc[-1],
                })
            except Exception as exc:
                rows.append({"symbol": file_path.stem, "status": f"error: {exc}", "rows": 0})
        return pd.DataFrame(rows)
