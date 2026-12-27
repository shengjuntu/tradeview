from __future__ import annotations

import json
import mimetypes
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd

from trade_view.common.config import AppConfig
from .db import ObserveDatabase
from .market import TradeViewMarketData
from .events import EVENT_LABELS, EVENT_RULE_VERSION, STRUCTURE_EVENT_TYPES, latest_structure_snapshot, new_event_id, scan_symbol_events
from .narrative import NARRATIVE_CANDIDATE_LABELS, NARRATIVE_RULE_VERSION, detect_narrative_candidates
from .narrative_llm import NARRATIVE_EVENT_LABELS, analyze_narrative_with_llm, build_narrative_package
from .action_llm import ACTION_LABELS, ACTION_RULE_VERSION, analyze_action_with_llm, build_action_package
from .plans import PLAN_RULE_VERSION, PLAN_TYPE_LABELS, ALERT_TYPE_LABELS, load_plan_yaml, evaluate_plan, _safe_float


def now_ts() -> pd.Timestamp:
    return pd.Timestamp.now().tz_localize(None)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class ObserveService:
    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.db = ObserveDatabase(cfg.observe_db_path)
        self.market = TradeViewMarketData(cfg.data_dir)
        self.attachments_dir = cfg.attachments_dir
        self.observe_settings = cfg.observe_settings()

    def initialize(self) -> None:
        self.cfg.observe_dir.mkdir(parents=True, exist_ok=True)
        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        self.db.initialize()
        self.sync_stock_master_from_local_list()

    def _latest_local_trade_date(self, symbol: str) -> Optional[pd.Timestamp]:
        df = self.market.read_daily(symbol)
        if df.empty:
            return None
        return pd.Timestamp(df.iloc[-1]["trade_date"]).tz_localize(None)

    def _normalize_scan_date(self, value: Optional[str | pd.Timestamp]) -> Optional[pd.Timestamp]:
        if value is None or value == "":
            return None
        ts = pd.Timestamp(value)
        return ts.tz_localize(None) if ts.tzinfo else ts

    def _prepare_event_scan_bars(
        self,
        symbol: str,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> tuple[pd.DataFrame, pd.DataFrame, Optional[pd.Timestamp], Optional[pd.Timestamp], bool]:
        bars_full = self.market.read_daily(symbol)
        if bars_full.empty:
            return bars_full, bars_full, None, None, False
        bars_full = bars_full.sort_values("trade_date").drop_duplicates(subset=["trade_date"], keep="last").reset_index(drop=True)
        latest_trade_date = pd.Timestamp(bars_full.iloc[-1]["trade_date"]).tz_localize(None)
        start_ts = self._normalize_scan_date(start)
        end_ts = self._normalize_scan_date(end) or latest_trade_date
        warmup_days = max(int(warmup_days or 0), 0)
        if recent_days is not None and recent_days <= 0:
            recent_days = None
        partial_mode = False
        if recent_days is not None:
            eligible = bars_full[bars_full["trade_date"] <= end_ts].copy()
            if eligible.empty:
                return pd.DataFrame(columns=bars_full.columns), pd.DataFrame(columns=bars_full.columns), None, None, False
            target_bars = eligible.tail(int(recent_days)).copy().reset_index(drop=True)
            target_start = pd.Timestamp(target_bars.iloc[0]["trade_date"]).tz_localize(None)
            target_end = pd.Timestamp(target_bars.iloc[-1]["trade_date"]).tz_localize(None)
            partial_mode = True
        elif start_ts is not None or (end is not None and end_ts < latest_trade_date):
            target_start = start_ts or pd.Timestamp(bars_full.iloc[0]["trade_date"]).tz_localize(None)
            target_end = end_ts
            target_bars = bars_full[(bars_full["trade_date"] >= target_start) & (bars_full["trade_date"] <= target_end)].copy().reset_index(drop=True)
            partial_mode = True
        else:
            target_start = pd.Timestamp(bars_full.iloc[0]["trade_date"]).tz_localize(None)
            target_end = latest_trade_date if end_ts is None or end_ts > latest_trade_date else end_ts
            target_bars = bars_full[bars_full["trade_date"] <= target_end].copy().reset_index(drop=True)
            partial_mode = target_end < latest_trade_date
        if target_bars.empty:
            return pd.DataFrame(columns=bars_full.columns), pd.DataFrame(columns=bars_full.columns), target_start, target_end, partial_mode
        first_target_date = pd.Timestamp(target_bars.iloc[0]["trade_date"]).tz_localize(None)
        last_target_date = pd.Timestamp(target_bars.iloc[-1]["trade_date"]).tz_localize(None)
        full_start_idx = int(bars_full.index[bars_full["trade_date"] == first_target_date][0])
        full_end_idx = int(bars_full.index[bars_full["trade_date"] == last_target_date][0])
        scan_start_idx = max(0, full_start_idx - warmup_days)
        scan_bars = bars_full.iloc[scan_start_idx: full_end_idx + 1].copy().reset_index(drop=True)
        return scan_bars, target_bars, target_start, target_end, partial_mode


    def _prepare_analysis_window(
        self,
        symbol: str,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> dict:
        scan_bars, target_bars, target_start, target_end, partial_mode = self._prepare_event_scan_bars(
            symbol,
            start=start,
            end=end,
            recent_days=recent_days,
            warmup_days=warmup_days,
        )
        scan_start = None
        if scan_bars is not None and not scan_bars.empty:
            scan_start = pd.Timestamp(scan_bars.iloc[0]["trade_date"]).tz_localize(None)
        return {
            "scan_bars": scan_bars,
            "target_bars": target_bars,
            "target_start": target_start,
            "target_end": target_end,
            "scan_start": scan_start,
            "partial_mode": partial_mode,
            "scan_bars_count": int(len(scan_bars)) if scan_bars is not None else 0,
        }

    def _run_table_covers_window(
        self,
        table_name: str,
        symbol: str,
        target_start: Optional[pd.Timestamp],
        target_end: Optional[pd.Timestamp],
        version_col: str,
        expected_version: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> bool:
        if target_start is None or target_end is None:
            return False
        select_provider = "provider" if table_name == "job_narrative_event_run" else "NULL AS provider"
        sql = f"SELECT start_date, end_date, status, {version_col} AS version, {select_provider} FROM {table_name} WHERE symbol = ? ORDER BY finished_at DESC NULLS LAST, created_at DESC"
        df = self.db.fetch_df(sql, [symbol])
        if df is None or df.empty:
            return False
        for _, row in df.iterrows():
            if str(row.get("status") or "") != "success":
                continue
            version = str(row.get("version") or "")
            if expected_version and version != expected_version:
                continue
            if provider is not None and "provider" in row.index and str(row.get("provider") or "") != str(provider):
                continue
            start_dt = row.get("start_date")
            end_dt = row.get("end_date")
            if pd.isna(start_dt) or pd.isna(end_dt):
                continue
            start_dt = pd.Timestamp(start_dt).tz_localize(None)
            end_dt = pd.Timestamp(end_dt).tz_localize(None)
            if start_dt <= target_start and end_dt >= target_end:
                return True
        return False

    def _require_event_dependency(
        self,
        symbol: str,
        target_start: Optional[pd.Timestamp],
        target_end: Optional[pd.Timestamp],
    ) -> None:
        if target_start is None or target_end is None:
            return
        if self._run_table_covers_window(
            "job_kline_event_run",
            symbol,
            target_start,
            target_end,
            version_col="rule_version",
            expected_version=EVENT_RULE_VERSION,
        ):
            return
        raise RuntimeError(
            f"missing event scan for requested window [{target_start.strftime('%Y-%m-%d')} ~ {target_end.strftime('%Y-%m-%d')}]; run observe-scan-events first"
        )

    def _require_narrative_candidate_dependency(
        self,
        symbol: str,
        target_start: Optional[pd.Timestamp],
        target_end: Optional[pd.Timestamp],
    ) -> None:
        if target_start is None or target_end is None:
            return
        if self._run_table_covers_window(
            "job_narrative_candidate_run",
            symbol,
            target_start,
            target_end,
            version_col="rule_version",
            expected_version=NARRATIVE_RULE_VERSION,
        ):
            return
        raise RuntimeError(
            f"missing narrative candidates for requested window [{target_start.strftime('%Y-%m-%d')} ~ {target_end.strftime('%Y-%m-%d')}]; run observe-scan-narrative first"
        )

    def _require_narrative_event_dependency(
        self,
        symbol: str,
        target_start: Optional[pd.Timestamp],
        target_end: Optional[pd.Timestamp],
        provider: Optional[str] = None,
    ) -> None:
        if target_start is None or target_end is None:
            return
        if self._run_table_covers_window(
            "job_narrative_event_run",
            symbol,
            target_start,
            target_end,
            version_col="rule_version",
            expected_version=NARRATIVE_RULE_VERSION,
            provider=provider,
        ):
            return
        raise RuntimeError(
            f"missing formal narrative for requested window [{target_start.strftime('%Y-%m-%d')} ~ {target_end.strftime('%Y-%m-%d')}]; run observe-analyze-narrative first"
        )

    def ensure_symbol_events(self, symbol: str, force: bool = False) -> None:
        latest_trade_date = self._latest_local_trade_date(symbol)
        if latest_trade_date is None:
            return
        run = self.db.fetch_one(
            "SELECT * FROM job_kline_event_run WHERE symbol = ? ORDER BY finished_at DESC NULLS LAST, created_at DESC LIMIT 1",
            [symbol],
        )
        should_run = force or not run
        if run and not force:
            run_end = run.get("end_date")
            run_version = str(run.get("rule_version") or "")
            if pd.notna(run_end):
                run_end = pd.Timestamp(run_end).tz_localize(None)
            if run_version != EVENT_RULE_VERSION or run.get("status") != "success":
                should_run = True
            elif str(run.get("message") or "") == "partial":
                should_run = True
            elif pd.isna(run_end) or pd.Timestamp(run_end) < latest_trade_date:
                should_run = True
        if should_run:
            self.refresh_symbol_events(symbol)

    def refresh_symbol_events(
        self,
        symbol: str,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> dict:
        scan_bars, target_bars, target_start, target_end, partial_mode = self._prepare_event_scan_bars(
            symbol,
            start=start,
            end=end,
            recent_days=recent_days,
            warmup_days=warmup_days,
        )
        ts = now_ts()
        run_id = new_id("evrun")
        if target_bars.empty:
            self.db.execute(
                "INSERT INTO job_kline_event_run(id, symbol, start_date, end_date, detector_set, rule_version, bars_count, events_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, symbol, target_start, target_end, "observe_event_engine", EVENT_RULE_VERSION, 0, 0, "success", "no bars in target window", ts, ts],
            )
            return {"bars_count": 0, "events_count": 0, "target_start": target_start, "target_end": target_end, "partial_mode": partial_mode}
        try:
            events, links, meta = scan_symbol_events(symbol, scan_bars)
            target_start_ts = pd.Timestamp(target_start).tz_localize(None) if target_start is not None else None
            target_end_ts = pd.Timestamp(target_end).tz_localize(None) if target_end is not None else None
            filtered_events = []
            for event in events:
                event_date = pd.Timestamp(event.event_date).tz_localize(None) if event.event_date is not None else None
                if target_start_ts is not None and event_date is not None and event_date < target_start_ts:
                    continue
                if target_end_ts is not None and event_date is not None and event_date > target_end_ts:
                    continue
                filtered_events.append(event)
            if partial_mode:
                old_rows = self.db.fetch_df(
                    "SELECT id FROM fact_kline_event WHERE symbol = ? AND event_date >= ? AND event_date <= ?",
                    [symbol, target_start_ts, target_end_ts],
                )
                old_ids = old_rows["id"].tolist() if old_rows is not None and not old_rows.empty else []
                if old_ids:
                    placeholders = ",".join(["?"] * len(old_ids))
                    params = old_ids + old_ids
                    self.db.execute(
                        f"DELETE FROM fact_kline_event_link WHERE parent_event_id IN ({placeholders}) OR child_event_id IN ({placeholders})",
                        params,
                    )
                self.db.execute(
                    "DELETE FROM fact_kline_event WHERE symbol = ? AND event_date >= ? AND event_date <= ?",
                    [symbol, target_start_ts, target_end_ts],
                )
            else:
                self.db.execute("DELETE FROM fact_kline_event_link WHERE parent_event_id IN (SELECT id FROM fact_kline_event WHERE symbol = ?) OR child_event_id IN (SELECT id FROM fact_kline_event WHERE symbol = ?)", [symbol, symbol])
                self.db.execute("DELETE FROM fact_kline_event WHERE symbol = ?", [symbol])
            key_to_id = {}
            rows = []
            for event in filtered_events:
                event_id = new_event_id("kevt")
                key_to_id[event.event_key or event_id] = event_id
                rows.append(event.to_row(event_id))
            if rows:
                self.db.execute_many(
                    "INSERT INTO fact_kline_event(id, symbol, event_type, event_level, event_date, window_start, window_end, direction, polarity, phase, strength, confidence, market_regime, sector_regime, detector_name, rule_version, rule_params_json, features_json, summary, source_bar_date, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            link_rows = []
            for parent_key, child_key, link_type in links:
                parent_id = key_to_id.get(parent_key)
                child_id = key_to_id.get(child_key)
                if parent_id and child_id:
                    link_rows.append((new_id("klnk"), parent_id, child_id, link_type, 1.0, ts))
            if link_rows:
                self.db.execute_many(
                    "INSERT INTO fact_kline_event_link(id, parent_event_id, child_event_id, link_type, weight, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    link_rows,
                )
            bars_count = int(len(target_bars))
            events_count = int(len(filtered_events))
            self.db.execute(
                "INSERT INTO job_kline_event_run(id, symbol, start_date, end_date, detector_set, rule_version, bars_count, events_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, symbol, target_start_ts, target_end_ts, "observe_event_engine", EVENT_RULE_VERSION, bars_count, events_count, "success", "partial" if partial_mode else "", ts, now_ts()],
            )
            return {
                "bars_count": bars_count,
                "events_count": events_count,
                "target_start": target_start_ts,
                "target_end": target_end_ts,
                "partial_mode": partial_mode,
                "scan_bars_count": int(len(scan_bars)),
            }
        except Exception as exc:
            self.db.execute(
                "INSERT INTO job_kline_event_run(id, symbol, start_date, end_date, detector_set, rule_version, bars_count, events_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, symbol, target_start, target_end, "observe_event_engine", EVENT_RULE_VERSION, 0, 0, "failed", str(exc), ts, now_ts()],
            )
            raise

    def list_symbol_events(self, symbol: str, event_levels: Optional[Iterable[str]] = None, limit: Optional[int] = None, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> pd.DataFrame:
        sql = "SELECT * FROM fact_kline_event WHERE symbol = ?"
        params: list = [symbol]
        if event_levels:
            levels = list(event_levels)
            placeholders = ",".join(["?"] * len(levels))
            sql += f" AND event_level IN ({placeholders})"
            params.extend(levels)
        start_ts = self._normalize_scan_date(start)
        end_ts = self._normalize_scan_date(end)
        if start_ts is not None:
            sql += " AND event_date >= ?"
            params.append(start_ts)
        if end_ts is not None:
            sql += " AND event_date <= ?"
            params.append(end_ts)
        sql += " ORDER BY event_date DESC, created_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.db.fetch_df(sql, params)

    def query_kline_events(
        self,
        symbol: Optional[str] = None,
        all_watch: bool = False,
        include_archived: bool = False,
        event_levels: Optional[Iterable[str]] = None,
        event_types: Optional[Iterable[str]] = None,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        limit: Optional[int] = 100,
        latest_per_symbol: bool = False,
    ) -> pd.DataFrame:
        params: list = []
        where_clauses: list[str] = []

        if symbol:
            where_clauses.append("e.symbol = ?")
            params.append(str(symbol).zfill(6))
        elif all_watch:
            watch_sql = "SELECT DISTINCT symbol FROM watch_item"
            if not include_archived:
                watch_sql += " WHERE status <> 'archived'"
            watch_df = self.db.fetch_df(watch_sql)
            symbols = sorted(set(watch_df["symbol"].astype(str).tolist())) if watch_df is not None and not watch_df.empty else []
            if not symbols:
                return pd.DataFrame()
            placeholders = ",".join(["?"] * len(symbols))
            where_clauses.append(f"e.symbol IN ({placeholders})")
            params.extend(symbols)

        if event_levels:
            levels = [str(x) for x in event_levels if x]
            if levels:
                placeholders = ",".join(["?"] * len(levels))
                where_clauses.append(f"e.event_level IN ({placeholders})")
                params.extend(levels)

        if event_types:
            types = [str(x) for x in event_types if x]
            if types:
                placeholders = ",".join(["?"] * len(types))
                where_clauses.append(f"e.event_type IN ({placeholders})")
                params.extend(types)

        start_ts = self._normalize_scan_date(start)
        end_ts = self._normalize_scan_date(end)
        if start_ts is not None:
            where_clauses.append("e.event_date >= ?")
            params.append(start_ts)
        if end_ts is not None:
            where_clauses.append("e.event_date <= ?")
            params.append(end_ts)

        where_sql = " WHERE " + " AND ".join(where_clauses) if where_clauses else ""
        base_sql = f"""
            SELECT
                e.symbol,
                sm.name,
                e.event_date,
                e.event_level,
                e.event_type,
                e.direction,
                e.polarity,
                e.phase,
                e.strength,
                e.confidence,
                e.summary,
                e.window_start,
                e.window_end,
                e.detector_name,
                e.rule_version,
                e.created_at
            FROM fact_kline_event e
            LEFT JOIN stock_master sm ON sm.symbol = e.symbol
            {where_sql}
        """
        order_sql = " ORDER BY event_date DESC, created_at DESC, symbol ASC"

        if latest_per_symbol:
            sql = f"""
                SELECT * EXCLUDE (rn) FROM (
                    SELECT base.*, ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY event_date DESC, created_at DESC) AS rn
                    FROM ({base_sql}) base
                ) t
                WHERE rn = 1
                ORDER BY event_date DESC, symbol ASC
            """
            if limit:
                sql += f" LIMIT {int(limit)}"
        else:
            sql = base_sql + order_sql
            if limit:
                sql += f" LIMIT {int(limit)}"

        df = self.db.fetch_df(sql, params)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.copy()
        df["event_label"] = df["event_type"].astype(str).map(lambda x: EVENT_LABELS.get(x, x))
        if "event_date" in df.columns:
            df["event_date"] = pd.to_datetime(df["event_date"], errors="coerce")
        if "window_start" in df.columns:
            df["window_start"] = pd.to_datetime(df["window_start"], errors="coerce")
        if "window_end" in df.columns:
            df["window_end"] = pd.to_datetime(df["window_end"], errors="coerce")
        return df

    def get_symbol_event_snapshot(self, symbol: str, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> dict:
        events = self.list_symbol_events(symbol, event_levels=["structural", "atomic"], limit=30, start=start, end=end)
        if events is None or events.empty:
            return {
                "status": "missing",
                "current_structure": None,
                "recent_event_summary": None,
                "recent_atomic_summary": None,
                "latest_event_date": None,
            }
        snapshot = latest_structure_snapshot(events)
        atomic = events[events["event_level"] == "atomic"].copy() if events is not None and not events.empty else pd.DataFrame()
        atomic_recent = []
        if atomic is not None and not atomic.empty:
            atomic = atomic.sort_values(["event_date", "created_at"], ascending=[False, False]).head(5)
            for _, row in atomic.iterrows():
                label = EVENT_LABELS.get(str(row["event_type"]), str(row["event_type"]))
                atomic_recent.append(f"{pd.Timestamp(row['event_date']).strftime('%Y-%m-%d')} {label}")
        snapshot["status"] = "ready"
        snapshot["recent_atomic_summary"] = "；".join(atomic_recent) if atomic_recent else None
        latest_dt = events["event_date"].dropna().max() if "event_date" in events.columns else None
        snapshot["latest_event_date"] = pd.Timestamp(latest_dt).strftime("%Y-%m-%d") if latest_dt is not None and not pd.isna(latest_dt) else None
        return snapshot

    def ensure_symbol_narrative_candidates(self, symbol: str, force: bool = False) -> None:
        latest_trade_date = self._latest_local_trade_date(symbol)
        if latest_trade_date is None:
            return
        latest = self.db.fetch_one(
            "SELECT event_date, rule_version FROM fact_narrative_candidate WHERE symbol = ? ORDER BY event_date DESC, created_at DESC LIMIT 1",
            [symbol],
        )
        should_run = force or not latest
        if latest and not force:
            latest_event_date = latest.get("event_date")
            if pd.notna(latest_event_date):
                latest_event_date = pd.Timestamp(latest_event_date).tz_localize(None)
            rule_version = str(latest.get("rule_version") or "")
            if rule_version != NARRATIVE_RULE_VERSION:
                should_run = True
            elif pd.isna(latest_event_date) or latest_event_date < latest_trade_date:
                should_run = True
        if should_run:
            raise RuntimeError("narrative candidates are missing or stale; run observe-scan-narrative first")

    def _load_symbol_narrative_candidates_df(self, symbol: str, limit: Optional[int] = None, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> pd.DataFrame:
        sql = "SELECT * FROM fact_narrative_candidate WHERE symbol = ?"
        params = [symbol]
        start_ts = self._normalize_scan_date(start)
        end_ts = self._normalize_scan_date(end)
        if start_ts is not None:
            sql += " AND event_date >= ?"
            params.append(start_ts)
        if end_ts is not None:
            sql += " AND event_date <= ?"
            params.append(end_ts)
        sql += " ORDER BY event_date DESC, created_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.db.fetch_df(sql, params)

    def _replace_symbol_narrative_candidates(self, symbol: str, candidates, target_start: Optional[pd.Timestamp] = None, target_end: Optional[pd.Timestamp] = None, partial_mode: bool = False) -> None:
        if partial_mode and target_start is not None and target_end is not None:
            self.db.execute("DELETE FROM fact_narrative_candidate WHERE symbol = ? AND event_date >= ? AND event_date <= ?", [symbol, target_start, target_end])
        else:
            self.db.execute("DELETE FROM fact_narrative_candidate WHERE symbol = ?", [symbol])
        rows = []
        for cand in candidates:
            rows.append(cand.to_row(new_id("ncand")))
        if rows:
            self.db.execute_many(
                "INSERT INTO fact_narrative_candidate(id, symbol, candidate_type, event_date, window_start, window_end, phase, direction, polarity, strength, confidence, summary, features_json, evidence_events_json, rule_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def scan_narrative_candidates(
        self,
        symbol: str,
        force: bool = False,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> int:
        window = self._prepare_analysis_window(symbol, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
        target_bars = window["target_bars"]
        target_start = window["target_start"]
        target_end = window["target_end"]
        partial_mode = bool(window["partial_mode"])
        ts = now_ts()
        run_id = new_id("ncrun")
        if target_bars is None or target_bars.empty:
            self.db.execute(
                "INSERT INTO job_narrative_candidate_run(id, symbol, start_date, end_date, rule_version, candidate_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, symbol, target_start, target_end, NARRATIVE_RULE_VERSION, 0, "success", "no bars in target window", ts, ts],
            )
            return 0
        self._require_event_dependency(symbol, target_start, target_end)
        scan_start = window.get("scan_start")
        scan_bars = window.get("scan_bars")
        events_df = self.db.fetch_df(
            "SELECT * FROM fact_kline_event WHERE symbol = ? AND event_date >= ? AND event_date <= ? ORDER BY event_date DESC, created_at DESC",
            [symbol, scan_start or target_start, target_end],
        )
        candidates = detect_narrative_candidates(symbol, scan_bars, events_df)
        filtered = []
        for cand in candidates:
            event_date = pd.Timestamp(cand.event_date).tz_localize(None)
            if target_start is not None and event_date < target_start:
                continue
            if target_end is not None and event_date > target_end:
                continue
            filtered.append(cand)
        self._replace_symbol_narrative_candidates(symbol, filtered, target_start=target_start, target_end=target_end, partial_mode=partial_mode)
        self.db.execute(
            "INSERT INTO job_narrative_candidate_run(id, symbol, start_date, end_date, rule_version, candidate_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [run_id, symbol, target_start, target_end, NARRATIVE_RULE_VERSION, len(filtered), "success", "partial" if partial_mode else "", ts, now_ts()],
        )
        return len(filtered)

    def scan_narrative_candidates_for_watch_pool(
        self,
        force: bool = False,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> dict:
        df = self.db.fetch_df("SELECT DISTINCT symbol FROM watch_item ORDER BY symbol")
        symbols = sorted(set(df["symbol"].astype(str).tolist())) if df is not None and not df.empty else []
        results = []
        for symbol in symbols:
            try:
                count = self.scan_narrative_candidates(symbol, force=force, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
                results.append({"symbol": symbol, "success": True, "count": count, "message": ""})
            except Exception as exc:
                results.append({"symbol": symbol, "success": False, "count": 0, "message": str(exc)})
        res_df = pd.DataFrame(results)
        return {
            "symbols": len(symbols),
            "success": int((res_df["success"] == True).sum()) if not res_df.empty else 0,
            "failed": int((res_df["success"] == False).sum()) if not res_df.empty else 0,
            "candidate_count": int(res_df["count"].sum()) if not res_df.empty else 0,
            "df": res_df,
        }

    def list_symbol_narrative_candidates(self, symbol: str, limit: int = 10, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> list[dict]:
        df = self._load_symbol_narrative_candidates_df(symbol, limit=limit, start=start, end=end)
        if df.empty:
            return []
        items = []
        for _, row in df.iterrows():
            event_date = row.get("event_date")
            event_date_text = pd.Timestamp(event_date).strftime("%Y-%m-%d") if pd.notna(event_date) else None
            items.append({
                "id": row.get("id"),
                "candidate_type": str(row.get("candidate_type") or ""),
                "label": NARRATIVE_CANDIDATE_LABELS.get(str(row.get("candidate_type") or ""), str(row.get("candidate_type") or "")),
                "event_date": event_date_text,
                "phase": row.get("phase"),
                "direction": row.get("direction"),
                "polarity": row.get("polarity"),
                "strength": float(row.get("strength") or 0.0),
                "confidence": float(row.get("confidence") or 0.0),
                "summary": row.get("summary"),
                "features": json.loads(row.get("features_json") or "{}") if row.get("features_json") else {},
                "evidence_events": json.loads(row.get("evidence_events_json") or "[]") if row.get("evidence_events_json") else [],
            })
        return items

    def get_symbol_narrative_candidate_snapshot(self, symbol: str, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> dict:
        items = self.list_symbol_narrative_candidates(symbol, limit=10, start=start, end=end)
        if not items:
            return {
                "status": "missing",
                "top_candidate_type": None,
                "top_candidate_label": None,
                "top_candidate_phase": None,
                "summary": None,
                "strength": None,
                "confidence": None,
                "phase": None,
                "items": [],
            }
        top = sorted(items, key=lambda x: (x.get("confidence") or 0.0, x.get("strength") or 0.0, x.get("event_date") or ""), reverse=True)[0]
        return {
            "status": "ready",
            "top_candidate_type": top.get("candidate_type"),
            "top_candidate_label": top.get("label"),
            "top_candidate_phase": top.get("phase"),
            "summary": top.get("summary"),
            "strength": top.get("strength"),
            "confidence": top.get("confidence"),
            "phase": top.get("phase"),
            "items": items,
        }

    def _load_symbol_narrative_events_df(self, symbol: str, limit: Optional[int] = None, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> pd.DataFrame:
        sql = "SELECT * FROM fact_narrative_event WHERE symbol = ?"
        params = [symbol]
        start_ts = self._normalize_scan_date(start)
        end_ts = self._normalize_scan_date(end)
        if start_ts is not None:
            sql += " AND event_date >= ?"
            params.append(start_ts)
        if end_ts is not None:
            sql += " AND event_date <= ?"
            params.append(end_ts)
        sql += " ORDER BY event_date DESC, created_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.db.fetch_df(sql, params)

    def _replace_symbol_narrative_events(self, symbol: str, items: list[dict], target_start: Optional[pd.Timestamp] = None, target_end: Optional[pd.Timestamp] = None, partial_mode: bool = False) -> None:
        if partial_mode and target_start is not None and target_end is not None:
            self.db.execute("DELETE FROM fact_narrative_event WHERE symbol = ? AND event_date >= ? AND event_date <= ?", [symbol, target_start, target_end])
        else:
            self.db.execute("DELETE FROM fact_narrative_event WHERE symbol = ?", [symbol])
        rows = []
        ts = now_ts()
        for item in items:
            rows.append((
                new_id("nrev"),
                symbol,
                item.get("event_date"),
                item.get("narrative_event_type"),
                item.get("phase"),
                item.get("strength"),
                item.get("confidence"),
                item.get("title"),
                item.get("summary"),
                json.dumps(item.get("evidence") or [], ensure_ascii=False),
                json.dumps(item.get("risks") or [], ensure_ascii=False),
                json.dumps(item.get("next_focus") or [], ensure_ascii=False),
                item.get("llm_commentary") or item.get("commentary"),
                item.get("source_candidate_id"),
                item.get("source_rule_version"),
                item.get("source_llm_model"),
                ts,
            ))
        if rows:
            self.db.execute_many(
                "INSERT INTO fact_narrative_event(id, symbol, event_date, narrative_event_type, phase, strength, confidence, title, summary, evidence_json, risks_json, next_focus_json, llm_commentary, source_candidate_id, source_rule_version, source_llm_model, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def ensure_symbol_narrative_event(self, symbol: str, force: bool = False, provider: Optional[str] = None) -> None:
        latest_event = self.db.fetch_one(
            "SELECT event_date, source_rule_version, source_llm_model, created_at FROM fact_narrative_event WHERE symbol = ? ORDER BY event_date DESC, created_at DESC LIMIT 1",
            [symbol],
        )
        if force or not latest_event:
            raise RuntimeError("formal narrative is missing; run observe-analyze-narrative first")

    def run_symbol_narrative_analysis(
        self,
        symbol: str,
        force: bool = False,
        provider: Optional[str] = None,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> dict:
        provider_name = provider or self.observe_settings.get("narrative_provider", "heuristic")
        window = self._prepare_analysis_window(symbol, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
        target_bars = window["target_bars"]
        target_start = window["target_start"]
        target_end = window["target_end"]
        partial_mode = bool(window["partial_mode"])
        ts = now_ts()
        run_id = new_id("nervrun")
        if target_bars is None or target_bars.empty:
            self.db.execute(
                "INSERT INTO job_narrative_event_run(id, symbol, start_date, end_date, provider, rule_version, event_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, symbol, target_start, target_end, provider_name, NARRATIVE_RULE_VERSION, 0, "success", "no bars in target window", ts, ts],
            )
            return {"narrative_event_type": "none", "provider": provider_name, "event_count": 0}
        self._require_narrative_candidate_dependency(symbol, target_start, target_end)
        package = build_narrative_package(self, symbol, start=target_start, end=target_end)
        result = analyze_narrative_with_llm(package, provider=provider_name, cfg=self.cfg)
        top = (package.get("narrative_candidates") or [None])[0]
        if result.get("narrative_event_type") == "none":
            self._replace_symbol_narrative_events(symbol, [], target_start=target_start, target_end=target_end, partial_mode=partial_mode)
            self.db.execute(
                "INSERT INTO job_narrative_event_run(id, symbol, start_date, end_date, provider, rule_version, event_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, symbol, target_start, target_end, provider_name, NARRATIVE_RULE_VERSION, 0, "success", "none", ts, now_ts()],
            )
            return result
        event_date = None
        if top and top.get("event_date"):
            event_date = pd.Timestamp(top.get("event_date")).tz_localize(None)
        else:
            latest_trade = self._latest_local_trade_date(symbol)
            event_date = latest_trade
        payload = {
            **result,
            "event_date": event_date,
            "source_candidate_id": top.get("id") if top else None,
            "source_rule_version": (top or {}).get("rule_version") or NARRATIVE_RULE_VERSION,
            "source_llm_model": result.get("source_model") or result.get("provider") or provider_name,
        }
        self._replace_symbol_narrative_events(symbol, [payload], target_start=target_start, target_end=target_end, partial_mode=partial_mode)
        self.db.execute(
            "INSERT INTO job_narrative_event_run(id, symbol, start_date, end_date, provider, rule_version, event_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [run_id, symbol, target_start, target_end, provider_name, NARRATIVE_RULE_VERSION, 1, "success", "partial" if partial_mode else "", ts, now_ts()],
        )
        return payload

    def run_watch_pool_narrative_analysis(
        self,
        force: bool = False,
        provider: Optional[str] = None,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> dict:
        df = self.db.fetch_df("SELECT DISTINCT symbol FROM watch_item ORDER BY symbol")
        symbols = sorted(set(df["symbol"].astype(str).tolist())) if df is not None and not df.empty else []
        results = []
        for symbol in symbols:
            try:
                res = self.run_symbol_narrative_analysis(symbol, force=force, provider=provider, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
                results.append({"symbol": symbol, "success": True, "narrative_event_type": res.get("narrative_event_type"), "summary": res.get("summary") or "", "message": ""})
            except Exception as exc:
                results.append({"symbol": symbol, "success": False, "narrative_event_type": None, "summary": "", "message": str(exc)})
        res_df = pd.DataFrame(results)
        return {
            "symbols": len(symbols),
            "success": int((res_df["success"] == True).sum()) if not res_df.empty else 0,
            "failed": int((res_df["success"] == False).sum()) if not res_df.empty else 0,
            "df": res_df,
        }

    def list_symbol_narrative_events(self, symbol: str, limit: int = 10, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> list[dict]:
        df = self._load_symbol_narrative_events_df(symbol, limit=limit, start=start, end=end)
        if df.empty:
            return []
        items = []
        for _, row in df.iterrows():
            event_date = row.get("event_date")
            event_date_text = pd.Timestamp(event_date).strftime("%Y-%m-%d") if pd.notna(event_date) else None
            items.append({
                "id": row.get("id"),
                "narrative_event_type": str(row.get("narrative_event_type") or ""),
                "label": NARRATIVE_EVENT_LABELS.get(str(row.get("narrative_event_type") or ""), str(row.get("narrative_event_type") or "")),
                "event_date": event_date_text,
                "phase": row.get("phase"),
                "strength": float(row.get("strength") or 0.0) if row.get("strength") not in {None, ""} else None,
                "confidence": float(row.get("confidence") or 0.0) if row.get("confidence") not in {None, ""} else None,
                "title": row.get("title"),
                "summary": row.get("summary"),
                "evidence": json.loads(row.get("evidence_json") or "[]") if row.get("evidence_json") else [],
                "risks": json.loads(row.get("risks_json") or "[]") if row.get("risks_json") else [],
                "next_focus": json.loads(row.get("next_focus_json") or "[]") if row.get("next_focus_json") else [],
                "llm_commentary": row.get("llm_commentary"),
                "source_llm_model": row.get("source_llm_model"),
            })
        return items

    def get_symbol_narrative_event_snapshot(self, symbol: str, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> dict:
        items = self.list_symbol_narrative_events(symbol, limit=5, start=start, end=end)
        if not items:
            return {
                "status": "missing",
                "top_narrative_type": None,
                "top_narrative_label": None,
                "narrative_phase": None,
                "narrative_summary": None,
                "narrative_strength": None,
                "narrative_confidence": None,
                "narrative_title": None,
                "evidence": [],
                "risks": [],
                "next_focus": [],
                "narrative_items": [],
            }
        top = items[0]
        return {
            "status": "ready",
            "top_narrative_type": top.get("narrative_event_type"),
            "top_narrative_label": top.get("label"),
            "narrative_phase": top.get("phase"),
            "narrative_summary": top.get("summary"),
            "narrative_strength": top.get("strength"),
            "narrative_confidence": top.get("confidence"),
            "narrative_title": top.get("title"),
            "evidence": top.get("evidence") or [],
            "risks": top.get("risks") or [],
            "next_focus": top.get("next_focus") or [],
            "llm_commentary": top.get("llm_commentary"),
            "source_llm_model": top.get("source_llm_model"),
            "narrative_items": items,
        }

    def _load_symbol_action_recommendations_df(self, symbol: str, limit: Optional[int] = None, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> pd.DataFrame:
        sql = "SELECT * FROM fact_action_recommendation WHERE symbol = ?"
        params = [symbol]
        start_ts = self._normalize_scan_date(start)
        end_ts = self._normalize_scan_date(end)
        if start_ts is not None:
            sql += " AND event_date >= ?"
            params.append(start_ts)
        if end_ts is not None:
            sql += " AND event_date <= ?"
            params.append(end_ts)
        sql += " ORDER BY event_date DESC, created_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.db.fetch_df(sql, params)

    def _replace_symbol_action_recommendations(self, symbol: str, items: list[dict], target_start: Optional[pd.Timestamp] = None, target_end: Optional[pd.Timestamp] = None, partial_mode: bool = False) -> None:
        if partial_mode and target_start is not None and target_end is not None:
            self.db.execute("DELETE FROM fact_action_recommendation WHERE symbol = ? AND event_date >= ? AND event_date <= ?", [symbol, target_start, target_end])
        else:
            self.db.execute("DELETE FROM fact_action_recommendation WHERE symbol = ?", [symbol])
        rows = []
        ts = now_ts()
        for item in items:
            rows.append((
                new_id("act"),
                symbol,
                item.get("event_date"),
                item.get("action"),
                item.get("confidence"),
                item.get("strength"),
                item.get("title"),
                item.get("summary"),
                json.dumps(item.get("reasons") or [], ensure_ascii=False),
                json.dumps(item.get("risks") or [], ensure_ascii=False),
                json.dumps(item.get("trigger_points") or [], ensure_ascii=False),
                item.get("position_mode"),
                item.get("source_narrative_event_id"),
                item.get("source_provider"),
                item.get("source_model"),
                ts,
            ))
        if rows:
            self.db.execute_many(
                "INSERT INTO fact_action_recommendation(id, symbol, event_date, action, confidence, strength, title, summary, reasons_json, risks_json, trigger_points_json, position_mode, source_narrative_event_id, source_provider, source_model, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def run_symbol_action_analysis(
        self,
        symbol: str,
        force: bool = False,
        provider: Optional[str] = None,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> dict:
        provider_name = provider or self.observe_settings.get("action_provider", "heuristic")
        window = self._prepare_analysis_window(symbol, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
        target_bars = window["target_bars"]
        target_start = window["target_start"]
        target_end = window["target_end"]
        partial_mode = bool(window["partial_mode"])
        ts = now_ts()
        run_id = new_id("actrun")
        if target_bars is None or target_bars.empty:
            self.db.execute(
                "INSERT INTO job_action_run(id, symbol, start_date, end_date, provider, rule_version, action_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [run_id, symbol, target_start, target_end, provider_name, ACTION_RULE_VERSION, 0, "success", "no bars in target window", ts, ts],
            )
            return {"action": "hold", "provider": provider_name, "action_count": 0}
        self._require_narrative_event_dependency(symbol, target_start, target_end)
        package = build_action_package(self, symbol, start=target_start, end=target_end)
        result = analyze_action_with_llm(package, provider=provider_name, cfg=self.cfg)
        narrative_snapshot = package.get("narrative_event") or {}
        narrative_items = narrative_snapshot.get("narrative_items") or []
        top_narr = narrative_items[0] if narrative_items else {}
        latest_trade = self._latest_local_trade_date(symbol)
        event_date = pd.Timestamp((top_narr or {}).get("event_date") or latest_trade or now_ts()).tz_localize(None)
        payload = {
            **result,
            "event_date": event_date,
            "source_narrative_event_id": (top_narr or {}).get("id"),
            "source_provider": result.get("provider") or provider_name,
            "source_model": result.get("source_model") or provider_name,
        }
        self._replace_symbol_action_recommendations(symbol, [payload], target_start=target_start, target_end=target_end, partial_mode=partial_mode)
        self.db.execute(
            "INSERT INTO job_action_run(id, symbol, start_date, end_date, provider, rule_version, action_count, status, message, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [run_id, symbol, target_start, target_end, provider_name, ACTION_RULE_VERSION, 1, "success", "partial" if partial_mode else "", ts, now_ts()],
        )
        return payload

    def run_watch_pool_action_analysis(
        self,
        force: bool = False,
        provider: Optional[str] = None,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        recent_days: Optional[int] = None,
        warmup_days: int = 60,
    ) -> dict:
        df = self.db.fetch_df("SELECT DISTINCT symbol FROM watch_item ORDER BY symbol")
        symbols = sorted(set(df["symbol"].astype(str).tolist())) if df is not None and not df.empty else []
        results = []
        for symbol in symbols:
            try:
                res = self.run_symbol_action_analysis(symbol, force=force, provider=provider, start=start, end=end, recent_days=recent_days, warmup_days=warmup_days)
                results.append({"symbol": symbol, "success": True, "action": res.get("action"), "summary": res.get("summary") or "", "message": ""})
            except Exception as exc:
                results.append({"symbol": symbol, "success": False, "action": None, "summary": "", "message": str(exc)})
        res_df = pd.DataFrame(results)
        return {
            "symbols": len(symbols),
            "success": int((res_df["success"] == True).sum()) if not res_df.empty else 0,
            "failed": int((res_df["success"] == False).sum()) if not res_df.empty else 0,
            "df": res_df,
        }

    def list_symbol_action_recommendations(self, symbol: str, limit: int = 5, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> list[dict]:
        df = self._load_symbol_action_recommendations_df(symbol, limit=limit, start=start, end=end)
        if df.empty:
            return []
        items = []
        for _, row in df.iterrows():
            event_date = row.get("event_date")
            event_date_text = pd.Timestamp(event_date).strftime("%Y-%m-%d") if pd.notna(event_date) else None
            action = str(row.get("action") or "")
            items.append({
                "id": row.get("id"),
                "action": action,
                "label": ACTION_LABELS.get(action, action),
                "event_date": event_date_text,
                "confidence": float(row.get("confidence") or 0.0) if row.get("confidence") not in {None, ""} else None,
                "strength": float(row.get("strength") or 0.0) if row.get("strength") not in {None, ""} else None,
                "title": row.get("title"),
                "summary": row.get("summary"),
                "reasons": json.loads(row.get("reasons_json") or "[]") if row.get("reasons_json") else [],
                "risks": json.loads(row.get("risks_json") or "[]") if row.get("risks_json") else [],
                "trigger_points": json.loads(row.get("trigger_points_json") or "[]") if row.get("trigger_points_json") else [],
                "position_mode": row.get("position_mode"),
                "source_provider": row.get("source_provider"),
                "source_model": row.get("source_model"),
            })
        return items

    def get_symbol_action_snapshot(self, symbol: str, start: Optional[str | pd.Timestamp] = None, end: Optional[str | pd.Timestamp] = None) -> dict:
        items = self.list_symbol_action_recommendations(symbol, limit=5, start=start, end=end)
        if not items:
            return {
                "status": "missing",
                "action": None,
                "action_label": None,
                "action_summary": None,
                "action_title": None,
                "action_confidence": None,
                "action_strength": None,
                "reasons": [],
                "risks": [],
                "trigger_points": [],
                "source_provider": None,
                "source_model": None,
                "action_items": [],
            }
        top = items[0]
        return {
            "status": "ready",
            "action": top.get("action"),
            "action_label": top.get("label"),
            "action_summary": top.get("summary"),
            "action_title": top.get("title"),
            "action_confidence": top.get("confidence"),
            "action_strength": top.get("strength"),
            "reasons": top.get("reasons") or [],
            "risks": top.get("risks") or [],
            "trigger_points": top.get("trigger_points") or [],
            "position_mode": top.get("position_mode"),
            "source_provider": top.get("source_provider"),
            "source_model": top.get("source_model"),
            "action_items": items,
        }

    def query_action_recommendations(
        self,
        symbol: Optional[str] = None,
        all_watch: bool = False,
        include_archived: bool = False,
        actions: Optional[Iterable[str]] = None,
        start: Optional[str | pd.Timestamp] = None,
        end: Optional[str | pd.Timestamp] = None,
        limit: Optional[int] = 100,
    ) -> pd.DataFrame:
        params: list = []
        where_clauses: list[str] = []
        if symbol:
            where_clauses.append("a.symbol = ?")
            params.append(str(symbol).zfill(6))
        elif all_watch:
            watch_sql = "SELECT DISTINCT symbol FROM watch_item"
            if not include_archived:
                watch_sql += " WHERE status <> 'archived'"
            watch_df = self.db.fetch_df(watch_sql)
            symbols = sorted(set(watch_df["symbol"].astype(str).tolist())) if watch_df is not None and not watch_df.empty else []
            if not symbols:
                return pd.DataFrame()
            placeholders = ",".join(["?"] * len(symbols))
            where_clauses.append(f"a.symbol IN ({placeholders})")
            params.extend(symbols)
        if actions:
            acts = [str(x).lower() for x in actions if x]
            if acts:
                placeholders = ",".join(["?"] * len(acts))
                where_clauses.append(f"a.action IN ({placeholders})")
                params.extend(acts)
        start_ts = self._normalize_scan_date(start)
        end_ts = self._normalize_scan_date(end)
        if start_ts is not None:
            where_clauses.append("a.event_date >= ?")
            params.append(start_ts)
        if end_ts is not None:
            where_clauses.append("a.event_date <= ?")
            params.append(end_ts)
        where_sql = " WHERE " + " AND ".join(where_clauses) if where_clauses else ""
        sql = f"""
            SELECT a.symbol, sm.name, a.event_date, a.action, a.confidence, a.strength, a.title, a.summary, a.position_mode, a.source_provider, a.source_model, a.created_at
            FROM fact_action_recommendation a
            LEFT JOIN stock_master sm ON sm.symbol = a.symbol
            {where_sql}
            ORDER BY a.event_date DESC, a.created_at DESC, a.symbol ASC
        """
        if limit:
            sql += f" LIMIT {int(limit)}"
        df = self.db.fetch_df(sql, params)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.copy()
        df["action_label"] = df["action"].astype(str).map(lambda x: ACTION_LABELS.get(x, x))
        if "event_date" in df.columns:
            df["event_date"] = pd.to_datetime(df["event_date"], errors="coerce")
        return df

    def create_watch_plan_from_file(self, file_path: Path) -> str:
        plan = load_plan_yaml(file_path)
        topic_id = None
        if plan.get("topic"):
            topic_id = self.create_topic(str(plan.get("topic")))
        existing = self.db.fetch_one("SELECT id FROM watch_plan WHERE symbol = ? AND plan_name = ? ORDER BY updated_at DESC NULLS LAST, created_at DESC NULLS LAST LIMIT 1", [plan["symbol"], plan["plan_name"]])
        plan_id = str(existing.get("id")) if existing else new_id("plan")
        ts = now_ts()
        if existing:
            self.db.execute(
                """
                UPDATE watch_plan SET plan_type=?, status=?, priority=?, topic_id=?, thesis=?, market_note=?, plan_note=?, position_mode=?, cost_basis=?, position_size=?, valid_from=?, valid_to=?, scan_frequency=?, time_horizon=?, rules_json=?, source_file=?, rule_version=?, updated_at=? WHERE id=?
                """,
                [plan.get("plan_type"), plan.get("status"), plan.get("priority"), topic_id, plan.get("thesis"), plan.get("market_note"), plan.get("plan_note"), plan.get("position_mode"), plan.get("cost_basis"), plan.get("position_size"), plan.get("valid_from"), plan.get("valid_to"), plan.get("scan_frequency"), plan.get("time_horizon"), json.dumps(plan.get("rules") or {}, ensure_ascii=False), plan.get("source_file"), PLAN_RULE_VERSION, ts, plan_id],
            )
        else:
            self.db.execute(
                """
                INSERT INTO watch_plan(id, symbol, plan_name, plan_type, status, priority, topic_id, thesis, market_note, plan_note, position_mode, cost_basis, position_size, valid_from, valid_to, scan_frequency, time_horizon, rules_json, source_file, last_state, last_eval_at, last_triggered_at, current_score, current_level, rule_version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [plan_id, plan.get("symbol"), plan.get("plan_name"), plan.get("plan_type"), plan.get("status"), plan.get("priority"), topic_id, plan.get("thesis"), plan.get("market_note"), plan.get("plan_note"), plan.get("position_mode"), plan.get("cost_basis"), plan.get("position_size"), plan.get("valid_from"), plan.get("valid_to"), plan.get("scan_frequency"), plan.get("time_horizon"), json.dumps(plan.get("rules") or {}, ensure_ascii=False), plan.get("source_file"), "idle", None, None, 0.0, "info", PLAN_RULE_VERSION, ts, ts],
            )
        return plan_id

    def list_watch_plans(
        self,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        plan_type: Optional[str] = None,
        active_only: bool = False,
        limit: Optional[int] = 200,
    ) -> pd.DataFrame:
        sql = """
            SELECT p.*, sm.name, t.name AS topic_name
            FROM watch_plan p
            LEFT JOIN stock_master sm ON sm.symbol = p.symbol
            LEFT JOIN topic t ON t.id = p.topic_id
            WHERE 1=1
        """
        params: list = []
        if symbol:
            sql += " AND p.symbol = ?"
            params.append(str(symbol).zfill(6))
        if active_only:
            sql += " AND p.status = 'active'"
        elif status:
            sql += " AND p.status = ?"
            params.append(status)
        if plan_type:
            sql += " AND p.plan_type = ?"
            params.append(plan_type)
        sql += " ORDER BY CASE WHEN p.status='active' THEN 0 ELSE 1 END, p.priority DESC, p.updated_at DESC NULLS LAST, p.created_at DESC NULLS LAST"
        if limit:
            sql += f" LIMIT {int(limit)}"
        df = self.db.fetch_df(sql, params)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.copy()
        if 'created_at' in df.columns:
            df['created_at'] = pd.to_datetime(df['created_at'], errors='coerce')
        if 'updated_at' in df.columns:
            df['updated_at'] = pd.to_datetime(df['updated_at'], errors='coerce')
        if 'last_eval_at' in df.columns:
            df['last_eval_at'] = pd.to_datetime(df['last_eval_at'], errors='coerce')
        return df

    def get_watch_plan(self, plan_id: Optional[str] = None, symbol: Optional[str] = None) -> Optional[dict]:
        if plan_id:
            row = self.db.fetch_one("SELECT * FROM watch_plan WHERE id = ?", [plan_id])
        elif symbol:
            row = self.db.fetch_one("SELECT * FROM watch_plan WHERE symbol = ? ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, updated_at DESC NULLS LAST, created_at DESC NULLS LAST LIMIT 1", [str(symbol).zfill(6)])
        else:
            return None
        if not row:
            return None
        row = dict(row)
        try:
            row['rules'] = json.loads(str(row.get('rules_json') or '{}'))
        except Exception:
            row['rules'] = {}
        return row

    def _get_position_context(self, symbol: str) -> dict:
        watch_df = self.list_watch_items(include_archived=True, refresh_metrics=False)
        if watch_df is None or watch_df.empty:
            return {'position_mode': 'flat', 'cost_basis': None, 'position_size': 0.0, 'latest_price': None, 'unrealized_pct': None}
        row = watch_df[watch_df['symbol'].astype(str) == str(symbol).zfill(6)]
        if row.empty:
            return {'position_mode': 'flat', 'cost_basis': None, 'position_size': 0.0, 'latest_price': None, 'unrealized_pct': None}
        r = row.iloc[0].to_dict()
        watch_id = str(r.get('id'))
        trades_df = self.list_trades(watch_id)
        position_qty = 0.0
        avg_cost = None
        if trades_df is not None and not trades_df.empty:
            tdf = trades_df.copy()
            tdf['quantity'] = pd.to_numeric(tdf.get('quantity'), errors='coerce')
            tdf['price'] = pd.to_numeric(tdf.get('price'), errors='coerce')
            buys = tdf[tdf['trade_type'].astype(str).str.lower().isin(['buy','add','increase'])].copy()
            sells = tdf[tdf['trade_type'].astype(str).str.lower().isin(['sell','reduce','decrease'])].copy()
            buy_qty = float(buys['quantity'].fillna(0).sum()) if not buys.empty else 0.0
            sell_qty = float(sells['quantity'].fillna(0).sum()) if not sells.empty else 0.0
            position_qty = buy_qty - sell_qty
            if buy_qty > 0:
                amount = float((buys['quantity'].fillna(0) * buys['price'].fillna(0)).sum())
                avg_cost = amount / buy_qty if buy_qty else None
        latest_price = _safe_float(r.get('latest_price'), None)
        unrealized_pct = None
        if avg_cost and latest_price:
            unrealized_pct = (latest_price / avg_cost - 1.0) * 100.0
        return {
            'position_mode': 'holding' if position_qty > 0 else 'flat',
            'cost_basis': avg_cost,
            'position_size': position_qty,
            'latest_price': latest_price,
            'unrealized_pct': unrealized_pct,
        }

    def _load_symbol_events_df(self, symbol: str, days: int = 120) -> pd.DataFrame:
        latest_trade = self._latest_local_trade_date(symbol)
        start = latest_trade - pd.Timedelta(days=int(days)) if latest_trade is not None else None
        return self.list_symbol_events(symbol, event_levels=['atomic', 'structural'], limit=500, start=start, end=latest_trade)

    def _replace_plan_alerts_for_date(self, plan_id: str, alert_date: pd.Timestamp, alerts: list[dict], symbol: str) -> int:
        self.db.execute("DELETE FROM watch_plan_alert WHERE plan_id = ? AND alert_date = ?", [plan_id, alert_date])
        if not alerts:
            return 0
        rows = []
        ts = now_ts()
        for alert in alerts:
            alert_id = new_id('plan_alert')
            rows.append([
                alert_id,
                plan_id,
                symbol,
                alert_date,
                alert_date,
                alert.get('alert_type'),
                alert.get('level'),
                float(alert.get('score') or 0.0),
                alert.get('title'),
                alert.get('summary'),
                json.dumps(alert.get('reasons') or [], ensure_ascii=False),
                json.dumps(alert.get('risks') or [], ensure_ascii=False),
                json.dumps(alert.get('next_focus') or [], ensure_ascii=False),
                json.dumps(alert.get('payload') or {}, ensure_ascii=False),
                ts,
            ])
        self.db.execute_many(
            "INSERT INTO watch_plan_alert(id, plan_id, symbol, alert_time, alert_date, alert_type, level, score, title, summary, reasons_json, risks_json, next_focus_json, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        return len(rows)

    def scan_watch_plans(
        self,
        symbol: Optional[str] = None,
        all_active: bool = False,
        as_of: Optional[str | pd.Timestamp] = None,
    ) -> dict:
        plans_df = self.list_watch_plans(symbol=symbol, active_only=all_active or not symbol, limit=1000)
        if plans_df is None or plans_df.empty:
            return {'plans': 0, 'success': 0, 'failed': 0, 'alerts': 0, 'df': pd.DataFrame()}
        run_date = self._normalize_scan_date(as_of) or now_ts().normalize()
        rows = []
        success = failed = alert_count = 0
        for _, row in plans_df.iterrows():
            plan = self.get_watch_plan(plan_id=str(row['id'])) or {}
            pid = str(plan.get('id'))
            sym = str(plan.get('symbol')).zfill(6)
            bars = self.market.read_daily(sym)
            events_df = self._load_symbol_events_df(sym, days=180)
            narrative_snapshot = self.get_symbol_narrative_event_snapshot(sym)
            has_event_conditions = 'has_event' in json.dumps(plan.get('rules') or {}, ensure_ascii=False) or 'not_has_event' in json.dumps(plan.get('rules') or {}, ensure_ascii=False)
            has_narrative_conditions = 'has_narrative' in json.dumps(plan.get('rules') or {}, ensure_ascii=False) or 'not_has_narrative' in json.dumps(plan.get('rules') or {}, ensure_ascii=False)
            ts = now_ts()
            run_id = new_id('plan_run')
            try:
                if has_event_conditions and (events_df is None or events_df.empty):
                    raise RuntimeError('missing event scan; run observe-scan-events first')
                if has_narrative_conditions and str((narrative_snapshot or {}).get('status') or 'missing') != 'ready':
                    raise RuntimeError('missing formal narrative; run observe-analyze-narrative first')
                position_ctx = self._get_position_context(sym)
                result = evaluate_plan(plan, bars, events_df, narrative_snapshot=narrative_snapshot, watch_detail=position_ctx)
                alerts = result.get('alerts') or []
                inserted = self._replace_plan_alerts_for_date(pid, run_date, alerts, sym)
                primary = result.get('primary_alert') or {}
                self.db.execute(
                    "UPDATE watch_plan SET last_state=?, last_eval_at=?, last_triggered_at=?, current_score=?, current_level=?, updated_at=? WHERE id=?",
                    [result.get('primary_state'), ts, run_date if inserted else plan.get('last_triggered_at'), float(result.get('primary_score') or 0.0), result.get('primary_level'), ts, pid],
                )
                self.db.execute(
                    "INSERT INTO job_watch_plan_run(id, plan_id, symbol, run_date, status, message, score, level, alert_count, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [run_id, pid, sym, run_date, 'success', result.get('status'), float(result.get('primary_score') or 0.0), result.get('primary_level'), int(inserted), ts, now_ts()],
                )
                rows.append({'plan_id': pid, 'symbol': sym, 'plan_name': plan.get('plan_name'), 'plan_type': plan.get('plan_type'), 'state': result.get('primary_state'), 'level': result.get('primary_level'), 'score': result.get('primary_score'), 'alerts': inserted, 'message': result.get('status')})
                success += 1
                alert_count += inserted
            except Exception as exc:
                self.db.execute(
                    "INSERT INTO job_watch_plan_run(id, plan_id, symbol, run_date, status, message, score, level, alert_count, created_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [run_id, pid, sym, run_date, 'failed', str(exc), 0.0, 'info', 0, ts, now_ts()],
                )
                rows.append({'plan_id': pid, 'symbol': sym, 'plan_name': plan.get('plan_name'), 'plan_type': plan.get('plan_type'), 'state': 'failed', 'level': 'info', 'score': 0.0, 'alerts': 0, 'message': str(exc)})
                failed += 1
        return {'plans': int(len(plans_df)), 'success': success, 'failed': failed, 'alerts': alert_count, 'df': pd.DataFrame(rows)}

    def query_watch_plan_alerts(
        self,
        symbol: Optional[str] = None,
        all_active: bool = False,
        latest: bool = False,
        limit: Optional[int] = 100,
    ) -> pd.DataFrame:
        params: list = []
        where = []
        if symbol:
            where.append('a.symbol = ?')
            params.append(str(symbol).zfill(6))
        elif all_active:
            where.append("p.status = 'active'")
        where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''
        base_sql = f"""
            SELECT a.*, p.plan_name, p.plan_type, sm.name, t.name AS topic_name
            FROM watch_plan_alert a
            LEFT JOIN watch_plan p ON p.id = a.plan_id
            LEFT JOIN stock_master sm ON sm.symbol = a.symbol
            LEFT JOIN topic t ON t.id = p.topic_id
            {where_sql}
        """
        if latest:
            sql = f"""
                SELECT * EXCLUDE (rn) FROM (
                    SELECT base.*, ROW_NUMBER() OVER (PARTITION BY plan_id ORDER BY alert_time DESC, created_at DESC) AS rn
                    FROM ({base_sql}) base
                ) t WHERE rn = 1 ORDER BY alert_time DESC, symbol ASC
            """
        else:
            sql = base_sql + ' ORDER BY alert_time DESC, created_at DESC, symbol ASC'
        if limit:
            sql += f" LIMIT {int(limit)}"
        df = self.db.fetch_df(sql, params)
        if df is None or df.empty:
            return pd.DataFrame()
        for c in ['alert_time','alert_date','created_at']:
            if c in df.columns:
                df[c] = pd.to_datetime(df[c], errors='coerce')
        df['alert_label'] = df['alert_type'].astype(str).map(lambda x: ALERT_TYPE_LABELS.get(x, x))
        return df

    def sync_stock_master_from_local_list(self) -> None:
        stock_lists = sorted(self.cfg.data_dir.glob("stock_list_*.parquet"))
        if not stock_lists:
            return
        path = stock_lists[-1]
        df = pd.read_parquet(path)
        if df.empty:
            return
        now = now_ts()
        rows = []
        for row in df.itertuples(index=False):
            rows.append((str(getattr(row, "symbol")).zfill(6), getattr(row, "name", None), None, None, None, now, now))
        sql = """
        INSERT INTO stock_master(symbol, name, market, industry, list_status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(symbol) DO UPDATE SET
            name=excluded.name,
            market=excluded.market,
            industry=excluded.industry,
            list_status=excluded.list_status,
            updated_at=excluded.updated_at
        """
        self.db.execute_many(sql, rows)

    def create_topic(self, name: str, description: str = "", status: str = "active") -> str:
        existing = self.db.fetch_one("SELECT id FROM topic WHERE name = ?", [name])
        if existing:
            self.db.execute("UPDATE topic SET description=?, status=?, updated_at=? WHERE id=?", [description, status, now_ts(), existing["id"]])
            return str(existing["id"])
        topic_id = new_id("topic")
        ts = now_ts()
        self.db.execute(
            "INSERT INTO topic(id, name, description, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            [topic_id, name, description, status, ts, ts],
        )
        return topic_id

    def list_topics(self) -> pd.DataFrame:
        return self.db.fetch_df("SELECT * FROM topic ORDER BY updated_at DESC, name")

    def load_symbols_file(self, file_path: Path) -> pd.DataFrame:
        path = Path(file_path)
        suffix = path.suffix.lower()
        if suffix in {".xlsx", ".xls"}:
            df = pd.read_excel(path)
        elif suffix in {".txt", ".list"}:
            lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            df = pd.DataFrame({"symbol": lines})
        else:
            df = pd.read_csv(path)
        columns = {c.lower().strip(): c for c in df.columns}
        symbol_col = columns.get("symbol") or columns.get("code") or columns.get("ts_code") or next(iter(df.columns), None)
        name_col = columns.get("name")
        if symbol_col is None:
            raise ValueError("No symbol column found.")
        result = pd.DataFrame()
        result["symbol"] = df[symbol_col].astype(str).str.extract(r"(\d{6})", expand=False).fillna(df[symbol_col].astype(str)).str.zfill(6)
        result["name"] = df[name_col] if name_col else result["symbol"]
        extra_cols = [c for c in df.columns if c not in {symbol_col, name_col}]
        if extra_cols:
            result["raw_source_data"] = df[extra_cols].fillna("").astype(str).to_dict(orient="records")
        else:
            result["raw_source_data"] = [{} for _ in range(len(result))]
        result = result.dropna(subset=["symbol"]).drop_duplicates(subset=["symbol"], keep="first")
        return result

    def import_batch_from_dataframe(
        self,
        df: pd.DataFrame,
        batch_name: str,
        source_type: str = "external_file",
        source_note: str = "",
        description: str = "",
        topic_id: Optional[str] = None,
    ) -> str:
        self.initialize()
        batch_id = new_id("batch")
        session_id = new_id("analysis")
        ts = now_ts()
        self.db.execute(
            "INSERT INTO import_batch(id, batch_name, source_type, source_note, imported_at, description, topic_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [batch_id, batch_name, source_type, source_note, ts, description, topic_id, ts, ts],
        )
        self.db.execute(
            "INSERT INTO analysis_session(id, import_batch_id, title, summary, market_context, conclusion, started_at, finished_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [session_id, batch_id, f"{batch_name} 分析", "", "", "", ts, None, ts, ts],
        )
        batch_rows = []
        stock_rows = []
        for row in df.itertuples(index=False):
            symbol = str(getattr(row, "symbol")).zfill(6)
            name = getattr(row, "name", symbol) or symbol
            item_id = new_id("batch_item")
            raw = getattr(row, "raw_source_data", {})
            raw_json = json.dumps(raw, ensure_ascii=False) if not isinstance(raw, str) else raw
            batch_rows.append((item_id, batch_id, symbol, name, raw_json, ts, ts))
            stock_rows.append((symbol, name, None, None, None, ts, ts))
        self.db.execute_many(
            "INSERT INTO import_batch_item(id, import_batch_id, symbol, name, raw_source_data, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            batch_rows,
        )
        self.db.execute_many(
            """
            INSERT INTO stock_master(symbol, name, market, industry, list_status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET
                name=excluded.name,
                market=excluded.market,
                industry=excluded.industry,
                list_status=excluded.list_status,
                updated_at=excluded.updated_at
            """,
            stock_rows,
        )
        self._add_timeline_event(
            watch_item_id=None,
            import_batch_id=batch_id,
            symbol=None,
            event_type="import_batch",
            title=f"导入批次：{batch_name}",
            summary=f"导入 {len(batch_rows)} 只股票",
            related_type="import_batch",
            related_id=batch_id,
        )
        return batch_id

    def import_batch_from_file(self, file_path: Path, batch_name: Optional[str] = None, topic_id: Optional[str] = None) -> str:
        df = self.load_symbols_file(file_path)
        final_name = batch_name or file_path.stem
        return self.import_batch_from_dataframe(df, batch_name=final_name, source_type=file_path.suffix.lower().lstrip("."), source_note=str(file_path), topic_id=topic_id)

    def list_import_batches(self) -> pd.DataFrame:
        sql = """
        SELECT
            b.id,
            b.batch_name,
            b.source_type,
            b.source_note,
            b.imported_at,
            b.description,
            t.name AS topic_name,
            COUNT(DISTINCT i.id) AS stock_count,
            SUM(CASE WHEN d.decision_status = 'rejected' THEN 1 ELSE 0 END) AS rejected_count,
            SUM(CASE WHEN d.decision_status = 'watch_normal' THEN 1 ELSE 0 END) AS watch_normal_count,
            SUM(CASE WHEN d.decision_status = 'watch_key' THEN 1 ELSE 0 END) AS watch_key_count
        FROM import_batch b
        LEFT JOIN topic t ON b.topic_id = t.id
        LEFT JOIN import_batch_item i ON i.import_batch_id = b.id
        LEFT JOIN analysis_session s ON s.import_batch_id = b.id
        LEFT JOIN analysis_decision d ON d.analysis_session_id = s.id AND d.import_batch_item_id = i.id
        GROUP BY ALL
        ORDER BY b.imported_at DESC
        """
        return self.db.fetch_df(sql)

    def list_batch_items(self, batch_id: str) -> pd.DataFrame:
        sql = """
        SELECT
            i.id,
            i.symbol,
            COALESCE(sm.name, i.name, i.symbol) AS name,
            d.decision_status,
            d.watch_level,
            tp.name AS topic_name,
            d.reason,
            d.confidence,
            d.priority_score,
            w.id AS watch_item_id,
            w.status AS watch_status,
            i.raw_source_data,
            i.created_at
        FROM import_batch_item i
        LEFT JOIN stock_master sm ON sm.symbol = i.symbol
        LEFT JOIN analysis_session s ON s.import_batch_id = i.import_batch_id
        LEFT JOIN analysis_decision d ON d.analysis_session_id = s.id AND d.import_batch_item_id = i.id
        LEFT JOIN topic tp ON tp.id = d.topic_id
        LEFT JOIN watch_item w ON w.from_analysis_decision_id = d.id
        WHERE i.import_batch_id = ?
        ORDER BY COALESCE(d.priority_score, -1) DESC, i.symbol
        """
        return self.db.fetch_df(sql, [batch_id])

    def get_analysis_session_for_batch(self, batch_id: str) -> Optional[dict]:
        return self.db.fetch_one("SELECT * FROM analysis_session WHERE import_batch_id = ? ORDER BY created_at LIMIT 1", [batch_id])

    def get_batch_item_detail(self, batch_item_id: str) -> Optional[dict]:
        sql = """
        SELECT
            i.id,
            i.import_batch_id,
            i.symbol,
            COALESCE(sm.name, i.name, i.symbol) AS name,
            d.id AS decision_id,
            d.decision_status,
            d.watch_level,
            d.reason,
            d.confidence,
            d.priority_score,
            d.topic_id,
            tp.name AS topic_name,
            w.id AS watch_item_id,
            w.status AS watch_status,
            i.raw_source_data
        FROM import_batch_item i
        LEFT JOIN stock_master sm ON sm.symbol = i.symbol
        LEFT JOIN analysis_session s ON s.import_batch_id = i.import_batch_id
        LEFT JOIN analysis_decision d ON d.analysis_session_id = s.id AND d.import_batch_item_id = i.id
        LEFT JOIN topic tp ON tp.id = d.topic_id
        LEFT JOIN watch_item w ON w.from_analysis_decision_id = d.id
        WHERE i.id = ?
        """
        return self.db.fetch_one(sql, [batch_item_id])

    def save_analysis_decision(
        self,
        batch_item_id: str,
        decision_status: str,
        reason: str = "",
        topic_id: Optional[str] = None,
        confidence: Optional[float] = None,
        priority_score: Optional[float] = None,
    ) -> str:
        detail = self.get_batch_item_detail(batch_item_id)
        if not detail:
            raise ValueError("Batch item not found")
        session = self.get_analysis_session_for_batch(str(detail["import_batch_id"]))
        if not session:
            raise ValueError("Analysis session missing")
        watch_level = None
        if decision_status == "watch_normal":
            watch_level = "normal"
        elif decision_status == "watch_key":
            watch_level = "key"
        ts = now_ts()
        decision_id = detail.get("decision_id")
        if decision_id:
            self.db.execute(
                "UPDATE analysis_decision SET decision_status=?, watch_level=?, topic_id=?, reason=?, confidence=?, priority_score=?, updated_at=? WHERE id=?",
                [decision_status, watch_level, topic_id, reason, confidence, priority_score, ts, decision_id],
            )
        else:
            decision_id = new_id("decision")
            self.db.execute(
                "INSERT INTO analysis_decision(id, analysis_session_id, import_batch_item_id, symbol, decision_status, watch_level, topic_id, reason, confidence, priority_score, tags_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [decision_id, session["id"], batch_item_id, detail["symbol"], decision_status, watch_level, topic_id, reason, confidence, priority_score, "[]", ts, ts],
            )

        if watch_level:
            self._upsert_watch_item_from_decision(
                decision_id=decision_id,
                symbol=str(detail["symbol"]),
                reason=reason,
                watch_level=watch_level,
                topic_id=topic_id,
            )
        else:
            existing_watch = self.db.fetch_one("SELECT id FROM watch_item WHERE from_analysis_decision_id = ?", [decision_id])
            if existing_watch:
                self.db.execute("UPDATE watch_item SET status='archived', updated_at=? WHERE id=?", [ts, existing_watch["id"]])

        self._add_timeline_event(
            watch_item_id=detail.get("watch_item_id"),
            import_batch_id=detail["import_batch_id"],
            symbol=detail["symbol"],
            event_type="analysis_decision",
            title=f"分析结论：{decision_status}",
            summary=reason or decision_status,
            related_type="analysis_decision",
            related_id=decision_id,
        )
        return decision_id

    def _upsert_watch_item_from_decision(self, decision_id: str, symbol: str, reason: str, watch_level: str, topic_id: Optional[str]) -> str:
        existing = self.db.fetch_one("SELECT id, added_at FROM watch_item WHERE from_analysis_decision_id = ?", [decision_id])
        ts = now_ts()
        if existing:
            watch_id = str(existing["id"])
            self.db.execute(
                "UPDATE watch_item SET added_reason=?, status='active', watch_level=?, topic_id=?, updated_at=? WHERE id=?",
                [reason, watch_level, topic_id, ts, watch_id],
            )
        else:
            watch_id = new_id("watch")
            self.db.execute(
                "INSERT INTO watch_item(id, symbol, from_analysis_decision_id, watch_name, added_at, added_reason, status, watch_level, topic_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [watch_id, symbol, decision_id, self.observe_settings.get("default_watch_name", "手工观察"), ts, reason, "active", watch_level, topic_id, ts, ts],
            )
            self._add_timeline_event(
                watch_item_id=watch_id,
                import_batch_id=None,
                symbol=symbol,
                event_type="watch_created",
                title="加入观察",
                summary=f"观察级别：{watch_level}",
                related_type="watch_item",
                related_id=watch_id,
            )
        self.refresh_watch_metrics(watch_id)
        return watch_id

    def list_watch_items(self, include_archived: bool = False, refresh_metrics: bool = False) -> pd.DataFrame:
        sql = """
        SELECT
            w.id,
            w.symbol,
            COALESCE(sm.name, w.symbol) AS name,
            w.watch_name,
            w.added_at,
            w.added_reason,
            w.status,
            w.watch_level,
            tp.name AS topic_name,
            w.base_trade_date,
            w.base_price,
            w.latest_trade_date,
            w.latest_price,
            w.pct_change_since_add,
            w.max_gain_since_add,
            w.max_drawdown_since_add,
            w.days_watched,
            (SELECT MAX(trade_date) FROM trade_record tr WHERE tr.watch_item_id = w.id) AS last_trade_at,
            (SELECT MAX(updated_at) FROM note n WHERE n.watch_item_id = w.id) AS last_note_at
        FROM watch_item w
        LEFT JOIN stock_master sm ON sm.symbol = w.symbol
        LEFT JOIN topic tp ON tp.id = w.topic_id
        """
        if not include_archived:
            sql += " WHERE w.status <> 'archived'"
        sql += " ORDER BY CASE WHEN w.watch_level='key' THEN 0 ELSE 1 END, w.added_at DESC"
        df = self.db.fetch_df(sql)
        if refresh_metrics and not df.empty:
            for watch_id in df["id"].astype(str).tolist():
                self.refresh_watch_metrics(watch_id)
            df = self.db.fetch_df(sql)
        if not df.empty:
            current_structures = []
            recent_summaries = []
            recent_atomic = []
            narrative_summaries = []
            narrative_labels = []
            narrative_candidate_summaries = []
            narrative_candidate_labels = []
            action_summaries = []
            action_labels = []
            event_statuses = []
            candidate_statuses = []
            narrative_statuses = []
            action_statuses = []
            for row in df.itertuples(index=False):
                symbol = str(getattr(row, "symbol"))
                snapshot = self.get_symbol_event_snapshot(symbol)
                narrative_snapshot = self.get_symbol_narrative_event_snapshot(symbol)
                candidate_snapshot = self.get_symbol_narrative_candidate_snapshot(symbol)
                action_snapshot = self.get_symbol_action_snapshot(symbol)
                event_statuses.append(snapshot.get("status") or "missing")
                candidate_statuses.append(candidate_snapshot.get("status") or "missing")
                narrative_statuses.append(narrative_snapshot.get("status") or "missing")
                action_statuses.append(action_snapshot.get("status") or "missing")
                current_structures.append(snapshot.get("current_structure"))
                recent_summaries.append(snapshot.get("recent_event_summary"))
                recent_atomic.append(snapshot.get("recent_atomic_summary"))
                narrative_summaries.append(narrative_snapshot.get("narrative_summary") or candidate_snapshot.get("summary"))
                narrative_labels.append(narrative_snapshot.get("top_narrative_label") or candidate_snapshot.get("top_candidate_label"))
                narrative_candidate_summaries.append(candidate_snapshot.get("summary"))
                narrative_candidate_labels.append(candidate_snapshot.get("top_candidate_label"))
                action_summaries.append(action_snapshot.get("action_summary"))
                action_labels.append(action_snapshot.get("action_label"))
            df = df.copy()
            df["current_structure"] = current_structures
            df["recent_event_summary"] = recent_summaries
            df["recent_atomic_summary"] = recent_atomic
            df["narrative_summary"] = narrative_summaries
            df["narrative_label"] = narrative_labels
            df["narrative_candidate_summary"] = narrative_candidate_summaries
            df["narrative_candidate_label"] = narrative_candidate_labels
            df["action_summary"] = action_summaries
            df["action_label"] = action_labels
            df["event_status"] = event_statuses
            df["candidate_status"] = candidate_statuses
            df["narrative_status"] = narrative_statuses
            df["action_status"] = action_statuses
        return df

    def refresh_watch_metrics(self, watch_item_id: str) -> Optional[dict]:
        watch = self.db.fetch_one("SELECT id, symbol, added_at FROM watch_item WHERE id = ?", [watch_item_id])
        if not watch:
            return None
        stats = self.market.get_price_stats_since(str(watch["symbol"]), pd.Timestamp(watch["added_at"]))
        self.db.execute(
            "UPDATE watch_item SET base_trade_date=?, base_price=?, latest_trade_date=?, latest_price=?, pct_change_since_add=?, max_gain_since_add=?, max_drawdown_since_add=?, days_watched=?, updated_at=? WHERE id=?",
            [stats.base_trade_date, stats.base_price, stats.latest_trade_date, stats.latest_price, stats.pct_change_since_add, stats.max_gain_since_add, stats.max_drawdown_since_add, stats.days_watched, now_ts(), watch_item_id],
        )
        return {
            "watch_item_id": watch_item_id,
            **stats.__dict__,
        }

    def get_watch_detail(self, watch_item_id: str) -> Optional[dict]:
        sql = """
        SELECT
            w.*,
            COALESCE(sm.name, w.symbol) AS name,
            tp.name AS topic_name
        FROM watch_item w
        LEFT JOIN stock_master sm ON sm.symbol = w.symbol
        LEFT JOIN topic tp ON tp.id = w.topic_id
        WHERE w.id = ?
        """
        detail = self.db.fetch_one(sql, [watch_item_id])
        if not detail:
            return None
        symbol = str(detail["symbol"])
        event_snapshot = self.get_symbol_event_snapshot(symbol)
        candidate_snapshot = self.get_symbol_narrative_candidate_snapshot(symbol)
        narrative_snapshot = self.get_symbol_narrative_event_snapshot(symbol)
        action_snapshot = self.get_symbol_action_snapshot(symbol)

        detail["event_status"] = event_snapshot.get("status")
        detail.update({k: v for k, v in event_snapshot.items() if k != "status"})

        detail["candidate_status"] = candidate_snapshot.get("status")
        detail.update(candidate_snapshot)
        detail["candidate_summary"] = candidate_snapshot.get("summary")
        detail["candidate_strength"] = candidate_snapshot.get("strength")
        detail["candidate_confidence"] = candidate_snapshot.get("confidence")
        detail["candidate_phase"] = candidate_snapshot.get("phase")
        detail["candidate_items"] = candidate_snapshot.get("items")

        detail["narrative_status"] = narrative_snapshot.get("status")
        detail.update({k: v for k, v in narrative_snapshot.items() if k != "status"})

        detail["action_status"] = action_snapshot.get("status")
        detail.update({k: v for k, v in action_snapshot.items() if k != "status"})
        return detail

    def list_daily_bars(self, symbol: str, limit: Optional[int] = None) -> pd.DataFrame:
        df = self.market.read_daily(symbol)
        if limit and len(df) > limit:
            return df.tail(limit).reset_index(drop=True)
        return df.reset_index(drop=True)

    def list_trades(self, watch_item_id: str) -> pd.DataFrame:
        return self.db.fetch_df("SELECT * FROM trade_record WHERE watch_item_id = ? ORDER BY trade_date DESC, created_at DESC", [watch_item_id])

    def list_notes(self, watch_item_id: str) -> pd.DataFrame:
        return self.db.fetch_df("SELECT * FROM note WHERE watch_item_id = ? ORDER BY updated_at DESC", [watch_item_id])

    def list_attachments(self, watch_item_id: str) -> pd.DataFrame:
        return self.db.fetch_df("SELECT * FROM attachment WHERE watch_item_id = ? ORDER BY created_at DESC", [watch_item_id])

    def get_watch_item_timeline(self, watch_item_id: str) -> pd.DataFrame:
        manual = self.db.fetch_df("SELECT * FROM timeline_event WHERE watch_item_id = ? ORDER BY event_time DESC, created_at DESC", [watch_item_id])
        watch = self.get_watch_detail(watch_item_id)
        if not watch:
            return manual
        events = self.list_symbol_events(str(watch["symbol"]), event_levels=["structural"], limit=50)
        rows = []
        ts = now_ts()
        if events is not None and not events.empty:
            for row in events.itertuples(index=False):
                label = EVENT_LABELS.get(str(getattr(row, "event_type")), str(getattr(row, "event_type")))
                rows.append({
                    "id": f"evt_{getattr(row, 'id')}",
                    "watch_item_id": watch_item_id,
                    "import_batch_id": None,
                    "symbol": watch["symbol"],
                    "event_time": getattr(row, "event_date"),
                    "event_type": f"kline_{getattr(row, 'event_type')}",
                    "title": f"结构事件：{label}",
                    "summary": getattr(row, "summary"),
                    "related_type": "kline_event",
                    "related_id": getattr(row, "id"),
                    "extra_json": getattr(row, "features_json"),
                    "created_at": ts,
                    "updated_at": ts,
                })
        narratives = self._load_symbol_narrative_events_df(str(watch["symbol"]), limit=20)
        if narratives is not None and not narratives.empty:
            for row in narratives.itertuples(index=False):
                label = NARRATIVE_EVENT_LABELS.get(str(getattr(row, "narrative_event_type") or ""), str(getattr(row, "narrative_event_type") or ""))
                rows.append({
                    "id": f"nrevt_{getattr(row, 'id')}",
                    "watch_item_id": watch_item_id,
                    "import_batch_id": None,
                    "symbol": watch["symbol"],
                    "event_time": getattr(row, "event_date"),
                    "event_type": f"narrative_{getattr(row, 'narrative_event_type')}",
                    "title": f"叙事事件：{label}",
                    "summary": getattr(row, "summary"),
                    "related_type": "narrative_event",
                    "related_id": getattr(row, "id"),
                    "extra_json": getattr(row, "llm_commentary"),
                    "created_at": ts,
                    "updated_at": ts,
                })
        actions_df = self._load_symbol_action_recommendations_df(str(watch["symbol"]), limit=20)
        if actions_df is not None and not actions_df.empty:
            for row in actions_df.itertuples(index=False):
                label = ACTION_LABELS.get(str(getattr(row, "action") or ""), str(getattr(row, "action") or ""))
                rows.append({
                    "id": f"act_{getattr(row, 'id')}",
                    "watch_item_id": watch_item_id,
                    "import_batch_id": None,
                    "symbol": watch["symbol"],
                    "event_time": getattr(row, "event_date"),
                    "event_type": f"action_{getattr(row, 'action')}",
                    "title": f"操作建议：{label}",
                    "summary": getattr(row, "summary"),
                    "related_type": "action_recommendation",
                    "related_id": getattr(row, "id"),
                    "extra_json": getattr(row, "title"),
                    "created_at": ts,
                    "updated_at": ts,
                })
        event_df = pd.DataFrame(rows)
        if manual is None or manual.empty:
            if event_df.empty:
                return manual
            return event_df.sort_values(["event_time", "created_at"], ascending=[False, False]).reset_index(drop=True)
        if event_df.empty:
            return manual.sort_values(["event_time", "created_at"], ascending=[False, False]).reset_index(drop=True)
        combined = pd.concat([manual, event_df], ignore_index=True, sort=False)
        combined["event_time"] = pd.to_datetime(combined["event_time"], errors="coerce")
        combined["created_at"] = pd.to_datetime(combined["created_at"], errors="coerce")
        return combined.sort_values(["event_time", "created_at"], ascending=[False, False]).reset_index(drop=True)

    def list_global_timeline(self, limit: int = 500) -> pd.DataFrame:
        return self.db.fetch_df("SELECT * FROM timeline_event ORDER BY event_time DESC, created_at DESC LIMIT ?", [limit])



    def archive_watch_item(self, watch_item_id: str, archive_reason: str = "手工移出观察池") -> None:
        watch = self.get_watch_detail(watch_item_id)
        if not watch:
            raise ValueError("watch item not found")
        ts = now_ts()
        self.db.execute("UPDATE watch_item SET status='archived', updated_at=? WHERE id=?", [ts, watch_item_id])
        self._add_timeline_event(
            watch_item_id=watch_item_id,
            import_batch_id=None,
            symbol=watch["symbol"],
            event_type="watch_archived",
            title="移出观察池",
            summary=archive_reason,
            related_type="watch_item",
            related_id=watch_item_id,
        )

    def restore_watch_item(self, watch_item_id: str, reason: str = "恢复观察") -> None:
        watch = self.get_watch_detail(watch_item_id)
        if not watch:
            raise ValueError("watch item not found")
        ts = now_ts()
        self.db.execute("UPDATE watch_item SET status='active', updated_at=? WHERE id=?", [ts, watch_item_id])
        self._add_timeline_event(
            watch_item_id=watch_item_id,
            import_batch_id=None,
            symbol=watch["symbol"],
            event_type="watch_restored",
            title="恢复观察",
            summary=reason,
            related_type="watch_item",
            related_id=watch_item_id,
        )

    def delete_watch_item(self, watch_item_id: str, remove_files: bool = True) -> None:
        watch = self.get_watch_detail(watch_item_id)
        if not watch:
            raise ValueError("watch item not found")
        attachments = self.list_attachments(watch_item_id)
        if remove_files and attachments is not None and not attachments.empty:
            for _, row in attachments.iterrows():
                try:
                    path = Path(str(row.get("file_path", "")))
                    if path.exists() and path.is_file():
                        path.unlink()
                except Exception:
                    pass
        target_dir = self.attachments_dir / str(watch_item_id)
        if remove_files and target_dir.exists() and target_dir.is_dir():
            shutil.rmtree(target_dir, ignore_errors=True)
        self.db.execute("DELETE FROM attachment WHERE watch_item_id = ?", [watch_item_id])
        self.db.execute("DELETE FROM note WHERE watch_item_id = ?", [watch_item_id])
        self.db.execute("DELETE FROM trade_record WHERE watch_item_id = ?", [watch_item_id])
        self.db.execute("DELETE FROM timeline_event WHERE watch_item_id = ?", [watch_item_id])
        self.db.execute("DELETE FROM watch_item WHERE id = ?", [watch_item_id])

    def get_watch_pool_stats(self, include_archived: bool = False, refresh_metrics: bool = False) -> dict:
        df = self.list_watch_items(include_archived=include_archived, refresh_metrics=refresh_metrics)
        result = {
            "total": 0,
            "active": 0,
            "archived": 0,
            "key_count": 0,
            "normal_count": 0,
            "avg_pct": None,
            "median_pct": None,
            "best_symbol": None,
            "best_name": None,
            "best_pct": None,
            "worst_symbol": None,
            "worst_name": None,
            "worst_pct": None,
            "best_max_gain_symbol": None,
            "best_max_gain_name": None,
            "best_max_gain": None,
            "worst_drawdown_symbol": None,
            "worst_drawdown_name": None,
            "worst_drawdown": None,
            "topic_summary": pd.DataFrame(),
            "level_summary": pd.DataFrame(),
            "leaders": pd.DataFrame(),
            "max_gain_leaders": pd.DataFrame(),
            "drawdown_leaders": pd.DataFrame(),
            "df": df,
        }
        if df is None or df.empty:
            return result

        num_cols = ["pct_change_since_add", "max_gain_since_add", "max_drawdown_since_add", "days_watched"]
        for col in num_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        result["total"] = int(len(df))
        if "status" in df.columns:
            result["active"] = int((df["status"].astype(str) != "archived").sum())
            result["archived"] = int((df["status"].astype(str) == "archived").sum())
        result["key_count"] = int((df.get("watch_level", pd.Series(dtype=str)).astype(str) == "key").sum())
        result["normal_count"] = int((df.get("watch_level", pd.Series(dtype=str)).astype(str) == "normal").sum())

        pct_series = df["pct_change_since_add"].dropna() if "pct_change_since_add" in df.columns else pd.Series(dtype=float)
        if not pct_series.empty:
            result["avg_pct"] = float(pct_series.mean())
            result["median_pct"] = float(pct_series.median())
            best_row = df.loc[pct_series.idxmax()]
            worst_row = df.loc[pct_series.idxmin()]
            result["best_symbol"] = str(best_row.get("symbol", ""))
            result["best_name"] = str(best_row.get("name", ""))
            result["best_pct"] = float(best_row.get("pct_change_since_add"))
            result["worst_symbol"] = str(worst_row.get("symbol", ""))
            result["worst_name"] = str(worst_row.get("name", ""))
            result["worst_pct"] = float(worst_row.get("pct_change_since_add"))
            result["leaders"] = df.sort_values("pct_change_since_add", ascending=False).head(10).copy()

        gain_series = df["max_gain_since_add"].dropna() if "max_gain_since_add" in df.columns else pd.Series(dtype=float)
        if not gain_series.empty:
            gain_row = df.loc[gain_series.idxmax()]
            result["best_max_gain_symbol"] = str(gain_row.get("symbol", ""))
            result["best_max_gain_name"] = str(gain_row.get("name", ""))
            result["best_max_gain"] = float(gain_row.get("max_gain_since_add"))
            result["max_gain_leaders"] = df.sort_values("max_gain_since_add", ascending=False).head(10).copy()

        draw_series = df["max_drawdown_since_add"].dropna() if "max_drawdown_since_add" in df.columns else pd.Series(dtype=float)
        if not draw_series.empty:
            dd_row = df.loc[draw_series.idxmin()]
            result["worst_drawdown_symbol"] = str(dd_row.get("symbol", ""))
            result["worst_drawdown_name"] = str(dd_row.get("name", ""))
            result["worst_drawdown"] = float(dd_row.get("max_drawdown_since_add"))
            result["drawdown_leaders"] = df.sort_values("max_drawdown_since_add", ascending=True).head(10).copy()

        if "watch_level" in df.columns:
            level = df.copy()
            level["watch_level"] = level["watch_level"].fillna("unknown")
            level_summary = level.groupby("watch_level", dropna=False).agg(
                count=("id", "count"),
                avg_pct=("pct_change_since_add", "mean"),
                avg_max_gain=("max_gain_since_add", "mean"),
                avg_drawdown=("max_drawdown_since_add", "mean"),
            ).reset_index()
            result["level_summary"] = level_summary

        topic_col = "topic_name" if "topic_name" in df.columns else None
        if topic_col:
            topic = df.copy()
            topic[topic_col] = topic[topic_col].replace("", pd.NA).fillna("未分类")
            topic_summary = topic.groupby(topic_col, dropna=False).agg(
                count=("id", "count"),
                avg_pct=("pct_change_since_add", "mean"),
                best_pct=("pct_change_since_add", "max"),
                avg_drawdown=("max_drawdown_since_add", "mean"),
            ).reset_index().sort_values(["count", "avg_pct"], ascending=[False, False])
            result["topic_summary"] = topic_summary

        return result

    def build_watch_pool_report(self, include_archived: bool = False, refresh_metrics: bool = False) -> str:
        stats = self.get_watch_pool_stats(include_archived=include_archived, refresh_metrics=refresh_metrics)
        df = stats.get("df", pd.DataFrame())

        def fmt_pct(v):
            if v is None or (isinstance(v, float) and pd.isna(v)):
                return "-"
            return f"{float(v):.2f}%"

        def fmt_num(v):
            if v is None or (isinstance(v, float) and pd.isna(v)):
                return "-"
            return f"{float(v):.2f}"

        def append_table(lines: list[str], title: str, frame: pd.DataFrame, cols: list[str]) -> None:
            lines.append("")
            lines.append(title)
            if frame is None or frame.empty:
                lines.append("  无")
                return
            subset = frame.loc[:, [c for c in cols if c in frame.columns]].copy()
            for col in subset.columns:
                if col in {"avg_pct", "best_pct", "avg_drawdown", "pct_change_since_add", "max_gain_since_add", "max_drawdown_since_add"}:
                    subset[col] = subset[col].map(fmt_pct)
                elif col in {"avg_max_gain"}:
                    subset[col] = subset[col].map(fmt_pct)
            lines.append(subset.to_string(index=False))

        lines: list[str] = []
        lines.append("观察池统计报告")
        lines.append(f"生成时间：{now_ts().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"统计范围：{'包含归档' if include_archived else '仅活动观察池'}")
        lines.append("")
        lines.append("一、总体概览")
        lines.append(f"  总数：{stats['total']}")
        lines.append(f"  活动：{stats['active']}")
        lines.append(f"  归档：{stats['archived']}")
        lines.append(f"  重点观察：{stats['key_count']}")
        lines.append(f"  普通观察：{stats['normal_count']}")
        lines.append(f"  平均涨跌幅：{fmt_pct(stats['avg_pct'])}")
        lines.append(f"  中位数涨跌幅：{fmt_pct(stats['median_pct'])}")
        if stats['best_symbol']:
            lines.append(f"  当前涨幅最高：{stats['best_symbol']} {stats['best_name']} {fmt_pct(stats['best_pct'])}")
        if stats['worst_symbol']:
            lines.append(f"  当前涨幅最低：{stats['worst_symbol']} {stats['worst_name']} {fmt_pct(stats['worst_pct'])}")
        if stats['best_max_gain_symbol']:
            lines.append(f"  观察后最高冲高：{stats['best_max_gain_symbol']} {stats['best_max_gain_name']} {fmt_pct(stats['best_max_gain'])}")
        if stats['worst_drawdown_symbol']:
            lines.append(f"  最大回撤最差：{stats['worst_drawdown_symbol']} {stats['worst_drawdown_name']} {fmt_pct(stats['worst_drawdown'])}")

        append_table(lines, "二、按观察级别汇总", stats.get("level_summary", pd.DataFrame()), ["watch_level", "count", "avg_pct", "avg_max_gain", "avg_drawdown"])
        append_table(lines, "三、按专题汇总", stats.get("topic_summary", pd.DataFrame()), ["topic_name", "count", "avg_pct", "best_pct", "avg_drawdown"])
        append_table(lines, "四、当前涨幅前十", stats.get("leaders", pd.DataFrame()), ["symbol", "name", "watch_level", "topic_name", "pct_change_since_add", "max_gain_since_add", "max_drawdown_since_add", "days_watched"])
        append_table(lines, "五、观察后最高涨幅前十", stats.get("max_gain_leaders", pd.DataFrame()), ["symbol", "name", "watch_level", "topic_name", "max_gain_since_add", "pct_change_since_add", "days_watched"])
        structure_summary = pd.DataFrame()
        df_stats = stats.get("df", pd.DataFrame())
        if df_stats is not None and not df_stats.empty and "current_structure" in df_stats.columns:
            structure_summary = df_stats.copy()
            structure_summary["current_structure"] = structure_summary["current_structure"].replace("", pd.NA).fillna("未识别")
            structure_summary = structure_summary.groupby("current_structure", dropna=False).agg(count=("id", "count"), avg_pct=("pct_change_since_add", "mean")).reset_index().sort_values(["count", "avg_pct"], ascending=[False, False])
        append_table(lines, "六、当前结构分布", structure_summary, ["current_structure", "count", "avg_pct"])
        append_table(lines, "七、最大回撤最差前十", stats.get("drawdown_leaders", pd.DataFrame()), ["symbol", "name", "watch_level", "topic_name", "max_drawdown_since_add", "pct_change_since_add", "days_watched", "current_structure"])

        return "\n".join(lines)
    def record_trade(self, watch_item_id: str, trade_type: str, trade_date: datetime | pd.Timestamp, price: float, quantity: float, fee: float = 0.0, note: str = "") -> str:
        watch = self.get_watch_detail(watch_item_id)
        if not watch:
            raise ValueError("watch item not found")
        ts = now_ts()
        amount = float(price) * float(quantity)
        trade_id = new_id("trade")
        self.db.execute(
            "INSERT INTO trade_record(id, watch_item_id, symbol, trade_type, trade_date, price, quantity, amount, fee, note, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [trade_id, watch_item_id, watch["symbol"], trade_type, pd.Timestamp(trade_date), price, quantity, amount, fee, note, ts, ts],
        )
        self._add_timeline_event(
            watch_item_id=watch_item_id,
            import_batch_id=None,
            symbol=watch["symbol"],
            event_type="trade_record",
            title=f"{trade_type.upper()} {quantity:g}@{price:g}",
            summary=note,
            related_type="trade_record",
            related_id=trade_id,
            event_time=pd.Timestamp(trade_date),
        )
        return trade_id

    def add_note(self, watch_item_id: str, note_type: str, title: str, content: str) -> str:
        watch = self.get_watch_detail(watch_item_id)
        if not watch:
            raise ValueError("watch item not found")
        note_id = new_id("note")
        ts = now_ts()
        self.db.execute(
            "INSERT INTO note(id, watch_item_id, symbol, note_type, title, content, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [note_id, watch_item_id, watch["symbol"], note_type, title, content, ts, ts],
        )
        self._add_timeline_event(
            watch_item_id=watch_item_id,
            import_batch_id=None,
            symbol=watch["symbol"],
            event_type="note",
            title=title or f"笔记：{note_type}",
            summary=content[:120],
            related_type="note",
            related_id=note_id,
        )
        return note_id

    def add_attachment(self, watch_item_id: str, source_path: Path, description: str = "") -> str:
        watch = self.get_watch_detail(watch_item_id)
        if not watch:
            raise ValueError("watch item not found")
        attachment_id = new_id("att")
        source_path = Path(source_path)
        target_dir = self.attachments_dir / str(watch_item_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / source_path.name
        shutil.copy2(source_path, target_path)
        mime_type = mimetypes.guess_type(str(target_path))[0] or "application/octet-stream"
        ts = now_ts()
        self.db.execute(
            "INSERT INTO attachment(id, watch_item_id, symbol, file_name, file_path, mime_type, description, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [attachment_id, watch_item_id, watch["symbol"], source_path.name, str(target_path), mime_type, description, ts, ts],
        )
        self._add_timeline_event(
            watch_item_id=watch_item_id,
            import_batch_id=None,
            symbol=watch["symbol"],
            event_type="attachment",
            title=f"附件：{source_path.name}",
            summary=description,
            related_type="attachment",
            related_id=attachment_id,
        )
        return attachment_id

    def _add_timeline_event(
        self,
        watch_item_id: Optional[str],
        import_batch_id: Optional[str],
        symbol: Optional[str],
        event_type: str,
        title: str,
        summary: str,
        related_type: str,
        related_id: Optional[str],
        extra_json: Optional[dict] = None,
        event_time: Optional[pd.Timestamp] = None,
    ) -> str:
        event_id = new_id("event")
        ts = now_ts()
        self.db.execute(
            "INSERT INTO timeline_event(id, watch_item_id, import_batch_id, symbol, event_time, event_type, title, summary, related_type, related_id, extra_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [event_id, watch_item_id, import_batch_id, symbol, event_time or ts, event_type, title, summary, related_type, related_id, json.dumps(extra_json or {}, ensure_ascii=False), ts, ts],
        )
        return event_id
