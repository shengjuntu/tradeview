from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from trade_view.stocklang.adapters.market_data import LocalParquetBarStore
from trade_view.stocklang.config import ProjectPaths
from trade_view.stocklang.db import DuckDBRepository
from trade_view.stocklang.features import CORE_FEATURE_COLUMNS, compute_features
from trade_view.stocklang.segments import build_segments
from trade_view.stocklang.strategies import default_registry

try:
    from trade_view.fundamentals.services import FundamentalsEngine
except Exception:  # pragma: no cover
    FundamentalsEngine = None

try:
    from trade_view.knowledge.services import KnowledgeEngine
except Exception:  # pragma: no cover
    KnowledgeEngine = None

try:
    from tqdm import tqdm
except Exception:  # pragma: no cover
    tqdm = None


SEGMENT_COLUMNS = [
    "symbol","segment_id","start_date","end_date","bars","start_price","end_price","high_price","low_price",
    "pct_change","annualized_slope","r2","volatility","efficiency_ratio","max_drawdown",
    "segment_type","segment_strength","breakout_flag","breakdown_flag","pullback_flag","reversal_flag","base_flag",
    "prev_segment_type","next_segment_type","segment_tags_json","segment_summary","segment_version"
]
SIGNAL_COLUMNS = [
    "symbol","trade_date","strategy_name","matched","score","satisfied_json","failed_json","key_values_json","explanation","signal_version"
]
PROFILE_COLUMNS = [
    "symbol","trade_date","profile_version","summary_text","summary_short","tags_json","query_facets_json"
]


