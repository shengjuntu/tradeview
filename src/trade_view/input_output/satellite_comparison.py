"""Multi-year environmental satellite-account comparisons."""

from __future__ import annotations

from typing import Any

from . import satellite


def _selected_version(database, revision: int) -> dict[str, Any]:
    for version in database.catalog().get("versions", []):
        if int(version["id"]) == int(revision):
            return version
    raise ValueError("版本不存在")


def _account_candidates(database, selected: dict[str, Any]):
    catalog = database.catalog()
    versions = sorted(
        (item for item in catalog["versions"] if item["source"] == selected["source"]),
        key=lambda item: int(item["id"]),
        reverse=True,
    )
    result = {}
    for version in versions:
        for year in version.get("years", []):
            accounts = database.satellite_versions(version["id"], year)
            if accounts:
                result.setdefault(int(year), (int(version["id"]), accounts[0]["id"]))
    for year in selected.get("years", []):
        accounts = database.satellite_versions(selected["id"], year)
        if accounts:
            result[int(year)] = (int(selected["id"]), accounts[0]["id"])
    return result


def build(
    database,
    revision: int,
    *,
    indicator: str,
    years: list[int] | None = None,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = 1.0,
) -> dict[str, Any]:
    selected = _selected_version(database, revision)
    available = _account_candidates(database, selected)
    if years is None:
        years = sorted(available)
    years = sorted(dict.fromkeys(int(year) for year in years))
    if not years or len(years) > 30:
        raise ValueError("环境年度对比需要选择 1 到 30 个年份")
    missing = [year for year in years if year not in available]
    if missing:
        raise ValueError("以下年份没有已绑定的环境卫星账户：" + ", ".join(map(str, missing)))
    first_revision, first_account_id = available[years[0]]
    first_table = database.annual(first_revision, years[0])
    first_account, first_meta = database.satellite(first_revision, years[0], first_account_id)
    if indicator not in first_account.get("indicators", {}):
        raise ValueError("环境账户中没有所选指标")
    unit = first_account["indicators"][indicator]["unit"]
    series = {
        key: {"code": key, "name": label, "values": [], "reasons": []}
        for key, label in (
            ("direct", "直接足迹"),
            ("embodied", "间接足迹"),
            ("total", "总足迹"),
            ("foreign", "跨境足迹"),
        )
    }
    year_rows = []
    for year in years:
        base_revision, account_id = available[year]
        table = database.annual(base_revision, year)
        account, meta = database.satellite(base_revision, year, account_id)
        compatible = all(
            table.get(key) == first_table.get(key)
            for key in ("basis", "classification", "unit", "codes", "names")
        )
        reason = None if compatible else "年份间的分类、单位或行业编码不同"
        if account.get("indicators", {}).get(indicator, {}).get("unit") != unit:
            compatible = False
            reason = "环境指标单位在年份间不同"
        result = None
        if compatible:
            try:
                result = satellite.environmental_footprint(
                    database,
                    base_revision,
                    year,
                    table,
                    account,
                    indicator=indicator,
                    country=country,
                    sector=sector,
                    demand=demand,
                )
            except ValueError as exc:
                reason = str(exc)
        year_rows.append(
            {
                "year": year,
                "revision": base_revision,
                "satellite_id": meta["id"],
                "compatible": result is not None,
                "reason": reason,
            }
        )
        for key, item in series.items():
            item["values"].append(None if result is None else result.get(key))
            item["reasons"].append(reason)
    return {
        "revision": revision,
        "source": selected["source"],
        "indicator": indicator,
        "indicator_unit": unit,
        "country": country,
        "sector": sector,
        "demand": demand,
        "years": year_rows,
        "series": list(series.values()),
        "available_years": sorted(available),
        "method": "年度环境强度与 Leontief 足迹对比",
    }
