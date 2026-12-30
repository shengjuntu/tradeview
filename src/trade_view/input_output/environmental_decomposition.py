"""Structural decomposition of environmental satellite-account footprints."""

from __future__ import annotations

from itertools import permutations
from typing import Any

import numpy as np

from . import advanced, satellite


def _selected_version(database, revision: int) -> dict[str, Any]:
    for version in database.catalog().get("versions", []):
        if int(version["id"]) == int(revision):
            return version
    raise ValueError("版本不存在")


def _revision_for_year(database, selected: dict[str, Any], year: int) -> int:
    if year in selected.get("years", []):
        return int(selected["id"])
    matches = [
        item
        for item in database.catalog().get("versions", [])
        if item["source"] == selected["source"] and int(year) in item.get("years", [])
    ]
    if not matches:
        raise ValueError(f"{selected['source']} 尚未入库 {year} 年原表")
    return int(max(matches, key=lambda item: int(item["id"]))["id"])


def _intensities(model: dict[str, Any], account: dict[str, Any], indicator: str) -> tuple[np.ndarray, str]:
    factors, unit = satellite._factor_map(account, indicator)
    if model.get("countries") is None:
        keys = [("", code) for code in model["codes"]]
    else:
        keys = [tuple(code.split(":", 1)) for code in model["codes"]]
    values = [factors.get(key) for key in keys]
    if any(value is None for value in values):
        raise ValueError("所选环境指标缺少部分行业或经济体强度")
    result = np.asarray(values, dtype=float)
    if not np.all(np.isfinite(result)):
        raise ValueError("环境强度包含非有限值")
    return result, unit


def _shapley(first, second, value):
    names = ("environmental_intensity", "technology", "final_demand")
    factors = {
        "environmental_intensity": (first["intensity"], second["intensity"]),
        "technology": (first["technical"], second["technical"]),
        "final_demand": (first["demand_vector"], second["demand_vector"]),
    }
    baseline = value(*(factors[name][0] for name in names))
    target = value(*(factors[name][1] for name in names))
    effects = {name: 0.0 for name in names}
    for order in permutations(names):
        state = {name: 0 for name in names}
        previous = baseline
        for name in order:
            state[name] = 1
            current = value(*(factors[item][state[item]] for item in names))
            effects[name] += current - previous
            previous = current
    for name in effects:
        effects[name] /= 6
    return {
        "baseline": float(baseline),
        "target": float(target),
        "change": float(target - baseline),
        "components": effects,
        "residual": float(target - baseline - sum(effects.values())),
    }


def build(
    database,
    revision: int,
    *,
    year_a: int,
    year_b: int,
    indicator: str,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = 1.0,
) -> dict[str, Any]:
    if not np.isfinite(demand) or demand <= 0 or demand > 1e12:
        raise ValueError("需求量须大于零，且不超过一万亿个原表单位")
    selected = _selected_version(database, revision)
    year_a, year_b = int(year_a), int(year_b)
    if year_a == year_b:
        raise ValueError("结构分解需要两个不同年份")
    revision_a = _revision_for_year(database, selected, year_a)
    revision_b = _revision_for_year(database, selected, year_b)
    table_a = database.annual(revision_a, year_a)
    table_b = database.annual(revision_b, year_b)
    if table_a.get("source") != table_b.get("source"):
        raise ValueError("环境结构分解需要同一数据来源的两个年度")
    for key in ("basis", "classification", "price", "unit", "codes", "names"):
        if table_a.get(key) != table_b.get(key):
            raise ValueError("两个年度的分类、计价、单位或行业编码不同，不能直接做环境结构分解")
    account_a, meta_a = database.satellite(revision_a, year_a)
    account_b, meta_b = database.satellite(revision_b, year_b)
    source_a = meta_a.get("source")
    source_b = meta_b.get("source")
    if source_a and source_b and (
        source_a.get("name"), source_a.get("provider"), source_a.get("edition")
    ) != (
        source_b.get("name"), source_b.get("provider"), source_b.get("edition")
    ):
        raise ValueError("两个年度的环境账户来源不同，不能直接做结构分解")
    unit_a = account_a.get("indicators", {}).get(indicator, {}).get("unit")
    unit_b = account_b.get("indicators", {}).get(indicator, {}).get("unit")
    if not unit_a or unit_a != unit_b:
        raise ValueError("两个年度的环境指标单位不同或缺失")
    model_a = advanced._model(table_a, database, revision_a, year_a, country, sector, demand)
    model_b = advanced._model(table_b, database, revision_b, year_b, country, sector, demand)
    if model_a["technical"].shape != model_b["technical"].shape:
        raise ValueError("两个年度的投入系数维度不同，不能做环境结构分解")
    intensity_a, _ = _intensities(model_a, account_a, indicator)
    intensity_b, _ = _intensities(model_b, account_b, indicator)
    first = {**model_a, "intensity": intensity_a}
    second = {**model_b, "intensity": intensity_b}

    def total_value(intensity, technical, demand_vector):
        return float(intensity @ advanced._solve(technical, demand_vector))

    def direct_value(intensity, _technical, demand_vector):
        return float(intensity @ demand_vector)

    total = _shapley(first, second, total_value)
    direct = _shapley(first, second, direct_value)
    embodied = {
        "baseline": total["baseline"] - direct["baseline"],
        "target": total["target"] - direct["target"],
        "change": total["change"] - direct["change"],
        "components": {
            name: total["components"][name] - direct["components"][name]
            for name in total["components"]
        },
        "residual": total["residual"] - direct["residual"],
    }
    return {
        "revision": int(revision),
        "revision_a": revision_a,
        "revision_b": revision_b,
        "year_a": year_a,
        "year_b": year_b,
        "source": selected["source"],
        "indicator": indicator,
        "indicator_unit": unit_a,
        "country": country if table_a.get("basis") == "world" else None,
        "sector": sector,
        "demand": float(demand),
        "satellite_id_a": meta_a["id"],
        "satellite_id_b": meta_b["id"],
        "total": total,
        "direct": direct,
        "embodied": embodied,
        "method": "三因素环境结构分解 Shapley 分摊",
        "components": [
            {
                "code": name,
                "name": label,
                "total": total["components"][name],
                "direct": direct["components"][name],
                "embodied": embodied["components"][name],
            }
            for name, label in (
                ("environmental_intensity", "环境强度变化"),
                ("technology", "技术系数变化"),
                ("final_demand", "最终需求变化"),
            )
        ],
    }