class StockLanguageEngine:
    def __init__(self, data_dir: str | Path) -> None:
        self.paths = ProjectPaths(Path(data_dir))
        self.paths.ensure()
        self.store = LocalParquetBarStore(self.paths.daily_dir)
        self.repo = DuckDBRepository(self.paths.duckdb_path)
        self.registry = default_registry()
        self._fundamentals_engine = None
        self._knowledge_engine = None


    @property
    def fundamentals_engine(self):
        if FundamentalsEngine is None:
            return None
        if self._fundamentals_engine is None:
            try:
                self._fundamentals_engine = FundamentalsEngine(self.paths.data_dir)
            except Exception:
                self._fundamentals_engine = False
        return None if self._fundamentals_engine is False else self._fundamentals_engine

    @property
    def knowledge_engine(self):
        if KnowledgeEngine is None:
            return None
        if self._knowledge_engine is None:
            try:
                self._knowledge_engine = KnowledgeEngine(self.paths.data_dir)
            except Exception:
                self._knowledge_engine = False
        return None if self._knowledge_engine is False else self._knowledge_engine

    @staticmethod
    def _resolve_workers(workers: int | None) -> int:
        if workers is None or workers <= 0:
            return max(1, min(8, (os.cpu_count() or 4)))
        return max(1, workers)

    def _run_symbol_jobs(
        self,
        symbols: list[str],
        job_fn: Callable[[str], pd.DataFrame | None],
        *,
        workers: int | None = None,
        show_progress: bool = True,
        progress_desc: str = "processing",
    ) -> list[pd.DataFrame]:
        symbols = [str(s).zfill(6) for s in symbols]
        workers = self._resolve_workers(workers)
        if not symbols:
            return []

        results: list[pd.DataFrame] = []
        completed = 0
        pbar = None
        if show_progress and tqdm is not None:
            pbar = tqdm(total=len(symbols), desc=progress_desc, unit="stock")

        def _update_progress(symbol: str, ok: bool) -> None:
            nonlocal completed
            completed += 1
            if pbar is not None:
                pbar.set_postfix({"last": symbol, "ok": int(ok)})
                pbar.update(1)
            elif show_progress:
                print(f"[{progress_desc}] done={completed}/{len(symbols)} last={symbol} ok={ok}", flush=True)

        if workers == 1:
            for symbol in symbols:
                try:
                    df = job_fn(symbol)
                    if df is not None and not df.empty:
                        results.append(df)
                    _update_progress(symbol, True)
                except Exception:
                    _update_progress(symbol, False)
                    raise
        else:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futures = {ex.submit(job_fn, symbol): symbol for symbol in symbols}
                for fut in as_completed(futures):
                    symbol = futures[fut]
                    try:
                        df = fut.result()
                        if df is not None and not df.empty:
                            results.append(df)
                        _update_progress(symbol, True)
                    except Exception:
                        _update_progress(symbol, False)
                        raise

        if pbar is not None:
            pbar.close()
        return results

    def _write_symbol_scoped_table(self, table_name: str, result: pd.DataFrame, symbols: list[str] | None, empty_columns: list[str]) -> pd.DataFrame:
        if symbols:
            self.repo.replace_symbols(table_name, result if result is not None else pd.DataFrame(columns=empty_columns), symbols)
        else:
            self.repo.replace_table(table_name, result if result is not None else pd.DataFrame(columns=empty_columns))
        return result if result is not None else pd.DataFrame(columns=empty_columns)

    # ----------------------------- build steps -----------------------------
    def build_feature_snapshot(
        self,
        symbols: list[str] | None = None,
        min_history: int = 80,
        *,
        workers: int | None = None,
        show_progress: bool = True,
    ) -> pd.DataFrame:
        symbols = [s.zfill(6) for s in (symbols or self.store.list_symbols())]

        def _job(symbol: str) -> pd.DataFrame | None:
            df = self.store.load_bars(symbol)
            if len(df) < min_history:
                return None
            feat = compute_features(df)
            return feat.tail(1)

        frames = self._run_symbol_jobs(
            symbols,
            _job,
            workers=workers,
            show_progress=show_progress,
            progress_desc="build-features",
        )
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=CORE_FEATURE_COLUMNS)
        return self._write_symbol_scoped_table("daily_feature_snapshot", result, symbols if symbols else None, CORE_FEATURE_COLUMNS)

    def build_segments(
        self,
        symbols: list[str] | None = None,
        min_history: int = 80,
        *,
        workers: int | None = None,
        show_progress: bool = True,
    ) -> pd.DataFrame:
        symbols = [s.zfill(6) for s in (symbols or self.store.list_symbols())]

        def _job(symbol: str) -> pd.DataFrame | None:
            df = self.store.load_bars(symbol)
            if len(df) < min_history:
                return None
            seg = build_segments(df)
            return None if seg.empty else seg

        frames = self._run_symbol_jobs(
            symbols,
            _job,
            workers=workers,
            show_progress=show_progress,
            progress_desc="build-segments",
        )
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=SEGMENT_COLUMNS)
        return self._write_symbol_scoped_table("price_segment", result, symbols if symbols else None, SEGMENT_COLUMNS)

    def build_strategy_signals(self, symbols: list[str] | None = None, as_of_date: str | None = None) -> pd.DataFrame:
        snap = self._latest_snapshot_df(as_of_date=as_of_date)
        scoped_symbols = [s.zfill(6) for s in symbols] if symbols else None
        if scoped_symbols:
            snap = snap[snap["symbol"].astype(str).isin(scoped_symbols)]
        rows: list[dict[str, Any]] = []
        seg = self.repo.query_df("SELECT * FROM price_segment")
        for _, row in snap.iterrows():
            bars = self.store.load_bars(row["symbol"])
            segs = seg[seg["symbol"] == row["symbol"]].sort_values("end_date").tail(6).to_dict(orient="records")
            snapshot = row.to_dict()
            for name, strategy in self.registry.items():
                ev = strategy.evaluate(bars, snapshot, segs, context={})
                rows.append({
                    "symbol": row["symbol"],
                    "trade_date": row["trade_date"],
                    "strategy_name": name,
                    "matched": ev.matched,
                    "score": ev.score,
                    "satisfied_json": json.dumps(ev.satisfied, ensure_ascii=False),
                    "failed_json": json.dumps(ev.failed, ensure_ascii=False),
                    "key_values_json": json.dumps(ev.key_values, ensure_ascii=False),
                    "explanation": ev.explanation,
                    "signal_version": "v3",
                })
        result = pd.DataFrame(rows, columns=SIGNAL_COLUMNS)
        target_symbols = scoped_symbols or snap["symbol"].astype(str).tolist()
        return self._write_symbol_scoped_table("strategy_signal", result, target_symbols if scoped_symbols else None, SIGNAL_COLUMNS)

    def build_language_profiles(self, symbols: list[str] | None = None, as_of_date: str | None = None) -> pd.DataFrame:
        snap = self._latest_snapshot_df(as_of_date=as_of_date)
        scoped_symbols = [s.zfill(6) for s in symbols] if symbols else None
        if scoped_symbols:
            snap = snap[snap["symbol"].astype(str).isin(scoped_symbols)]
        rows = []
        for _, row in snap.iterrows():
            rows.append({
                "symbol": row["symbol"],
                "trade_date": row["trade_date"],
                "profile_version": "v3",
                "summary_text": row["llm_summary_long"],
                "summary_short": row["llm_summary_short"],
                "tags_json": row["llm_tags_json"],
                "query_facets_json": json.dumps({
                    "trend": row["trend_state_short"],
                    "position": row["position_state"],
                    "risk": row["risk_state"],
                }, ensure_ascii=False),
            })
        result = pd.DataFrame(rows, columns=PROFILE_COLUMNS)
        target_symbols = scoped_symbols or snap["symbol"].astype(str).tolist()
        return self._write_symbol_scoped_table("language_profile_history", result, target_symbols if scoped_symbols else None, PROFILE_COLUMNS)

    def export_schema(self) -> None:
        self.repo.export_catalog(self.paths.schema_dir)

    # ------------------------------ queries -------------------------------
    def _latest_snapshot_df(self, as_of_date: str | None = None) -> pd.DataFrame:
        if as_of_date:
            return self.repo.query_df(
                "SELECT * FROM daily_feature_snapshot WHERE trade_date <= ? QUALIFY ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC)=1",
                [as_of_date],
            )
        return self.repo.query_df(
            "SELECT * FROM daily_feature_snapshot QUALIFY ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY trade_date DESC)=1"
        )

    def parse_query(self, text: str) -> dict[str, Any]:
        q = {"trend": None, "position": None, "sort_by": [], "limit": 30}
        if any(k in text for k in ["稳步上升", "上涨", "走强"]):
            q["trend"] = "steady_up"
            q["sort_by"].append("steady_up_score")
        if any(k in text for k in ["下降", "下跌", "走弱"]):
            q["trend"] = "steady_down"
            q["sort_by"].append("steady_down_score")
        if any(k in text for k in ["低位", "底部"]):
            q["position"] = "low"
            q["sort_by"].append("low_position_score")
        if any(k in text for k in ["高位"]):
            q["position"] = "high"
            q["sort_by"].append("high_position_score")
        if any(k in text for k in ["转强", "企稳"]):
            q["trend"] = "bottoming"
            q["sort_by"].insert(0, "bottoming_score")
        if any(k in text for k in ["突破"]):
            q["trend"] = "breakout"
            q["sort_by"].insert(0, "breakout_score")
        if not q["sort_by"]:
            q["sort_by"] = ["trend_quality_score"]
        return q

    def search_stocks_by_language(self, text: str, as_of_date: str | None = None, limit: int = 30) -> pd.DataFrame:
        dsl = self.parse_query(text)
        snap = self._latest_snapshot_df(as_of_date=as_of_date)
        if dsl["trend"] == "steady_up":
            snap = snap[(snap["ret_20"] > 0) & (snap["slope_pct_20"] > 0) & (snap["ma_stack_score"] >= 2)]
        elif dsl["trend"] == "steady_down":
            snap = snap[(snap["ret_20"] < 0) & (snap["slope_pct_20"] < 0)]
        elif dsl["trend"] == "bottoming":
            snap = snap[(snap["range_pos_120"] < 0.4) & (snap["ret_10"] > 0) & (snap["slope_pct_10"] > 0)]
        elif dsl["trend"] == "breakout":
            snap = snap[snap["breakout_score"] > 0.5]
        if dsl["position"] == "low":
            snap = snap[snap["range_pos_120"] < 0.4]
        elif dsl["position"] == "high":
            snap = snap[snap["range_pos_120"] > 0.7]

        if dsl["sort_by"]:
            weight = 1.0 / len(dsl["sort_by"])
            final = sum(snap[field].fillna(0) * weight for field in dsl["sort_by"])
        else:
            final = snap["trend_quality_score"].fillna(0)
        snap = snap.assign(final_score=final)
        snap = snap.sort_values("final_score", ascending=False).head(limit).copy()
        snap["matched_reasons"] = snap.apply(self._build_match_reasons, axis=1)
        return snap[["symbol", "name", "trade_date", "final_score", "matched_reasons", "llm_summary_short"]]

    def _build_match_reasons(self, row: pd.Series) -> list[str]:
        reasons: list[str] = []
        if float(row.get("steady_up_score", 0) or 0) > 0.5:
            reasons.append("近20日稳步上升")
        if float(row.get("steady_down_score", 0) or 0) > 0.5:
            reasons.append("近20日持续下降")
        if str(row.get("position_state")) in {"LOW_120D", "MID_LOW"}:
            reasons.append("当前位置偏低")
        if str(row.get("trend_state_mid")) == "BOTTOMING":
            reasons.append("有低位转强特征")
        if float(row.get("breakout_score", 0) or 0) > 0.5:
            reasons.append("存在突破特征")
        if not reasons:
            reasons.append("综合趋势与位置得分较高")
        return reasons

    def get_stock_profile(self, symbol: str, as_of_date: str | None = None) -> dict[str, Any]:
        symbol = str(symbol).zfill(6)
        sql = "SELECT * FROM daily_feature_snapshot WHERE symbol = ?"
        params = [symbol]
        if as_of_date:
            sql += " AND trade_date <= ?"
            params.append(as_of_date)
        sql += " ORDER BY trade_date DESC LIMIT 1"
        df = self.repo.query_df(sql, params)
        if df.empty:
            raise ValueError(f"no feature snapshot for {symbol}")
        row = df.iloc[0].to_dict()
        seg = self.repo.query_df("SELECT * FROM price_segment WHERE symbol = ? ORDER BY end_date DESC LIMIT 5", [symbol])
        sig = self.repo.query_df("SELECT * FROM strategy_signal WHERE symbol = ? ORDER BY trade_date DESC, score DESC", [symbol])
        row["recent_segments"] = seg.to_dict(orient="records")
        row["strategy_signals"] = sig.head(10).to_dict(orient="records")
        f_engine = self.fundamentals_engine
        if f_engine is not None:
            try:
                row["fundamental_snapshot"] = f_engine.get_stock_snapshot(symbol, as_of_date=as_of_date)
            except Exception:
                row["fundamental_snapshot"] = None
        else:
            row["fundamental_snapshot"] = None
        k_engine = self.knowledge_engine
        if k_engine is not None:
            try:
                row["knowledge_summary"] = k_engine.summarize_stock_docs(symbol, limit=5)
            except Exception:
                row["knowledge_summary"] = None
        else:
            row["knowledge_summary"] = None
        return row

    def explain_stock(self, symbol: str, question: str, as_of_date: str | None = None) -> dict[str, Any]:
        profile = self.get_stock_profile(symbol, as_of_date=as_of_date)
        answer = str(profile.get("llm_summary_long", ""))
        matched = []
        q = question or ""
        if "状态" in q or "走势" in q:
            matched.append(f"当前短期状态是 {profile.get('trend_state_short')}，中期状态是 {profile.get('trend_state_mid')}。")
        if "低位转强" in q:
            score = float(profile.get("bottoming_score", 0) or 0)
            matched.append("属于低位转强候选。" if score > 0.5 else "暂不属于明显低位转强。")
        if "风险" in q:
            matched.append(f"当前风险状态为 {profile.get('risk_state')}。")
        if "几段" in q or "结构" in q:
            segs = profile.get("recent_segments", [])
            if segs:
                matched.append("最近几段依次为：" + " -> ".join(seg.get("segment_type", "?") for seg in segs[::-1]))
        if "策略" in q or "符合" in q:
            sigs = [s for s in profile.get("strategy_signals", []) if s.get("matched")]
            if sigs:
                matched.append("当前命中的策略有：" + ", ".join(s["strategy_name"] for s in sigs[:5]))
        funda = profile.get('fundamental_snapshot') or {}
        if funda and any(k in q for k in ["财务", "基本面", "业绩", "利润", "现金流", "负债", "应收", "存货"]):
            matched.append(str(funda.get('summary_long') or funda.get('summary_short') or '').strip())
        ksum = profile.get('knowledge_summary') or {}
        if ksum and any(k in q for k in ["公告", "研报", "新闻", "问答", "互动", "消息", "材料"]):
            if ksum.get('summary_text'):
                matched.append(ksum['summary_text'])
        if not matched and funda:
            matched.append(str(funda.get('summary_short') or ''))
        if not matched and ksum and ksum.get('summary_text'):
            matched.append(ksum['summary_text'])
        if matched:
            answer = (answer + " " + " ".join(x for x in matched if x)).strip()
        return {"symbol": str(symbol).zfill(6), "question": question, "answer": answer.strip(), "profile": profile}

    def evaluate_strategy(self, symbol: str, strategy_name: str, as_of_date: str | None = None) -> dict[str, Any]:
        profile = self.get_stock_profile(symbol, as_of_date=as_of_date)
        bars = self.store.load_bars(symbol)
        segs = profile.get("recent_segments", [])
        ev = self.registry.get(strategy_name).evaluate(bars, profile, segs, context={})
        return {
            "symbol": str(symbol).zfill(6),
            "strategy_name": strategy_name,
            "matched": ev.matched,
            "score": ev.score,
            "satisfied": ev.satisfied,
            "failed": ev.failed,
            "key_values": ev.key_values,
            "explanation": ev.explanation,
        }

    def screen_by_strategy(self, strategy_name: str, as_of_date: str | None = None, limit: int = 30) -> pd.DataFrame:
        df = self.repo.query_df(
            "SELECT symbol, trade_date, strategy_name, matched, score, explanation FROM strategy_signal WHERE strategy_name = ? ORDER BY trade_date DESC, score DESC",
            [strategy_name],
        )
        if as_of_date:
            df = df[pd.to_datetime(df["trade_date"]) <= pd.to_datetime(as_of_date)]
        return df[df["matched"] == True].sort_values(["trade_date", "score"], ascending=[False, False]).head(limit)

    def compare_stocks(self, symbols: list[str], question: str, as_of_date: str | None = None) -> dict[str, Any]:
        profiles = [self.get_stock_profile(s, as_of_date=as_of_date) for s in symbols]
        rows = []
        for p in profiles:
            rows.append({
                "symbol": p["symbol"],
                "steady_up_score": p.get("steady_up_score"),
                "bottoming_score": p.get("bottoming_score"),
                "risk_state": p.get("risk_state"),
                "position_state": p.get("position_state"),
            })
        summary_parts = []
        for r in rows:
            score = r.get("steady_up_score")
            score_txt = f"{float(score):.2f}" if score is not None else "NA"
            summary_parts.append(f"{r['symbol']} 趋势分 {score_txt}")
        return {"question": question, "items": rows, "summary": "；".join(summary_parts)}

    def backtest_strategy(self, strategy_name: str, start_date: str, end_date: str, hold_days: int = 5) -> dict[str, Any]:
        signals = self.repo.query_df(
            "SELECT * FROM strategy_signal WHERE strategy_name = ? AND matched = TRUE AND trade_date BETWEEN ? AND ? ORDER BY trade_date, symbol",
            [strategy_name, start_date, end_date],
        )
        if signals.empty:
            return {"strategy_name": strategy_name, "trades": 0, "avg_return": None}
        returns = []
        for _, row in signals.iterrows():
            bars = self.store.load_bars(row["symbol"]).sort_values("trade_date").reset_index(drop=True)
            idx = bars.index[bars["trade_date"] == pd.to_datetime(row["trade_date"])].tolist()
            if not idx:
                continue
            i = idx[0]
            j = min(len(bars) - 1, i + hold_days)
            if j <= i:
                continue
            returns.append(bars.iloc[j]["close"] / bars.iloc[i]["close"] - 1.0)
        series = pd.Series(returns, dtype=float)
        return {
            "strategy_name": strategy_name,
            "trades": int(len(series)),
            "avg_return": float(series.mean()) if not series.empty else None,
            "win_rate": float((series > 0).mean()) if not series.empty else None,
            "hold_days": hold_days,
        }

    def run_sql_readonly(self, sql: str) -> pd.DataFrame:
        return self.repo.readonly_sql(sql)

    def write_workspace_file(self, path: str, content: str) -> dict[str, Any]:
        fp = (self.paths.workspace_dir / path).resolve()
        if not fp.is_relative_to(self.paths.workspace_dir.resolve()):
            raise ValueError("path escapes workspace")
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        return {"path": str(fp.relative_to(self.paths.workspace_dir)), "bytes": len(content.encode("utf-8"))}

    def read_workspace_file(self, path: str) -> dict[str, Any]:
        fp = (self.paths.workspace_dir / path).resolve()
        if not fp.is_relative_to(self.paths.workspace_dir.resolve()):
            raise ValueError("path escapes workspace")
        content = fp.read_text(encoding="utf-8")
        return {"path": str(fp.relative_to(self.paths.workspace_dir)), "content": content}
