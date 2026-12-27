# -*- coding: utf-8 -*-
"""数据源适配器协议

新增一个数据源 = 在本目录放一个 py 文件 + 在 adapters/__init__.py 里注册，
不需要改 db.py / main.py / 前端。

约定
----
· source      唯一短名，会成为 series_id 的前缀，例如 "wb"、"ak.fut"
· label       中文名
· series_specs()  返回该源"当前有哪些序列"的清单（不含观测值），字段见下
· sync(c, mode)  抓数并写库；写库统一用 db.upsert_series + db.upsert_quotes
· 频率用 D/M/A/Q 之一；月/年频的日期统一落在"期间起始日"

series_specs 返回的 dict 至少包含：
    code, field, freq, name
可选：unit, category, exchange, extra
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SourceSpec:
    source: str
    label: str
    note: str = ""
    homepage: str = ""
    fields: list[str] = field(default_factory=list)   # 该源可画线的字段名


class Adapter:
    spec: SourceSpec

    def sync(self, c, mode: str = "incr", **kwargs) -> dict:
        """抓取 + 入库，返回 {'status','fetched','inserted','updated','latest'}"""
        raise NotImplementedError

    def series_specs(self, c=None) -> list[dict]:
        """不联网给出该源的序列清单（用于前端列表、迁移等）"""
        raise NotImplementedError
