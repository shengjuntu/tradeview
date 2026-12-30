"""Environmental satellite-account parsing and footprint calculations."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

import numpy as np
import pandas as pd

from . import advanced


class SatelliteAccountError(ValueError):
    """The satellite account is not compatible with the selected IO table."""


FORMAT = "tradeview-satellite-v1"
_ID = re.compile(r"[^a-z0-9_.-]+")
_ALIASES = {
    "code": ("code", "sector_code", "industry_code", "sector", "industry", "prd_use"),
    "name": ("name", "sector_name", "industry_name", "label", "description"),
    "country": ("country", "region", "economy", "geo", "origin"),
    "indicator": ("indicator", "metric", "account", "stressor", "extension"),
    "unit": ("unit", "units", "indicator_unit"),
    "value": ("value", "intensity", "factor", "coefficient", "amount"),
}


def _normal_header(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")


def _column(frame: pd.DataFrame, key: str) -> str | None:
    aliases = set(_ALIASES[key])
    for column in frame.columns:
        if _normal_header(column) in aliases:
            return column
    return None


def _indicator_id(value: Any) -> str:
    identifier = _ID.sub("_", str(value).strip().lower()).strip("_")
    if not identifier:
        raise SatelliteAccountError("环境指标名称不能为空")
    return identifier[:80]


def _read_frame(filename: str, payload: bytes) -> pd.DataFrame:
    name = Path(filename).name.lower()
    body = payload
    if name.endswith(".zip"):
        try:
            with ZipFile(io.BytesIO(payload)) as archive:
                candidates = [
                    info
                    for info in archive.infolist()
                    if not info.is_dir()
                    and Path(info.filename).suffix.lower() in {".csv", ".xlsx", ".xlsm", ".xls"}
                ]
                if len(candidates) != 1:
                    raise SatelliteAccountError("卫星账户 ZIP 需要恰好包含一个 CSV 或 XLSX 文件")
                filename = candidates[0].filename
                body = archive.read(candidates[0])
                name = filename.lower()
        except BadZipFile as exc:
            raise SatelliteAccountError("卫星账户 ZIP 文件损坏") from exc
    try:
        if name.endswith((".csv", ".txt")):
            return pd.read_csv(io.BytesIO(body))
        if name.endswith((".xlsx", ".xlsm", ".xls")):
            return pd.read_excel(io.BytesIO(body), sheet_name=0)
    except (OSError, ValueError, ImportError) as exc:
        raise SatelliteAccountError("无法读取环境卫星账户文件") from exc
    raise SatelliteAccountError("环境卫星账户只支持 CSV、XLSX 或包含单个表格的 ZIP")


def parse(filename: str, payload: bytes, table: dict[str, Any]) -> dict[str, Any]:
    frame = _read_frame(filename, payload)
    if frame.empty or len(frame) > 2_000_000:
        raise SatelliteAccountError("环境卫星账户没有数据或行数超过限制")
    frame = frame.dropna(how="all")
    code_column = _column(frame, "code")
    value_column = _column(frame, "value")
    indicator_column = _column(frame, "indicator")
    if not code_column or not value_column or not indicator_column:
        raise SatelliteAccountError(
            "环境卫星账户必须包含 sector_code、indicator、value 三列"
        )
    name_column = _column(frame, "name")
    country_column = _column(frame, "country")
    unit_column = _column(frame, "unit")
    base_codes = set(table.get("codes", []))
    base_countries = set(table.get("countries", []))
    world_table = bool(base_countries)
    rows = []
    seen = set()
    for row_number, record in enumerate(frame.to_dict("records"), start=2):
        code = str(record.get(code_column, "")).strip()
        indicator = _indicator_id(record.get(indicator_column, ""))
        country = str(record.get(country_column, "")).strip() if country_column else ""
        if not code or code.lower() == "nan":
            raise SatelliteAccountError(f"第 {row_number} 行缺少行业代码")
        if code not in base_codes:
            raise SatelliteAccountError(f"第 {row_number} 行行业代码 {code} 不属于当前投入产出表")
        if world_table and country not in base_countries:
            raise SatelliteAccountError(f"第 {row_number} 行经济体 {country} 不属于当前 MRIO 表")
        if not world_table and country:
            raise SatelliteAccountError("国内投入产出表的环境账户不能包含经济体列")
        try:
            value = float(record.get(value_column))
        except (TypeError, ValueError) as exc:
            raise SatelliteAccountError(f"第 {row_number} 行环境强度不是数字") from exc
        if not np.isfinite(value):
            raise SatelliteAccountError(f"第 {row_number} 行环境强度不是有限值")
        unit = str(record.get(unit_column, "")).strip() if unit_column else ""
        if not unit or unit.lower() == "nan":
            unit = "每单位总产出"
        key = (country, code, indicator)
        if key in seen:
            raise SatelliteAccountError(f"环境账户存在重复行 {country}/{code}/{indicator}")
        seen.add(key)
        name = str(record.get(name_column, "")).strip() if name_column else ""
        rows.append(
            {
                "country": country,
                "code": code,
                "name": "" if not name or name.lower() == "nan" else name,
                "indicator": indicator,
                "unit": unit,
                "value": value,
            }
        )
    if not rows:
        raise SatelliteAccountError("环境卫星账户没有有效数据")
    indicators = {}
    for row in rows:
        indicators.setdefault(row["indicator"], {"unit": row["unit"], "rows": 0})
        if indicators[row["indicator"]]["unit"] != row["unit"]:
            raise SatelliteAccountError(f"指标 {row['indicator']} 的单位不一致")
        indicators[row["indicator"]]["rows"] += 1
    return {
        "format": FORMAT,
        "base_revision": None,
        "year": table.get("year"),
        "world": world_table,
        "indicators": indicators,
        "rows": rows,
    }


def metadata(account: dict[str, Any], account_id: int | None = None) -> dict[str, Any]:
    return {
        "id": account_id,
        "format": account.get("format", FORMAT),
        "year": account.get("year"),
        "world": account.get("world", False),
        "indicators": account.get("indicators", {}),
        "rows": len(account.get("rows", [])),
        "validation": account.get("validation"),
    }


def _expected_keys(table: dict[str, Any]) -> list[tuple[str, str]]:
    countries = table.get("countries") or [""]
    return [(country, code) for country in countries for code in table.get("codes", [])]


def validation_report(account: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    expected = set(_expected_keys(table))
    missing = {}
    for indicator in account.get("indicators", {}):
        found = {
            (row.get("country", ""), row["code"])
            for row in account.get("rows", [])
            if row["indicator"] == indicator
        }
        absent = sorted(expected - found)
        if absent:
            missing[indicator] = [
                {"country": country, "sector_code": code} for country, code in absent
            ]
    return {
        "valid": not missing,
        "expected_rows_per_indicator": len(expected),
        "indicators": sorted(account.get("indicators", {})),
        "rows": len(account.get("rows", [])),
        "missing": missing,
        "message": "账户完整，可以用于足迹分析" if not missing else "部分指标缺少行业或经济体，无法计算完整足迹",
    }


def audit_report(account: dict[str, Any], table: dict[str, Any], source: dict[str, Any] | None = None) -> dict[str, Any]:
    """Summarize account coverage and factor ranges for an auditable import."""
    validation = validation_report(account, table)
    expected = validation["expected_rows_per_indicator"]
    rows = []
    world_table = bool(table.get("countries"))
    for indicator in validation["indicators"]:
        indicator_rows = [row for row in account.get("rows", []) if row["indicator"] == indicator]
        values = np.asarray([row["value"] for row in indicator_rows], dtype=float)
        countries = sorted({row.get("country", "") for row in indicator_rows if row.get("country", "")})
        sectors = sorted({row["code"] for row in indicator_rows})
        missing = validation["missing"].get(indicator, [])
        rows.append(
            {
                "indicator": indicator,
                "unit": account["indicators"][indicator]["unit"],
                "rows": len(indicator_rows),
                "expected_rows": expected,
                "coverage": len(indicator_rows) / expected if expected else None,
                "missing_rows": len(missing),
                "countries": len(countries) if world_table else 1,
                "sectors": len(sectors),
                "min": float(values.min()) if len(values) else None,
                "max": float(values.max()) if len(values) else None,
                "mean": float(values.mean()) if len(values) else None,
                "negative_values": int((values < 0).sum()) if len(values) else 0,
            }
        )
    warnings = []
    if not source:
        warnings.append("账户尚未绑定来源记录")
    if not validation["valid"]:
        warnings.append(validation["message"])
    return {
        "valid": validation["valid"],
        "ready": validation["valid"] and bool(source),
        "source_registered": bool(source),
        "source": source,
        "world": world_table,
        "expected_rows_per_indicator": expected,
        "indicators": rows,
        "rows": validation["rows"],
        "warnings": warnings,
        "message": "账户完整且来源已登记" if not warnings else "；".join(warnings),
    }


def template_csv(table: dict[str, Any]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    world_table = bool(table.get("countries"))
    header = ["sector_code", "sector_name"]
    if world_table:
        header.append("country")
    header.extend(["indicator", "unit", "value"])
    writer.writerow(header)
    samples = (("co2", "kg CO2e per output"), ("water", "m3 per output"))
    countries = table.get("countries") or [""]
    for indicator, unit in samples:
        for country in countries:
            for code, name in zip(table.get("codes", []), table.get("names", [])):
                values = [code, name]
                if world_table:
                    values.append(country)
                values.extend([indicator, unit, ""])
                writer.writerow(values)
    return output.getvalue().encode("utf-8-sig")


def _factor_map(account: dict[str, Any], indicator: str) -> tuple[dict[tuple[str, str], float], str]:
    if indicator not in account.get("indicators", {}):
        raise SatelliteAccountError("环境账户中没有所选指标")
    unit = account["indicators"][indicator]["unit"]
    values = {}
    for row in account.get("rows", []):
        if row["indicator"] == indicator:
            values[(row.get("country", ""), row["code"])] = float(row["value"])
    return values, unit


def environmental_footprint(
    database,
    revision: int,
    year: int,
    table: dict[str, Any],
    account: dict[str, Any],
    *,
    indicator: str,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = 1.0,
) -> dict[str, Any]:
    if demand <= 0 or not np.isfinite(demand):
        raise SatelliteAccountError("需求倍数须大于零")
    factors, unit = _factor_map(account, indicator)
    model = advanced._model(table, database, revision, year, country, sector, demand)
    if model.get("countries") is None:
        intensities = np.asarray(
            [factors.get(("", code)) for code in model["codes"]], dtype=object
        )
    else:
        intensities = np.asarray(
            [
                factors.get(tuple(code.split(":", 1)))
                for code in model["codes"]
            ],
            dtype=object,
        )
    if any(value is None for value in intensities):
        raise SatelliteAccountError("所选环境指标缺少部分行业或经济体强度")
    intensities = np.asarray(intensities, dtype=float)
    output = advanced._solve(model["technical"], model["demand_vector"])
    direct = float(intensities @ model["demand_vector"])
    total = float(intensities @ output)
    embodied = total - direct
    if model.get("countries") is None:
        rows = [
            {
                "code": code,
                "name": model["names"][index],
                "intensity": float(intensities[index]),
                "footprint": float(intensities[index] * output[index]),
            }
            for index, code in enumerate(model["codes"])
        ]
        rows.sort(key=lambda row: row["footprint"], reverse=True)
        foreign = None
    else:
        origin = model["origin"]
        rows = []
        for country_index, economy in enumerate(model["countries"]):
            mask = origin == country_index
            rows.append(
                {
                    "code": economy,
                    "name": economy,
                    "intensity": None,
                    "footprint": float((intensities * output)[mask].sum()),
                }
            )
        rows.sort(key=lambda row: row["footprint"], reverse=True)
        foreign = float((intensities * output)[origin != model["destination"]].sum())
    denominator = total
    cumulative = 0.0
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
        row["share"] = row["footprint"] / denominator if denominator else None
        cumulative += row["footprint"]
        row["cumulative_share"] = cumulative / denominator if denominator else None
    return {
        "revision": revision,
        "year": year,
        "indicator": indicator,
        "indicator_unit": unit,
        "country": country if model.get("countries") is not None else None,
        "sector": sector,
        "demand": demand,
        "direct": direct,
        "embodied": embodied,
        "total": total,
        "foreign": foreign,
        "foreign_share": foreign / total if foreign is not None and total else None,
        "rows": rows,
        "method": "satellite intensity × Leontief production footprint",
    }
