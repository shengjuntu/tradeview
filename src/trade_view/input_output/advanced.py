"""Footprints, structural decomposition and multi-source MRIO comparison."""

from __future__ import annotations

from collections import OrderedDict
from itertools import permutations
from typing import Any

import numpy as np

from .analysis import matrix
from . import world


class AdvancedAnalysisError(ValueError):
    """The selected tables cannot support an advanced comparison."""


_ACCOUNT_CACHE: "OrderedDict[tuple[Any, ...], world.Accounts]" = OrderedDict()
_ACCOUNT_CACHE_SIZE = 4


def _accounts(database, revision: int, year: int, meta: dict[str, Any]):
    key = (str(database.path), int(revision), int(year))
    cached = _ACCOUNT_CACHE.get(key)
    if cached is not None:
        _ACCOUNT_CACHE.move_to_end(key)
        return cached
    try:
        _, raw = database.raw(revision)
        accounts = world.read_accounts(meta["source"], raw, year)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise AdvancedAnalysisError("无法从归档原件重建跨国账户") from exc
    _ACCOUNT_CACHE[key] = accounts
    _ACCOUNT_CACHE.move_to_end(key)
    while len(_ACCOUNT_CACHE) > _ACCOUNT_CACHE_SIZE:
        _ACCOUNT_CACHE.popitem(last=False)
    return accounts


def _solve(technical: np.ndarray, demand: np.ndarray) -> np.ndarray:
    if technical.shape[0] != technical.shape[1] or demand.shape != (technical.shape[0],):
        raise AdvancedAnalysisError("投入系数和最终需求维度不一致")
    system = np.eye(technical.shape[0]) - technical
    try:
        if np.linalg.cond(system) > 1e11:
            raise AdvancedAnalysisError("投入系数矩阵接近奇异，无法稳定求解")
        result = np.linalg.solve(system, demand)
    except np.linalg.LinAlgError as exc:
        raise AdvancedAnalysisError("投入系数矩阵无法求解") from exc
    if not np.all(np.isfinite(result)):
        raise AdvancedAnalysisError("足迹结果包含非有限值")
    return result


def _domestic_model(table: dict[str, Any], sector: str, demand: float):
    codes = list(table.get("codes", []))
    if sector != "ALL" and sector not in codes:
        raise AdvancedAnalysisError("该表没有所选行业")
    try:
        z = np.asarray(matrix(table), dtype=float)
        output = np.asarray(table["go"], dtype=float)
        value_added = np.asarray(table["va"], dtype=float)
    except (KeyError, TypeError, ValueError) as exc:
        raise AdvancedAnalysisError("原表缺少足迹分析所需的中间流量、总产出或增加值") from exc
    n = len(codes)
    if z.shape != (n, n) or output.shape != (n,) or value_added.shape != (n,):
        raise AdvancedAnalysisError("足迹分析需要方阵和完整行业总产出")
    live = output > 0
    if not np.all(np.isfinite(z)) or not np.all(np.isfinite(output)) or not np.all(np.isfinite(value_added)):
        raise AdvancedAnalysisError("原表包含缺失或非有限金额")
    if not live.all():
        if np.any(z[~live, :] != 0) or np.any(z[:, ~live] != 0):
            raise AdvancedAnalysisError("零产出行业存在中间流量")
    active = np.flatnonzero(live)
    z = z[np.ix_(live, live)]
    x = output[live]
    technical = z / x[np.newaxis, :]
    y = np.zeros(len(active), dtype=float)
    if sector == "ALL":
        final = table.get("final", {})
        if final:
            for groups in final.values():
                for values in groups.values():
                    y += np.asarray(values, dtype=float)[live]
        else:
            y[:] = 1.0
    else:
        y[np.flatnonzero(active == codes.index(sector))[0]] = demand
    va_intensity = value_added[live] / x
    imported_intensity = np.zeros(len(active), dtype=float)
    if "Imports" in table.get("matrix", {}):
        imported = np.asarray(table["matrix"]["Imports"], dtype=float)
        imported_intensity = imported[:, live].sum(axis=0) / x
    elif "import_inputs" in table:
        imported_intensity = np.asarray(table["import_inputs"], dtype=float)[live] / x
    return {
        "technical": technical,
        "demand_vector": y,
        "value_added_intensity": va_intensity,
        "foreign_intensity": imported_intensity,
        "codes": [codes[index] for index in active],
        "names": [table["names"][index] for index in active],
        "countries": None,
        "destination": None,
        "unit": table.get("unit", ""),
        "demand": demand,
    }


