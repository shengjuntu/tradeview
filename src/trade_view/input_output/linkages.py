"""Domestic Leontief scenarios and HIY import content, in the original table's units."""

from math import isfinite

import numpy as np


class InsufficientData(ValueError):
    """The selected table cannot support this calculation."""


def array(values, shape, label):
    result = np.asarray(values, dtype=float)
    if result.shape != shape or not np.all(np.isfinite(result)):
        raise InsufficientData(f"{label}的维度不一致或包含缺值")
    return result


def analyse(t, code, demand=1.0):
    if not isfinite(demand) or not 0 < demand <= 1e12:
        raise ValueError("新增最终需求须大于零，且不超过一万亿个原表单位")
    codes = t["codes"]
    j = codes.index(code)
    n = len(codes)
    if "Domestic" not in t["matrix"]:
        raise InsufficientData("这张表没有单列国产中间投入，无法计算国内带动。")
    d = array(t["matrix"]["Domestic"], (n, n), "国产投入")
    x = array(t["go"], (n,), "总产出")
    if np.any(x < 0):
        raise InsufficientData("总产出出现负数")
    live = x > 0
    if not live[j]:
        raise InsufficientData("所选行业当年总产出为零")
    if np.any(d[~live, :] != 0) or np.any(d[:, ~live] != 0):
        raise InsufficientData("零产出行业存在国产流量，无法构造可比系数")
    coeff = d[np.ix_(live, live)] / x[live]
    ident = np.eye(live.sum())
    system = ident - coeff
    try:
        radius = float(np.max(np.abs(np.linalg.eigvals(coeff))))
        if radius >= 1 - 1e-10 or np.linalg.cond(system) > 1e10:
            raise InsufficientData("国内投入系数不满足稳定求解条件")
        unit = (np.flatnonzero(live) == j).astype(float)
        output = np.linalg.solve(system, unit)
    except np.linalg.LinAlgError as exc:
        raise InsufficientData("国内投入系数矩阵无法求解") from exc
    if not np.allclose(system @ output, unit, rtol=1e-9, atol=1e-9):
        raise InsufficientData("国内产出方程未通过残差核对")
    first = coeff @ unit
    later = output - unit - first
    active_indices = np.flatnonzero(live)
    rows = [
        {
            "code": codes[k],
            "name": t["names"][k],
            "initial": float(unit[pos] * demand),
            "first": float(first[pos] * demand),
            "later": float(later[pos] * demand),
            "total": float(output[pos] * demand),
        }
        for pos, k in enumerate(active_indices)
    ]
    rows.sort(key=lambda r: r["total"], reverse=True)
    result = {
        "unit": t["unit"],
        "demand": demand,
        "multiplier": float(output.sum()),
        "first": float(first.sum() * demand),
        "later": float(later.sum() * demand),
        "total": float(output.sum() * demand),
        "industries": rows,
        "inactive": [codes[k] for k in np.flatnonzero(~live)],
        "exports": None,
    }
    try:
        exp = t.get("final", {}).get("Domestic", {}).get("EXP")
        if exp is None or exp[j] is None:
            raise InsufficientData("缺少该行业国内生产的出口额")
        e = float(exp[j])
        if not isfinite(e) or e < 0:
            raise InsufficientData("该行业的国内生产出口额缺失或为负")
        if "Imports" in t["matrix"]:
            m = array(t["matrix"]["Imports"], (n, n), "进口中间投入")
            # All import rows count, even products with no domestic production.
            if np.any(m[:, ~live] != 0):
                raise InsufficientData("零产出行业存在进口中间投入")
            totals = m.sum(axis=0)
        elif "import_inputs" in t:
            totals = array(t["import_inputs"], (n,), "进口中间投入合计")
            if np.any(totals[~live] != 0):
                raise InsufficientData("零产出行业存在进口中间投入")
        else:
            raise InsufficientData("缺少进口中间投入数据")
        intensity = totals[live] / x[live]
        direct = float(intensity @ unit)
        indirect = float(intensity @ (output - unit))
        result["exports"] = {
            "base": e,
            "direct": direct * e,
            "indirect": indirect * e,
            "total": (direct + indirect) * e,
            "share": direct + indirect if e > 0 else None,
        }
    except InsufficientData as exc:
        result["export_reason"] = str(exc)
    if "benchmark" in t:
        ref = t["benchmark"]
        published = ref["multipliers"][j]
        result["benchmark"] = {k: v for k, v in ref.items() if k != "multipliers"}
        result["benchmark"].update(
            published_multiplier=published, difference=result["multiplier"] - published
        )
    return result
