"""Build a small, stable TradeView view on top of :mod:`pymrio`.

The existing input-output parsers are publisher-specific and intentionally keep
the original tables and their audit information.  This module is the bridge to
the common MRIO representation used by pymrio.  It only receives already
validated TradeView data, so a pymrio calculation never becomes the validation
gate for an imported source.
"""

from __future__ import annotations

from collections import OrderedDict
from threading import RLock
from typing import Any

import numpy as np
import pandas as pd

from .analysis import matrix as tradeview_matrix
from . import world


_CACHE: "OrderedDict[tuple[Any, ...], Any]" = OrderedDict()
_CACHE_LOCK = RLock()
_CACHE_SIZE = 4


def _pymrio():
    try:
        import pymrio
    except ImportError as exc:  # pragma: no cover - exercised in minimal installs
        raise RuntimeError(
            "pymrio 未安装，请执行 python -m pip install 'trade-view[mrio]'"
        ) from exc
    return pymrio


def backend_info() -> dict[str, Any]:
    try:
        module = _pymrio()
    except RuntimeError:
        return {"available": False, "name": "pymrio", "version": None}
    return {"available": True, "name": "pymrio", "version": module.__version__}


def _finite(values) -> np.ndarray:
    return np.nan_to_num(
        np.asarray(values, dtype=float), nan=0.0, posinf=0.0, neginf=0.0
    )


def _labels(regions: list[str], codes: list[str]) -> pd.MultiIndex:
    return pd.MultiIndex.from_product(
        [regions, codes], names=["region", "sector"]
    )


def _unit(index: pd.MultiIndex, value: str) -> pd.DataFrame:
    return pd.DataFrame({"unit": [value] * len(index)}, index=index)


def _domestic_system(table: dict[str, Any]):
    codes = list(table.get("row_codes", table["codes"]))
    names = list(table.get("row_names", table["names"]))
    columns = list(table["codes"])
    if codes != columns or len(codes) != len(names):
        raise ValueError("该投入产出表不是方阵，暂时无法生成标准矩阵")

    z = _finite(tradeview_matrix(table))
    if z.shape != (len(codes), len(codes)):
        raise ValueError("该投入产出表的中间流量不是方阵")

    # Pymrio's Y has a two-level column index.  Different national parsers use
    # different final-demand labels, so aggregate all origins into one region
    # while retaining the final-demand categories.
    categories: list[str] = []
    final_by_category: dict[str, np.ndarray] = {}
    for groups in table.get("final", {}).values():
        for category, values in groups.items():
            if category not in final_by_category:
                final_by_category[category] = np.zeros(len(codes), dtype=float)
                categories.append(category)
            final_by_category[category] += _finite(values)
    if not categories:
        categories = ["TOTAL"]
        final_by_category["TOTAL"] = np.zeros(len(codes), dtype=float)

    index = _labels(["CN"], codes)
    z_df = pd.DataFrame(z, index=index, columns=index)
    y_index = pd.MultiIndex.from_product(
        [["CN"], categories], names=["region", "category"]
    )
    y_df = pd.DataFrame(
        np.column_stack([final_by_category[c] for c in categories]),
        index=index,
        columns=y_index,
    )
    x = pd.DataFrame({"indout": _finite(table["go"])}, index=index)
    return _pymrio().IOSystem(
        Z=z_df,
        Y=y_df,
        x=x,
        unit=_unit(index, str(table.get("unit", ""))),
        year=table.get("year"),
        price=table.get("price"),
        system="IxI",
        name=str(table.get("source", "TradeView")),
    ), {"regions": ["CN"], "codes": codes, "names": names}


def _world_system(table: dict[str, Any], accounts):
    regions = list(accounts.countries)
    codes = list(accounts.sectors)
    index = _labels(regions, codes)
    final_codes = list(table.get("final_codes", world.FINAL.get(accounts.source, ())))
    if not final_codes:
        final_codes = [f"FD{i + 1}" for i in range(accounts.final.shape[2])]
    columns = pd.MultiIndex.from_product(
        [regions, final_codes], names=["region", "category"]
    )
    z_df = pd.DataFrame(_finite(accounts.z), index=index, columns=index)
    y_df = pd.DataFrame(
        _finite(accounts.final).reshape(len(index), len(columns)),
        index=index,
        columns=columns,
    )
    x = pd.DataFrame({"indout": _finite(accounts.output)}, index=index)
    return _pymrio().IOSystem(
        Z=z_df,
        Y=y_df,
        x=x,
        unit=_unit(index, str(table.get("unit", ""))),
        year=table.get("year"),
        price=table.get("price"),
        system="IxI",
        name=str(table.get("source", "TradeView")),
    ), {"regions": regions, "codes": codes, "names": list(accounts.names)}


