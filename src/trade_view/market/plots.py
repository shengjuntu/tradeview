from __future__ import annotations

from pathlib import Path
import matplotlib.pyplot as plt
import pandas as pd


class MarketProfilePlotter:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def _save_hist(self, data: pd.Series, filename: str, xlabel: str, title: str) -> Path:
        clean = pd.to_numeric(data, errors="coerce").dropna()
        fig = plt.figure(figsize=(10, 6))
        ax = fig.add_subplot(111)
        ax.hist(clean, bins=50, edgecolor="white")
        ax.set_xlabel(xlabel)
        ax.set_ylabel("Count")
        ax.set_title(title)
        ax.grid(alpha=0.3)
        path = self.output_dir / filename
        fig.tight_layout()
        fig.savefig(path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return path

    def plot_all(self, snapshot: pd.DataFrame, trade_date: str) -> dict[str, Path]:
        date_tag = pd.to_datetime(trade_date).strftime("%Y-%m-%d")
        return {
            "returns_dist": self._save_hist(snapshot["pct_chg_1d"], f"returns_dist_{date_tag}.png", "1D return (%)", f"Daily Return Distribution - {date_tag}"),
            "amplitude_dist": self._save_hist(snapshot["amplitude"], f"amplitude_dist_{date_tag}.png", "Amplitude", f"Amplitude Distribution - {date_tag}"),
            "volume_ratio_dist": self._save_hist(snapshot["volume_ratio_5d"], f"volume_ratio_dist_{date_tag}.png", "Volume ratio vs 5D avg", f"Volume Ratio Distribution - {date_tag}"),
        }
