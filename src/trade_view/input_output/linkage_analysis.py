"""Basic backward and forward industry linkage indicators."""

from __future__ import annotations

from typing import Any

import numpy as np

from .analysis import matrix


class LinkageAnalysisError(ValueError):
    """The selected table cannot support stable linkage indicators."""


def _stable_inverse(values: np.ndarray, label: str) -> np.ndarray:
    system = np.eye(values.shape[0]) - values
    try:
        if np.linalg.cond(system) > 1e10:
            raise LinkageAnalysisError(f"{label}矩阵接近奇异，无法稳定求解")
        result = np.linalg.solve(system, np.eye(values.shape[0]))
    except np.linalg.LinAlgError as exc:
        raise LinkageAnalysisError(f"{label}矩阵无法求解") from exc
    if not np.all(np.isfinite(result)):
        raise LinkageAnalysisError(f"{label}逆矩阵包含非有限值")
    return result


def calculate(table: dict[str, Any], basis: str = "total") -> dict[str, Any]:
    if table.get("basis") in ("world", "china_processing", "import_use"):
        raise LinkageAnalysisError("当前原表不支持基础产业关联分析")
    if basis not in {"total", "domestic"}:
        raise LinkageAnalysisError("矩阵口径必须是 total 或 domestic")
    if basis == "domestic":
        if "Domestic" not in table.get("matrix", {}):
            raise LinkageAnalysisError("当前原表没有单列国产中间流量")
        z = np.asarray(table["matrix"]["Domestic"], dtype=float)
    else:
        z = np.asarray(matrix(table), dtype=float)
    codes = list(table.get("codes", []))
    names = list(table.get("names", []))
    output = np.asarray(table.get("go", []), dtype=float)
    n = len(codes)
    if z.shape != (n, n) or output.shape != (n,):
        raise LinkageAnalysisError("产业关联分析需要方阵中间流量和完整总产出")
    if not np.all(np.isfinite(z)) or not np.all(np.isfinite(output)):
        raise LinkageAnalysisError("原表含缺失或非有限金额")
    live = output > 0
    if live.sum() < 2:
        raise LinkageAnalysisError("可计算的正产出行业不足")
    if np.any(z[~live, :] != 0) or np.any(z[:, ~live] != 0):
        raise LinkageAnalysisError("零产出行业存在中间流量")
    active = np.flatnonzero(live)
    z_active = z[np.ix_(live, live)]
    x = output[live]
    # A uses the purchasing industry's output as the column denominator.
    technical = z_active / x[np.newaxis, :]
    # G uses the supplying industry's output as the row denominator.
    allocation = z_active / x[:, np.newaxis]
    leontief = _stable_inverse(technical, "投入系数")
    ghosh = _stable_inverse(allocation, "分配系数")
    backward_direct = technical.sum(axis=0)
    backward_total = leontief.sum(axis=0)
    forward_direct = allocation.sum(axis=1)
    forward_total = ghosh.sum(axis=1)
    backward_average = float(backward_total.mean())
    forward_average = float(forward_total.mean())
    if backward_average == 0 or forward_average == 0:
        raise LinkageAnalysisError("产业关联总量无法归一化")
    rows = []
    for pos, index in enumerate(active):
        backward_index = float(backward_total[pos] / backward_average)
        forward_index = float(forward_total[pos] / forward_average)
        rows.append(
            {
                "code": codes[index],
                "name": names[index],
                "backward_direct": float(backward_direct[pos]),
                "backward_total": float(backward_total[pos]),
                "backward_index": backward_index,
                "forward_direct": float(forward_direct[pos]),
                "forward_total": float(forward_total[pos]),
                "forward_index": forward_index,
                "key_sector": backward_index >= 1 and forward_index >= 1,
            }
        )
    rows.sort(key=lambda row: (row["backward_index"] + row["forward_index"], row["code"]), reverse=True)
    return {
        "basis": basis,
        "unit": table.get("unit", ""),
        "method": "Rasmussen-Hirschman normalized backward and forward linkages",
        "shape": [int(active.size), int(active.size)],
        "averages": {
            "backward_total": backward_average,
            "forward_total": forward_average,
        },
        "rows": rows,
        "key_sectors": [row["code"] for row in rows if row["key_sector"]],
        "warning": "前向指标使用 Ghosh 分配系数，适合做结构筛查，不等同于因果冲击预测。",
    }
