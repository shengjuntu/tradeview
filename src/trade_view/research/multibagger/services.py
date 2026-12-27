
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import json
import uuid

import pandas as pd

from trade_view.stocklang.adapters.market_data import LocalParquetBarStore
from .db import MultibaggerRepository
from .events import EventEmitter

@dataclass
class MultibaggerPaths:
    data_dir: Path

    @property
    def root_dir(self) -> Path:
        return self.data_dir / 'research' / 'multibagger'

    @property
    def duckdb_path(self) -> Path:
        return self.root_dir / 'multibagger.duckdb'

    @property
    def schema_dir(self) -> Path:
        return self.root_dir / 'workspace' / 'schema'

    def ensure(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.schema_dir.mkdir(parents=True, exist_ok=True)


class MultibaggerEngine:
    def __init__(self, data_dir: str | Path) -> None:
        self.paths = MultibaggerPaths(Path(data_dir))
        self.paths.ensure()
        self.store = LocalParquetBarStore(Path(data_dir) / 'daily')
        self.repo = MultibaggerRepository(self.paths.duckdb_path)

    def scan(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None,
             min_gain: float = 10.0, min_bars: int = 200, min_hold_bars: int = 60, min_avg_amount: float = 0.0,
             max_start_price: float | None = None, min_latest_close: float | None = None,
             max_latest_from_peak_drop_pct: float | None = None, min_gain_to_latest: float | None = None,
             event_log: str | None = None) -> tuple[str, pd.DataFrame]:
        run_id = datetime.utcnow().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:8]
        emitter = EventEmitter(run_id=run_id, log_path=event_log, db_sink=lambda e: self.repo.insert_run_event(run_id=e['run_id'], ts=e['ts'], stage=e['stage'], level=e['level'], event=e['event'], payload=e['payload'], message=e['message']))
        params = {
            'symbols': symbols,
            'start_date': start_date,
            'end_date': end_date,
            'min_gain': min_gain,
            'min_bars': min_bars,
            'min_hold_bars': min_hold_bars,
            'min_avg_amount': min_avg_amount,
            'max_start_price': max_start_price,
            'min_latest_close': min_latest_close,
            'max_latest_from_peak_drop_pct': max_latest_from_peak_drop_pct,
            'min_gain_to_latest': min_gain_to_latest,
        }
        self.repo.create_run(run_id, datetime.now(timezone.utc), json.dumps(params, ensure_ascii=False))
        emitter.emit('scan', 'INFO', 'scan.start', payload=params)
        rows = []
        try:
            code_list = [str(s).zfill(6) for s in symbols] if symbols else self.store.list_symbols()
            for code in code_list:
                try:
                    df = self.store.load_bars(code)
                except FileNotFoundError:
                    continue
                df = df.sort_values('trade_date').reset_index(drop=True)
                if start_date:
                    df = df[df['trade_date'] >= pd.to_datetime(start_date)]
                if end_date:
                    df = df[df['trade_date'] <= pd.to_datetime(end_date)]
                if len(df) < max(2, min_bars):
                    continue
                min_idx = df['close'].astype(float).idxmin()
                post = df.loc[min_idx:]
                max_idx = post['close'].astype(float).idxmax()
                min_close = float(df.loc[min_idx, 'close'])
                max_close = float(df.loc[max_idx, 'close'])
                if min_close <= 0:
                    continue
                gain = max_close / min_close
                bars = int(len(df))
                hold_bars = int(max_idx - min_idx)
                avg_amount = float(pd.to_numeric(df.get('amount'), errors='coerce').dropna().mean() or 0.0)
                start_price = float(df.iloc[0]['close']) if pd.notna(df.iloc[0].get('close')) else None
                latest_close = float(df.iloc[-1]['close']) if pd.notna(df.iloc[-1].get('close')) else None
                latest_from_peak_pct = ((latest_close / max_close) - 1.0) * 100.0 if latest_close is not None and max_close > 0 else None
                gain_to_latest = (latest_close / min_close) if latest_close is not None and min_close > 0 else None
                if bars < min_bars or hold_bars < min_hold_bars or avg_amount < min_avg_amount or gain < min_gain:
                    continue
                if max_start_price is not None and start_price is not None and start_price > max_start_price:
                    continue
                if min_latest_close is not None and latest_close is not None and latest_close < min_latest_close:
                    continue
                if max_latest_from_peak_drop_pct is not None and latest_from_peak_pct is not None and abs(float(latest_from_peak_pct)) > max_latest_from_peak_drop_pct:
                    continue
                if min_gain_to_latest is not None and gain_to_latest is not None and gain_to_latest < min_gain_to_latest:
                    continue
                rows.append({
                    'run_id': run_id,
                    'code': code,
                    'name': str(df.iloc[-1].get('name', code)),
                    'start_date': pd.to_datetime(df.iloc[0]['trade_date']).date(),
                    'end_date': pd.to_datetime(df.iloc[-1]['trade_date']).date(),
                    'min_close': min_close,
                    'min_date': pd.to_datetime(df.loc[min_idx, 'trade_date']).date(),
                    'max_close': max_close,
                    'max_date': pd.to_datetime(df.loc[max_idx, 'trade_date']).date(),
                    'gain': gain,
                    'bars': bars,
                    'hold_bars': hold_bars,
                    'avg_amount': avg_amount,
                    'start_price': start_price,
                    'end_price': max_close,
                    'latest_close': latest_close,
                    'latest_from_peak_pct': latest_from_peak_pct,
                    'gain_to_latest': gain_to_latest,
                    'notes': '',
                })
            result = pd.DataFrame(rows)
            self.repo.replace_scan_result(run_id, result)
            self.repo.finish_run(run_id, 'success', None)
            emitter.emit('scan', 'INFO', 'scan.done', payload={'selected': int(len(result))})
            return run_id, result
        except Exception as exc:
            self.repo.finish_run(run_id, 'failed', str(exc))
            emitter.emit('scan', 'ERROR', 'scan.failed', message=str(exc))
            raise

    def list_runs(self) -> pd.DataFrame:
        return self.repo.list_runs()

    def results(self, run_id: str, limit: int = 100) -> pd.DataFrame:
        return self.repo.get_results(run_id, limit=limit)

    def events(self, run_id: str, limit: int = 200) -> pd.DataFrame:
        return self.repo.get_run_events(run_id, limit=limit)

    def export_schema(self) -> None:
        self.repo.export_catalog(self.paths.schema_dir)
