from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(slots=True)
class NewsSearchResult:
    status: str
    message: str
    items: list[dict]


class NewsAdapter(ABC):
    @abstractmethod
    def search(self, symbol: str | None = None, query: str | None = None, days: int = 7) -> NewsSearchResult:
        raise NotImplementedError


class NoopNewsAdapter(NewsAdapter):
    def search(self, symbol: str | None = None, query: str | None = None, days: int = 7) -> NewsSearchResult:
        return NewsSearchResult(
            status="not_implemented",
            message="news adapter not configured",
            items=[],
        )
