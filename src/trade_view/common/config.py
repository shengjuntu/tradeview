from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
import os
import yaml


DEFAULT_CONFIG_RELATIVE_PATH = Path("config/settings.yaml")


def discover_project_root(start: Optional[Path] = None) -> Path:
    """Find the project root by walking upward until pyproject.yaml or pyproject.toml is found."""
    current = (start or Path.cwd()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "pyproject.yaml").exists() or (candidate / "pyproject.toml").exists():
            return candidate
    return current


@dataclass
class AppConfig:
    project_root: Path
    raw: Dict[str, Any]

    @property
    def data_dir(self) -> Path:
        return self.project_root / self.raw.get("paths", {}).get("data_dir", "stock_data")

    @property
    def outputs_dir(self) -> Path:
        return self.project_root / self.raw.get("paths", {}).get("outputs_dir", "outputs")

    @property
    def market_stats_dir(self) -> Path:
        return self.outputs_dir / self.raw.get("paths", {}).get("market_stats_dir", "market_stats")

    @property
    def observe_dir(self) -> Path:
        observe_name = self.raw.get("paths", {}).get("observe_dir", "observe")
        return self.data_dir / observe_name

    @property
    def runtime_dir(self) -> Path:
        runtime_name = self.raw.get("paths", {}).get("runtime_dir", "runtime")
        return self.data_dir / runtime_name

    @property
    def jobs_db_path(self) -> Path:
        jobs_db = self.raw.get("paths", {}).get("jobs_db", "jobs.sqlite")
        return self.runtime_dir / jobs_db

    @property
    def attachments_dir(self) -> Path:
        attachment_name = self.raw.get("paths", {}).get("attachments_dir", "attachments")
        return self.observe_dir / attachment_name

    @property
    def observe_db_path(self) -> Path:
        return self.observe_dir / "observe.duckdb"

    def provider_settings(self, provider: Optional[str] = None) -> Dict[str, Any]:
        providers = self.raw.get("providers", {})
        selected = provider or providers.get("default", "akshare")
        return providers.get(selected, {})

    def sync_settings(self) -> Dict[str, Any]:
        return self.raw.get("sync", {})

    def market_settings(self) -> Dict[str, Any]:
        return self.raw.get("market", {})

    def observe_settings(self) -> Dict[str, Any]:
        return self.raw.get("observe", {})


def load_config(config_path: Optional[str] = None) -> AppConfig:
    env_override = os.environ.get("TRADE_VIEW_CONFIG")
    path = Path(config_path or env_override) if (config_path or env_override) else None
    # Explicit paths are relative to the caller, never joined to an already
    # discovered root a second time (config/config/settings.yaml).
    if path is not None:
        path = path.expanduser().resolve()
        project_root = discover_project_root(path.parent)
    else:
        project_root = discover_project_root()
        path = project_root / DEFAULT_CONFIG_RELATIVE_PATH
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return AppConfig(project_root=project_root, raw=raw)
