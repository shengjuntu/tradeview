"""Server-owned ingestion workflows and materialization for existing research APIs.

The collection store is authoritative. Legacy Parquet and shortline tables are
explicit projections, never an alternative upstream data source.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import threading

import pandas as pd

from trade_view.data.storage import (atomic_write_parquet, DAILY_BAR_COLUMNS,
                                     parquet_path_lock, ensure_compatible_daily_frames)
from trade_view.shortline.limit_up.daban import normalize_for_table


MARKET_CORE = ["stock_basic", "trade_cal", "daily", "adj_factor", "daily_basic", "stk_limit"]
SHORTLINE_CORE = ["limit_list_d", "limit_list_ths", "limit_step", "limit_cpt_list", "top_list", "top_inst"]


class CollectionOperations:
    def __init__(self, collection, limit_up_engine, data_dir: Path, observe_service=None, legacy=None):
        self.collection = collection
        self.limit_up = limit_up_engine
        self.data_dir = Path(data_dir)
        self.observe_service = observe_service
        self.legacy = legacy
        self._projection_lock = threading.RLock()

    def materialize(self, dataset: str, params: dict[str, Any]) -> dict[str, Any]:
        """Project *only* committed source data into the existing application."""
        params = self.collection.validate(dataset, params)
        filters = {k: v for k, v in params.items() if k in {"ts_code", "trade_date", "start_date", "end_date"}}
        with self._projection_lock:
            if dataset == "stock_basic":
                frame = self.collection.export_frame(dataset)
                if frame.empty:
                    return {"status": "skipped", "reason": "no committed rows"}
                frame["symbol"] = frame["ts_code"].str.split(".").str[0].str.zfill(6)
                atomic_write_parquet(frame, self.data_dir / "stock_list_tushare.parquet")
                if self.observe_service is not None:
                    self.observe_service.sync_stock_master_from_local_list()
                return {"status": "success", "rows": len(frame)}
            if dataset in {"daily", "daily_basic"}:
                return self._daily_projection(filters)
            if dataset in SHORTLINE_CORE:
                frame = self.collection.export_frame(dataset, **filters)
                if frame.empty:
                    return {"status": "skipped", "reason": "no committed rows; existing projection retained"}
                days = sorted(frame["trade_date"].astype(str).unique())
                written = 0
                for day in days:
                    # Always read the complete stored day, not a single-symbol
                    # subset which would erase the other members of that day.
                    day_frame = self.collection.export_frame(dataset, trade_date=day, **{k: params[k] for k in ("ts_code", "limit_type", "market") if params.get(k)})
                    normalized = normalize_for_table(dataset, day_frame)
                    table = self.limit_up._table_for_api(dataset)
                    narrow = {k: params[k] for k in ("ts_code", "limit_type", "market") if params.get(k)}
                    if narrow:
                        self.limit_up.repo.upsert_daban_scope(table, normalized, day, **narrow)
                    else:
                        self.limit_up.repo.upsert_daban_table(table, normalized, day)
                    written += len(normalized)
                return {"status": "success", "rows": written, "days": len(days)}
            return {"status": "success", "rows": 0, "storage": "collection; no legacy projection required"}

    def _daily_projection(self, filters: dict[str, Any]) -> dict[str, Any]:
        touched = self.collection.export_frame("daily", **filters)
        if touched.empty:
            return {"status": "skipped", "reason": "no committed daily rows"}
        basics = self.collection.export_frame("stock_basic")
        names = dict(zip(basics.get("ts_code", []), basics.get("name", [])))
        rows = 0
        for ts_code in sorted(touched["ts_code"].unique()):
            frame = self.collection.export_frame("daily", ts_code=ts_code).copy()
            basic = self.collection.export_frame("daily_basic", ts_code=ts_code)
            if not basic.empty:
                cols = [c for c in ("ts_code", "trade_date", "turnover_rate", "circ_mv") if c in basic]
                frame = frame.drop(columns=["turnover_rate", "circ_mv"], errors="ignore").merge(basic[cols], on=["ts_code", "trade_date"], how="left")
            symbol = str(ts_code).split(".")[0]
            frame["symbol"] = symbol
            frame["name"] = names.get(ts_code, symbol)
            frame["trade_date"] = pd.to_datetime(frame["trade_date"].astype(str))
            frame["volume"] = pd.to_numeric(frame.get("volume_shares", frame["vol"] * 100), errors="coerce")
            frame["amount"] = pd.to_numeric(frame.get("amount_cny", frame["amount"] * 1000), errors="coerce")
            frame["source"] = "tushare"
            frame["provider"] = "tushare"
            frame["price_unit"] = "CNY"
            frame["bar_schema_version"] = "2"
            frame["adjustment"] = "unadjusted"
            frame["volume_unit"] = "shares"
            frame["amount_unit"] = "CNY"
            frame["updated_at"] = pd.Timestamp.now().tz_localize(None)
            for col in DAILY_BAR_COLUMNS:
                if col not in frame:
                    frame[col] = pd.NA
            # Merge with an existing compatible Tushare history; never replace
            # a different provider/adjustment silently or lose older dates.
            path = self.data_dir / "daily" / f"{symbol}.parquet"
            with parquet_path_lock(path):
                if path.exists():
                    old = pd.read_parquet(path)
                    try:
                        ensure_compatible_daily_frames(old, frame)
                    except ValueError:
                        if self.legacy is None:
                            raise
                        from trade_view.server.incremental_operations import adopted_daily_frame
                        old = adopted_daily_frame(self.legacy, path, old)
                        ensure_compatible_daily_frames(old, frame)
                    old["trade_date"] = pd.to_datetime(old["trade_date"])
                    # Remove replaced dates first; avoids pandas dtype warnings
                    # and keeps older untouched history exactly once.
                    old = old[~old["trade_date"].isin(frame["trade_date"])]
                    if not old.empty:
                        frame = pd.concat([old, frame[DAILY_BAR_COLUMNS]], ignore_index=True)
                frame = frame.sort_values("trade_date").drop_duplicates("trade_date", keep="last")
                atomic_write_parquet(frame[DAILY_BAR_COLUMNS], path)
            rows += len(frame)
        return {"status": "success", "rows": rows, "symbols": touched["ts_code"].nunique()}

    def sync(self, jm, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        dataset = payload["dataset"]
        params = self.collection.validate(dataset, payload.get("params") or {})
        jm.check_cancelled(job_id)
        def progress(*args, **kwargs):
            jm.check_cancelled(job_id)
            jm.set_progress(job_id, 0, current_item=dataset, message=str(args[0] if args else kwargs)[:1000])
        result = self.collection.sync(dataset, params, progress_callback=progress)
        jm.check_cancelled(job_id)
        # Failed partitions leave previous committed records intact. Exporting
        # them as today's successful work would conceal that failure.
        if result.get("status") == "success":
            result["projection"] = self.materialize(dataset, params)
        else:
            result["projection"] = {"status": "skipped", "reason": "collection not fully successful"}
        for seq, item in enumerate(result.get("items") or [], 1):
            jm.record_item(job_id, seq, str(item.get("partition") or item.get("dataset") or dataset), item.get("status", "success"), rows=int(item.get("rows") or 0), message=item.get("message"), detail=item)
        jm.set_progress(job_id, 1, total=1, current_item=dataset, message=result.get("status", "success"))
        return result

    def materialize_job(self, jm, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        jm.check_cancelled(job_id)
        dataset = payload["dataset"]
        result = self.materialize(dataset, payload.get("params") or {})
        jm.set_progress(job_id, 1, total=1, current_item=dataset, message="projection complete")
        return {"status": "success", "dataset": dataset, "projection": result}

    def pipeline(self, jm, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        profile = payload.get("profile", "market_core")
        datasets = MARKET_CORE + (SHORTLINE_CORE if profile == "market_shortline" else [])
        start, end = payload["start_date"], payload["end_date"]
        steps = []
        for seq, dataset in enumerate(datasets, 1):
            jm.check_cancelled(job_id)
            jm.set_progress(job_id, seq - 1, total=len(datasets), current_item=dataset, message=f"采集 {dataset}")
            params = {"list_status": payload.get("list_status", "L")} if dataset == "stock_basic" else {"start_date": start, "end_date": end}
            if payload.get("ts_code") and dataset not in {"stock_basic", "trade_cal", "limit_cpt_list"}:
                params["ts_code"] = payload["ts_code"]
            def progress(*args, **kwargs):
                jm.check_cancelled(job_id)
                jm.set_progress(job_id, seq - 1, total=len(datasets), current_item=dataset, message=str(args[0] if args else kwargs)[:1000])
            result = self.collection.sync(dataset, params, progress_callback=progress)
            jm.check_cancelled(job_id)
            if result.get("status") == "success":
                try:
                    result["projection"] = self.materialize(dataset, params)
                except Exception as exc:
                    result = {**result, "status": "failed", "projection_error": str(exc)}
            steps.append({"dataset": dataset, **result})
            jm.record_item(job_id, seq, dataset, result.get("status", "failed"), rows=int(result.get("rows") or result.get("rows_total") or 0), message=result.get("status"), detail=result)
            if result.get("status") != "success":
                # Required data never proceeds to derived research with an
                # incomplete upstream. Retry is an explicit new job.
                return {"status": "partial" if any(s.get("status") == "success" for s in steps) else "failed", "profile": profile, "steps": steps, "stopped_at": dataset}
            jm.set_progress(job_id, seq, total=len(datasets), success_count=seq, message=f"完成 {dataset}")
        return {"status": "success", "profile": profile, "steps": steps, "research": "Use existing canonical/research jobs after checking coverage; this workflow collects and materializes only."}