def _calculate(io):
    io.calc_system()
    return io


def system_for(table: dict[str, Any], *, cache_key: tuple[Any, ...], accounts=None):
    """Return a calculated pymrio ``IOSystem`` and display metadata.

    ``accounts`` is only required for world/MRIO tables.  The small LRU cache
    keeps the matrix explorer responsive when it requests a summary followed by
    several windows of the same matrix.
    """
    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached is not None:
            _CACHE.move_to_end(cache_key)
            return cached
    if accounts is None:
        io, labels = _domestic_system(table)
    else:
        io, labels = _world_system(table, accounts)
    result = (_calculate(io), labels)
    with _CACHE_LOCK:
        _CACHE[cache_key] = result
        _CACHE.move_to_end(cache_key)
        while len(_CACHE) > _CACHE_SIZE:
            _CACHE.popitem(last=False)
    return result


def _axis_records(axis, names: list[str] | None = None) -> list[dict[str, Any]]:
    records = []
    for i, item in enumerate(axis):
        if isinstance(item, tuple):
            region, code = item[0], item[1]
            records.append(
                {
                    "index": i,
                    "region": str(region),
                    "code": str(code),
                    "label": str(names[i]) if names and i < len(names) else f"{region}_{code}",
                }
            )
        else:
            records.append(
                {
                    "index": i,
                    "region": "",
                    "code": str(item),
                    "label": str(names[i]) if names and i < len(names) else str(item),
                }
            )
    return records


def _frame(io, kind: str):
    if kind == "x":
        return io.x.iloc[:, 0].to_frame().T, True
    frame = getattr(io, kind, None)
    if frame is None:
        raise ValueError(f"pymrio 没有矩阵 {kind}")
    return frame, False


def matrix_window(
    io,
    labels: dict[str, Any],
    kind: str,
    row_start: int = 0,
    col_start: int = 0,
    row_limit: int = 32,
    col_limit: int = 32,
) -> dict[str, Any]:
    allowed = {"Z", "Y", "A", "L", "x"}
    if kind not in allowed:
        raise ValueError("矩阵类型必须是 Z、Y、A、L 或 x")
    frame, is_x = _frame(io, kind)
    rows = list(frame.index)
    cols = list(frame.columns)
    row_start = max(0, min(int(row_start), max(0, len(rows) - 1))) if rows else 0
    col_start = max(0, min(int(col_start), max(0, len(cols) - 1))) if cols else 0
    row_limit = max(1, min(int(row_limit), 128))
    col_limit = max(1, min(int(col_limit), 128))
    row_end = min(len(rows), row_start + row_limit)
    col_end = min(len(cols), col_start + col_limit)
    values = _finite(frame.iloc[row_start:row_end, col_start:col_end].to_numpy())
    row_names = labels.get("names") if len(rows) == len(labels.get("names", [])) else None
    row_records = _axis_records(rows[row_start:row_end], row_names[row_start:row_end] if row_names else None)
    col_records = _axis_records(cols[col_start:col_end], None)
    return {
        "matrix": kind,
        "shape": [int(frame.shape[0]), int(frame.shape[1])],
        "row_start": row_start,
        "column_start": col_start,
        "row_limit": row_limit,
        "column_limit": col_limit,
        "rows": row_records,
        "columns": col_records,
        "values": [[None if not np.isfinite(v) else float(v) for v in row] for row in values],
        "unit": str(io.unit.iloc[0, 0]) if io.unit is not None and not io.unit.empty else "",
    }


def summary(io, labels: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    multipliers = _finite(io.L).sum(axis=0)
    coefficients = _finite(io.A)
    output = _finite(io.x.iloc[:, 0].to_numpy())
    return {
        "backend": backend_info(),
        "shape": {"industries": int(io.Z.shape[0]), "final_demand": int(io.Y.shape[1])},
        "regions": labels.get("regions", []),
        "unit": str(table.get("unit", "")),
        "output_total": float(output.sum()),
        "output_max": float(output.max()) if output.size else 0.0,
        "technical_coefficient_max": float(coefficients.max()) if coefficients.size else 0.0,
        "multiplier_min": float(multipliers.min()) if multipliers.size else 0.0,
        "multiplier_max": float(multipliers.max()) if multipliers.size else 0.0,
        "available_matrices": ["Z", "Y", "A", "L", "x"],
        "method": "pymrio.IOSystem.calc_system",
    }
