from __future__ import annotations

from abc import ABC, abstractmethod


class SectorAdapter(ABC):
    @abstractmethod
    def get_sector_strength(self, date: str | None = None) -> dict:
        raise NotImplementedError


class NoopSectorAdapter(SectorAdapter):
    def get_sector_strength(self, date: str | None = None) -> dict:
        return {
            "status": "not_implemented",
            "message": "sector adapter not configured",
            "date": date,
            "items": [],
        }
