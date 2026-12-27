from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class ProjectPaths:
    data_dir: Path

    @property
    def daily_dir(self) -> Path:
        return self.data_dir / "daily"

    @property
    def analytics_dir(self) -> Path:
        return self.data_dir / "analytics"

    @property
    def workspace_dir(self) -> Path:
        return self.data_dir / "workspace"

    @property
    def duckdb_path(self) -> Path:
        return self.analytics_dir / "analytics.duckdb"

    @property
    def schema_dir(self) -> Path:
        return self.workspace_dir / "schema"

    @property
    def runs_dir(self) -> Path:
        return self.workspace_dir / "runs"

    def ensure(self) -> None:
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        self.analytics_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.schema_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
