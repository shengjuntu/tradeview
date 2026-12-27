"""Registered overseas daily observations with an explicit, local refresh path."""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from math import isfinite
from pathlib import Path
import os
import sqlite3
from threading import Lock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd

SCHEMA_VERSION = 1
MAX_WINDOW_DAYS = 366
_REFRESH_LOCK = Lock()
_NUMBER_COLUMNS = {
    "open": "Open", "high": "High", "low": "Low", "close": "Close",
    "adjusted_close": "Adj Close", "volume": "Volume",
}


@dataclass(frozen=True)
class OverseasSeries:
    series_id: str
    label: str
    ticker: str
    kind: str
    timezone: str
    calendar_id: str
    close_timing: str
    currency: str | None
    value_unit: str
    change_unit: str
    adjustment: str
    calendar_basis: str = "exchange_schedule"
    quote_type: str | None = None
    roll_policy: str | None = None
    volume_unit: str | None = None
    provider: str = "yfinance"
    frequency: str = "1d"


_REGISTRY = {
    item.series_id: item for item in (
        OverseasSeries("SPY", "标普 500 ETF", "SPY", "etf", "America/New_York", "NYSE",
                       "exchange_close", "USD", "USD/share", "percent", "yahoo_close_and_adjusted_close",
                       volume_unit="shares"),
        OverseasSeries("XLE", "美国能源板块 ETF", "XLE", "etf", "America/New_York", "NYSE",
                       "exchange_close", "USD", "USD/share", "percent", "yahoo_close_and_adjusted_close",
                       volume_unit="shares"),
        OverseasSeries("VIX", "Cboe 波动率指数", "^VIX", "index", "America/Chicago", "CBOE_Index_Options",
                       "index_dissemination_close", None, "index_points", "points", "provider_quote"),
        OverseasSeries("WTI", "WTI 近月滚动报价", "CL=F", "futures_quote", "America/New_York", "CMEGlobex_Energy",
                       "provider_cutoff_unverified", "USD", "USD/barrel", "percent", "provider_quote",
                       quote_type="near_month_rolling", roll_policy="unknown", volume_unit="contracts"),
        OverseasSeries("US10Y", "美国 10 年期国债收益率", "^TNX", "yield", "America/Chicago", "SIFMA_US",
                       "provider_cutoff_unverified", None, "percent", "bps", "provider_quote",
                       calendar_basis="underlying_market_reference"),
    )
}


def get_series(series_id: str) -> OverseasSeries:
    """Only registered identifiers can resolve to an upstream symbol."""
    return _REGISTRY[series_id.strip().upper()]


def list_series() -> list[dict]:
    return [asdict(item) for item in _REGISTRY.values()]