def _world_model(table: dict[str, Any], database, revision: int, year: int, country: str, sector: str, demand: float):
    if country not in table.get("countries", []):
        raise AdvancedAnalysisError("该表没有所选最终需求经济体")
    accounts = _accounts(database, revision, year, table)
    countries = list(table["countries"])
    sectors = list(table["codes"])
    n_country, n_sector = len(countries), len(sectors)
    output = np.asarray(accounts.output, dtype=float)
    z = np.asarray(accounts.z, dtype=float)
    if z.shape != (n_country * n_sector, n_country * n_sector) or output.shape != (n_country * n_sector,):
        raise AdvancedAnalysisError("跨国账户维度与入库元数据不一致")
    live = output > 0
    if not live.all():
        if np.any(z[~live, :] != 0) or np.any(z[:, ~live] != 0):
            raise AdvancedAnalysisError("零产出部门存在中间流量")
    active = np.flatnonzero(live)
    z_active = z[np.ix_(live, live)]
    x = output[live]
    technical = z_active / x[np.newaxis, :]
    destination = countries.index(country)
    y_full = np.asarray(accounts.final[:, destination, :], dtype=float).sum(axis=1)
    y_full *= demand
    if sector != "ALL":
        if sector not in sectors:
            raise AdvancedAnalysisError("该表没有所选行业")
        selected = np.arange(n_country * n_sector) % n_sector == sectors.index(sector)
        y_full *= selected
    y = y_full[live]
    va_intensity = np.asarray(accounts.va, dtype=float)[live] / x
    origin_full = np.repeat(np.arange(n_country), n_sector)
    origin = origin_full[live]
    return {
        "technical": technical,
        "demand_vector": y,
        "value_added_intensity": va_intensity,
        "foreign_intensity": (origin != destination).astype(float),
        "codes": [f"{countries[index // n_sector]}:{sectors[index % n_sector]}" for index in active],
        "names": [f"{countries[index // n_sector]} · {table['names'][index % n_sector]}" for index in active],
        "countries": countries,
        "destination": destination,
        "origin": origin,
        "sector_codes": sectors,
        "unit": table.get("unit", ""),
        "demand": demand,
    }


def _model(table, database, revision, year, country, sector, demand):
    if table.get("basis") == "world":
        return _world_model(table, database, revision, year, country, sector, demand)
    if table.get("basis") in ("china_processing", "import_use"):
        raise AdvancedAnalysisError("当前原表暂不支持通用足迹分析")
    return _domestic_model(table, sector, demand)


def _rows(model, output, value_added, foreign_output, imported_inputs):
    if model.get("countries") is None:
        rows = []
        for index, code in enumerate(model["codes"]):
            rows.append(
                {
                    "code": code,
                    "name": model["names"][index],
                    "output": float(output[index]),
                    "value_added": float(value_added[index]),
                    "foreign_output": None,
                    "imported_inputs": float(imported_inputs[index]),
                }
            )
        rows.sort(key=lambda row: row["output"], reverse=True)
        return rows[:30]
    rows = []
    origin = model["origin"]
    for country_index, country in enumerate(model["countries"]):
        mask = origin == country_index
        rows.append(
            {
                "code": country,
                "name": country,
                "output": float(output[mask].sum()),
                "value_added": float(value_added[mask].sum()),
                "foreign_output": float(foreign_output[mask].sum()),
                "imported_inputs": None,
            }
        )
    rows.sort(key=lambda row: row["output"], reverse=True)
    return rows


def footprint(database, revision: int, year: int, table: dict[str, Any], *, country: str = "CN", sector: str = "ALL", demand: float = 1.0):
    if not np.isfinite(demand) or demand <= 0 or demand > 1e12:
        raise AdvancedAnalysisError("需求量须大于零，且不超过一万亿个原表单位")
    model = _model(table, database, revision, year, country, sector, demand)
    output = _solve(model["technical"], model["demand_vector"])
    value_added = model["value_added_intensity"] * output
    foreign_output = model["foreign_intensity"] * output
    imported_inputs = model["foreign_intensity"] * output if model.get("countries") is not None else model["foreign_intensity"] * output
    rows = _rows(model, output, value_added, foreign_output, imported_inputs)
    total_output = float(output.sum())
    total_value_added = float(value_added.sum())
    total_foreign_output = float(foreign_output.sum()) if model.get("countries") is not None else None
    total_imported = float(imported_inputs.sum()) if model.get("countries") is None else None
    return {
        "revision": revision,
        "year": year,
        "country": country if model.get("countries") is not None else None,
        "sector": sector,
        "unit": model["unit"],
        "demand": float(demand),
        "gross_output": total_output,
        "value_added": total_value_added,
        "foreign_output": total_foreign_output,
        "foreign_output_share": total_foreign_output / total_output if total_foreign_output is not None and total_output else None,
        "imported_inputs": total_imported,
        "rows": rows,
        "method": "Leontief demand footprint with value-added intensity",
    }


