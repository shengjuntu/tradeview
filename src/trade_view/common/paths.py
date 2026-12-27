from __future__ import annotations

from .config import AppConfig


def ensure_runtime_dirs(cfg: AppConfig) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    (cfg.data_dir / "daily").mkdir(parents=True, exist_ok=True)
    cfg.outputs_dir.mkdir(parents=True, exist_ok=True)
    cfg.market_stats_dir.mkdir(parents=True, exist_ok=True)
    cfg.observe_dir.mkdir(parents=True, exist_ok=True)
    cfg.attachments_dir.mkdir(parents=True, exist_ok=True)
    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
    (cfg.outputs_dir / "logs").mkdir(parents=True, exist_ok=True)
