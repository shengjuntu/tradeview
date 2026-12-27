# -*- coding: utf-8 -*-
"""适配器注册表 —— 新增数据源只改这里一行"""
from __future__ import annotations

from .akshare import AkFutAdapter, AkSgeAdapter, AkSpotAdapter
from .base import Adapter, SourceSpec
from .wb import WorldBankAdapter

ADAPTERS: dict[str, Adapter] = {
    a.spec.source: a for a in (
        WorldBankAdapter(),
        AkSpotAdapter(),
        AkFutAdapter(),
        AkSgeAdapter(),
    )
}


def get(source: str) -> Adapter:
    if source not in ADAPTERS:
        raise KeyError(f"未知数据源 {source}，已注册：{list(ADAPTERS)}")
    return ADAPTERS[source]


def all_specs() -> list[SourceSpec]:
    return [a.spec for a in ADAPTERS.values()]