def _metric_weight(model, metric: str) -> np.ndarray:
    if metric == "output":
        return np.ones_like(model["demand_vector"])
    if metric == "value_added":
        return model["value_added_intensity"]
    if metric in {"foreign_output", "imported_inputs"}:
        return model["foreign_intensity"]
    raise AdvancedAnalysisError("结构分解指标必须是 output、value_added、foreign_output 或 imported_inputs")


def _decompose(models, metric: str):
    first, second = models
    if first["technical"].shape != second["technical"].shape:
        raise AdvancedAnalysisError("两个年度的行业维度不同，不能做结构分解")
    if metric == "foreign_output" and first.get("countries") is None:
        raise AdvancedAnalysisError("国内表请使用 imported_inputs 指标")
    if metric == "imported_inputs" and first.get("countries") is not None:
        raise AdvancedAnalysisError("跨国表请使用 foreign_output 指标")
    w0, w1 = _metric_weight(first, metric), _metric_weight(second, metric)
    a0, a1 = first["technical"], second["technical"]
    y0, y1 = first["demand_vector"], second["demand_vector"]

    def value(w, a, y):
        return float(w @ _solve(a, y))

    baseline = value(w0, a0, y0)
    target = value(w1, a1, y1)
    effects = {"intensity": 0.0, "technology": 0.0, "final_demand": 0.0}
    for order in permutations(("intensity", "technology", "final_demand")):
        factors = {"intensity": (w0, w1), "technology": (a0, a1), "final_demand": (y0, y1)}
        state = {"intensity": 0, "technology": 0, "final_demand": 0}
        previous = baseline
        for name in order:
            state[name] = 1
            current = value(*(factors[key][state[key]] for key in ("intensity", "technology", "final_demand")))
            effects[name] += current - previous
            previous = current
    for key in effects:
        effects[key] /= 6
    change = target - baseline
    return {
        "metric": metric,
        "baseline": baseline,
        "target": target,
        "change": change,
        "components": effects,
        "residual": change - sum(effects.values()),
        "method": "three-factor Shapley structural decomposition",
    }


def structural_decomposition(database, revision: int, table_a: dict[str, Any], year_a: int, table_b: dict[str, Any], revision_b: int, year_b: int, *, country: str = "CN", sector: str = "ALL", demand: float = 1.0, metric: str = "output"):
    if table_a.get("source") != table_b.get("source"):
        raise AdvancedAnalysisError("结构分解需要同一数据来源的两个年度")
    for key in ("basis", "unit", "classification", "codes", "names"):
        if table_a.get(key) != table_b.get(key):
            raise AdvancedAnalysisError("两个年度的分类、单位或行业编码不同，不能直接做结构分解")
    first = _model(table_a, database, revision, year_a, country, sector, demand)
    second = _model(table_b, database, revision_b, year_b, country, sector, demand)
    result = _decompose((first, second), metric)
    return {
        "revision_a": revision,
        "revision_b": revision_b,
        "year_a": year_a,
        "year_b": year_b,
        "country": country if table_a.get("basis") == "world" else None,
        "sector": sector,
        "unit": table_a.get("unit", ""),
        **result,
    }


def _find_revision(catalog: dict[str, Any], source: str, year: int) -> int:
    matches = [item for item in catalog.get("versions", []) if item["source"] == source and year in item.get("years", [])]
    if not matches:
        raise AdvancedAnalysisError(f"{source} 尚未入库 {year} 年原表")
    return max(matches, key=lambda item: int(item["id"]))["id"]


def compare_mrio(database, entries: list[tuple[str, int]], country: str = "CN", sector: str = "ALL", demand: float = 1.0):
    if not entries or len(entries) > 8:
        raise AdvancedAnalysisError("MRIO 对比需要选择 1 到 8 个来源年度")
    catalog = database.catalog()
    rows = []
    for source, year in entries:
        revision = _find_revision(catalog, source, year)
        table = database.annual(revision, year)
        if table.get("basis") != "world":
            raise AdvancedAnalysisError(f"{source} {year} 不是可比较的跨国 MRIO 表")
        result = footprint(database, revision, year, table, country=country, sector=sector, demand=demand)
        rows.append(
            {
                "source": source,
                "year": year,
                "revision": revision,
                "unit": result["unit"],
                "countries": len(table.get("countries", [])),
                "sectors": len(table.get("codes", [])),
                "gross_output": result["gross_output"],
                "value_added": result["value_added"],
                "foreign_output": result["foreign_output"],
                "foreign_output_share": result["foreign_output_share"],
            }
        )
    return {
        "country": country,
        "sector": sector,
        "demand": demand,
        "rows": rows,
        "warning": "不同 MRIO 的国家、行业分类、价格和货币可能不同，金额只在各自单位内解释，横向比较优先使用份额和结构指标。",
    }
