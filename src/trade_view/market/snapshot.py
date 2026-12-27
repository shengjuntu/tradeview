from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional
import logging
import pandas as pd

from .features import SnapshotFeatureConfig, build_snapshot_row

LOGGER = logging.getLogger(__name__)


class DailySnapshotBuilder:
    def __init__(self, data_dir: Path, output_dir: Path, feature_config: Optional[SnapshotFeatureConfig] = None) -> None:
        self.data_dir = Path(data_dir)
        self.daily_dir = self.data_dir / "daily"
        self.output_dir = Path(output_dir)
        self.feature_config = feature_config or SnapshotFeatureConfig()

    def build_for_date(self, trade_date: str, limit: Optional[int] = None) -> pd.DataFrame:
        target = pd.to_datetime(trade_date)
        rows = []
        files = sorted(self.daily_dir.glob("*.parquet"))
        if limit:
            files = files[:limit]
        for file_path in files:
            try:
                df = pd.read_parquet(file_path)
                if df.empty:
                    continue
                if "trade_date" not in df.columns and "date" in df.columns:
                    df = df.rename(columns={"date": "trade_date"})
                if "name" not in df.columns and "stock_name" in df.columns:
                    df = df.rename(columns={"stock_name": "name"})
                snapshot = build_snapshot_row(df=df, trade_date=target, cfg=self.feature_config)
                if snapshot is not None:
                    rows.append(snapshot)
            except Exception as exc:
                LOGGER.warning("Skipping %s: %s", file_path.name, exc)
        result = pd.DataFrame(rows).sort_values("symbol") if rows else pd.DataFrame()
        if not result.empty:
            out_path = self.output_dir / f"daily_stock_snapshot_{target.strftime('%Y-%m-%d')}.parquet"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            result.to_parquet(out_path, index=False)
        return result
