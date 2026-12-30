"""Reusable multi-year indicators for the input-output workbench."""

from __future__ import annotations

from math import isfinite
from typing import Any

from .analysis import import_share, sector
from .linkages import InsufficientData, analyse


METRICS = {
    "go": "总产出",
    "ii": "中间投入",
    "va": "增加值",
    "import_share": "进口投入占中间投入",
    "multiplier": "国内产出乘数",
    "export_share": "进口投入占出口额",
}


def metric_labels() -> dict[str, str]:
    return dict(METRICS)


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) else None


def _metric(table: dict[str, Any], code: str, metric: str) -> float | None:
    if code not in table.get("codes", []):
        return None
    index = table["codes"].index(code)
    if table.get("basis") == "import_use" and metric == "ii":
        return _finite(sector(table, code).get("listed_total"))
    if metric in {"go", "ii", "va"}:
        return _finite(table.get(metric, [None] * len(table["codes"]))[index])
    if metric == "import_share":
        return _finite(import_share(table, index))
    if metric in {"multiplier", "export_share"}:
        try:
            result = analyse(table, code)
        except (InsufficientData, ValueError):
            return None
        if metric == "multiplier":
            return _finite(result.get("multiplier"))
        return _finite((result.get("exports") or {}).get("share"))
    raise ValueError("不支持的年度指标")


def _version(catalog: dict[str, Any], revision: int) -> dict[str, Any]:
    for item in catalog.get("versions", []):
        if int(item["id"]) == int(revision):
            return item
    raise KeyError("版本不存在")


def _year_revisions(
    catalog: dict[str, Any], version: dict[str, Any]
) -> dict[int, int]:
    """Choose the newest stored revision per year, then pin the selected vintage."""
    selected: dict[int, int] = {}
    versions = sorted(
        (item for item in catalog.get("versions", []) if item["source"] == version["source"]),
        key=lambda item: int(item["id"]),
        reverse=True,
    )
    for item in versions:
        for year in item.get("years", []):
            selected.setdefault(int(year), int(item["id"]))
    for year in version.get("years", []):
        selected[int(year)] = int(version["id"])
    return selected


def build(
    database,
    revision: int,
    *,
    years: list[int] | None = None,
    codes: list[str] | None = None,
    metric: str = "go",
) -> dict[str, Any]:
    if metric not in METRICS:
        raise ValueError("年度指标必须是 go、ii、va、import_share、multiplier 或 export_share")
    catalog = database.catalog()
    version = _version(catalog, revision)
    selected = _year_revisions(catalog, version)
    if years is None:
        years = sorted(selected)
    years = sorted(dict.fromkeys(int(year) for year in years))
    if not years or len(years) > 30:
        raise ValueError("年度对比需要选择 1 到 30 个年份")
    missing = [year for year in years if year not in selected]
    if missing:
        raise ValueError("以下年份尚未入库：" + ", ".join(map(str, missing)))

    reference_year = max(years)
    reference = database.annual(selected[reference_year], reference_year)
    if reference.get("basis") in ("world", "china_processing"):
        raise ValueError("跨国表和出口加工分拆表请使用各自的专项分析")
    if reference.get("basis") == "import_use" and metric != "ii":
        raise ValueError("进口使用表暂只支持已列进口投入合计")
    available = list(reference.get("codes", []))
    if codes is None:
        codes = available[:8]
    codes = list(dict.fromkeys(str(code) for code in codes))
    if not codes or len(codes) > 20:
        raise ValueError("行业对比需要选择 1 到 20 个行业")

    series = []
    for code in codes:
        name = reference.get("names", [])[available.index(code)] if code in available else code
        series.append({"code": code, "name": name, "values": [], "reasons": []})
    year_rows = []
    for year in years:
        rev = selected[year]
        table = database.annual(rev, year)
        same_basis = table.get("basis") == reference.get("basis")
        same_unit = table.get("unit") == reference.get("unit")
        same_classification = table.get("classification") == reference.get("classification")
        reason = None
        if not same_basis or not same_unit or not same_classification:
            reason = "年份间的分类、计价或单位口径不同"
        year_rows.append(
            {
                "year": year,
                "revision": rev,
                "compatible": reason is None,
                "reason": reason,
            }
        )
        for item in series:
            value = None
            item_reason = reason
            if item["code"] not in table.get("codes", []):
                item_reason = "该年份没有此行业代码"
            elif reason is None:
                value = _metric(table, item["code"], metric)
                if value is None and metric in {"multiplier", "export_share"}:
                    item_reason = "该年份无法根据原表计算此指标"
            item["values"].append(value)
            item["reasons"].append(item_reason)

    return {
        "revision": int(revision),
        "source": version["source"],
        "metric": metric,
        "metric_label": "已列进口投入合计" if reference.get("basis") == "import_use" and metric == "ii" else METRICS[metric],
        "unit": reference.get("unit", "") if metric in {"go", "ii", "va"} else ("比例" if metric.endswith("share") else "倍数"),
        "years": year_rows,
        "series": series,
        "available_codes": available,
        "reference_year": reference_year,
    }