def collection_enabled() -> bool:
    return os.environ.get("TRADE_VIEW_YFINANCE_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def validate_window(start: date, end: date) -> None:
    if end < start or (end - start).days >= MAX_WINDOW_DAYS:
        raise ValueError("日期范围须按起止顺序，含首尾最多 366 天。")


@lru_cache(maxsize=len(_REGISTRY))
def _calendar(calendar_id: str):
    import pandas_market_calendars

    return pandas_market_calendars.get_calendar(calendar_id)


def series_sessions(series_id: str, start: date, end: date) -> dict[date, datetime | None] | None:
    """Map session dates to UTC cutoff, where the daily close's cutoff is known."""
    spec = get_series(series_id)
    if end < start:
        return {}
    try:
        schedule = _calendar(spec.calendar_id).schedule(start_date=start.isoformat(), end_date=end.isoformat())
    except (ImportError, KeyError, ValueError, OverflowError):
        return None
    if spec.close_timing == "provider_cutoff_unverified":
        return {day.date(): None for day in schedule.index}
    return {
        day.date(): close.to_pydatetime().astimezone(timezone.utc)
        for day, close in schedule["market_close"].items()
    }


class ProviderUnavailable(RuntimeError):
    """The optional provider is unavailable in this deployment."""


class ProviderQueryError(RuntimeError):
    """The upstream response couldn't be read safely."""


class RefreshBusy(RuntimeError):
    """A refresh is already collecting observations."""


class YFinanceDailyProvider:
    def history(self, spec: OverseasSeries, start: date, end: date) -> pd.DataFrame:
        try:
            import yfinance
        except ImportError as exc:
            raise ProviderUnavailable("请安装 Trade View 的 overseas 可选依赖。") from exc
        try:
            return yfinance.Ticker(spec.ticker).history(
                start=start.isoformat(),
                end=(end + timedelta(days=1)).isoformat(),
                interval="1d",
                prepost=False,
                auto_adjust=False,
                actions=False,
                repair=False,
                timeout=10,
                raise_errors=True,
            )
        except Exception as exc:
            raise ProviderQueryError("Yahoo Finance 读取失败，本地已有日线可继续查询。") from exc


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if isfinite(number) else None


def _normalize_bars(frame: pd.DataFrame, start: date, end: date) -> list[dict]:
    if not isinstance(frame, pd.DataFrame):
        raise ProviderQueryError("Yahoo Finance 日线格式异常。")
    if len(frame.index) == 0:
        return []
    if "Close" not in frame or not isinstance(frame.index, pd.DatetimeIndex):
        raise ProviderQueryError("Yahoo Finance 日线格式异常。")
    bars = {}
    for label, row in frame.iterrows():
        if pd.isna(label):
            continue
        # The provider's daily label is already a session date. Converting
        # a midnight timestamp to UTC or another exchange can change its day.
        day = label.date()
        if not start <= day <= end:
            continue
        values = {key: _finite(row.get(source)) for key, source in _NUMBER_COLUMNS.items()}
        if values["close"] is not None:
            if day in bars:
                raise ProviderQueryError("Yahoo Finance 返回了重复的交易日。")
            bars[day] = {"date": day.isoformat(), **values}
    if not bars and len(frame):
        raise ProviderQueryError("Yahoo Finance 响应中缺少有效的日线收盘值。")
    return list(bars.values())


_CREATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS overseas_bar (
    series_id TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL, low REAL,
    close REAL NOT NULL, adjusted_close REAL, volume REAL, retrieved_at TEXT NOT NULL, data_version TEXT NOT NULL,
    PRIMARY KEY (series_id, date)
);
CREATE TABLE IF NOT EXISTS overseas_refresh (
    attempt_id TEXT PRIMARY KEY, series_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    status TEXT NOT NULL, rows_received INTEGER NOT NULL, attempted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS overseas_refresh_series ON overseas_refresh(series_id, attempted_at DESC);
"""


class OverseasSeriesStore:
    """Owns downloaded daily rows and date-scoped attempt evidence."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "overseas" / "daily.sqlite"

    def _snapshot(self, series_id: str, start: str, end: str) -> tuple[list[dict], dict, str | None]:
        if not self.path.exists():
            return [], {}, None
        with closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='overseas_refresh'").fetchone():
                return [], {}, None
            params = (series_id, start, end)
            rows = db.execute(
                "SELECT date, open, high, low, close, adjusted_close, volume, retrieved_at, data_version "
                "FROM overseas_bar WHERE series_id=? AND date BETWEEN ? AND ? ORDER BY date", params,
            ).fetchall()
            attempt = db.execute(
                "SELECT attempted_at, status FROM overseas_refresh WHERE series_id=? AND end>=? AND start<=? "
                "ORDER BY attempted_at DESC LIMIT 1", params,
            ).fetchone()
            success = db.execute(
                "SELECT max(retrieved_at) FROM overseas_bar WHERE series_id=? AND date BETWEEN ? AND ?", params,
            ).fetchone()[0]
        return [dict(row) for row in rows], dict(attempt) if attempt else {}, success

    def read(self, series_id: str, start: date, end: date, *, now: datetime | None = None) -> dict:
        validate_window(start, end)
        spec = get_series(series_id)
        items, attempt, last_success = self._snapshot(spec.series_id, start.isoformat(), end.isoformat())
        sessions = series_sessions(spec.series_id, start, end)
        observed = [item["date"] for item in items]
        now = now or datetime.now(timezone.utc)
        market_today = now.astimezone(ZoneInfo(spec.timezone)).date()
        if sessions is None:
            status = "unknown"
            expected = missing = pending = None
        else:
            expected = sorted(day.isoformat() for day in sessions)
            # Allow some publication delay after known closes; for provider
            # cutoffs without a verified time, defer the current market date.
            pending = sorted(day.isoformat() for day, close in sessions.items()
                             if day > market_today or (day == market_today and
                                (close is None or now < close + timedelta(minutes=30))))
            missing = sorted(set(expected) - set(pending) - set(observed))
            if not missing:
                status = "pending" if pending and len(pending) == len(expected) else "complete"
            else:
                status = "partial" if items else "empty"
        return {
            "schema_version": SCHEMA_VERSION,
            "series_id": spec.series_id,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "availability": "available" if items else "no_data",
            "metadata": asdict(spec),
            "items": items,
            "coverage": {
                "status": status,
                "calendar_status": "available" if sessions is not None else "unknown",
                "calendar_source": "pandas_market_calendars" if sessions is not None else None,
                "expected_sessions": expected,
                "observed_dates": observed,
                "missing_dates": missing,
                "pending_dates": pending,
                "last_attempt_at": attempt.get("attempted_at"),
                "last_attempt_status": attempt.get("status"),
                "last_success_at": last_success,
            },
        }

    def _save(self, spec: OverseasSeries, start: date, end: date, status: str, rows: list[dict]) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        attempted = datetime.now(timezone.utc).isoformat()
        version = uuid4().hex
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(_CREATE_SCHEMA)
            with db:
                db.execute("INSERT INTO overseas_refresh VALUES (?, ?, ?, ?, ?, ?, ?)", (
                    version, spec.series_id, start.isoformat(), end.isoformat(), status, len(rows), attempted,
                ))
                db.executemany(
                    "INSERT INTO overseas_bar VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(series_id, date) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low, "
                    "close=excluded.close, adjusted_close=excluded.adjusted_close, volume=excluded.volume, "
                    "retrieved_at=excluded.retrieved_at, data_version=excluded.data_version",
                    [(spec.series_id, row["date"], *(row[field] for field in _NUMBER_COLUMNS), attempted, version)
                     for row in rows],
                )
        return {"status": status, "requested_windows": [{"start": start.isoformat(), "end": end.isoformat()}],
                "rows_received": len(rows), "last_attempt_at": attempted}

    def refresh(self, series_id: str, start: date, end: date, *, force: bool = False, provider=None) -> dict:
        spec = get_series(series_id)
        if not _REFRESH_LOCK.acquire(blocking=False):
            raise RefreshBusy("已有一个境外行情采集正在执行。")
        try:
            current = self.read(spec.series_id, start, end)
            coverage = current["coverage"]
            if coverage["expected_sessions"] is None:
                market_yesterday = datetime.now(ZoneInfo(spec.timezone)).date() - timedelta(days=1)
                first, last = start, min(end, market_yesterday)
                targets = [first.isoformat(), last.isoformat()] if first <= last else []
            elif force:
                targets = sorted(set(coverage["expected_sessions"]) - set(coverage["pending_dates"]))
            else:
                targets = coverage["missing_dates"]
            if not targets:
                return {**current, "refresh": {
                    "status": "already_cached" if current["items"] else "no_due_sessions",
                    "requested_windows": [], "rows_received": 0, "last_attempt_at": coverage["last_attempt_at"],
                }}
            first, last = date.fromisoformat(targets[0]), date.fromisoformat(targets[-1])
            try:
                frame = (provider or YFinanceDailyProvider()).history(spec, first, last)
                rows = _normalize_bars(frame, first, last)
            except ProviderQueryError:
                self._save(spec, first, last, "failed", [])
                raise
            if not force and coverage["expected_sessions"] is not None:
                # A single upstream interval can span sessions already cached
                # between gaps. Keep their existing data and adjustment vintage.
                missing = set(targets)
                rows = [row for row in rows if row["date"] in missing]
            attempt = self._save(spec, first, last, "success" if rows else "empty_response", rows)
            return {**self.read(spec.series_id, start, end), "refresh": attempt}
        finally:
            _REFRESH_LOCK.release()
