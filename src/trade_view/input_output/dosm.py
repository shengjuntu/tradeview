"""Malaysia, DOSM commodity tables. Validate the publisher's T8 and T9 independently."""

import json
from importlib.resources import files

import numpy as np
from threadpoolctl import threadpool_limits

from .national import rows
from .parse import table

LABELS = json.loads(files(__package__).joinpath("dosm_labels.json").read_text("utf-8"))
SHEETS = ("T6_ABSORP CXC", "T7_IMPORT CXC", "T8 INPUT COEFF CXC ", "T9_INVERSE CXC")
MONEY_TOL = 1e-4  # RM'000
RATE_TOL = 1e-9


def _check(actual, control, title, tol=MONEY_TOL):
    delta = np.abs(actual - control)
    if not np.isfinite(delta).all() or delta.max() > tol:
        raise ValueError(f"马来西亚原表{title}未通过核对")
    return float(delta.max())


def _numeric(values):
    a = np.asarray(values, dtype=float)
    if not np.isfinite(a).all():
        raise ValueError("马来西亚原表存在空值或非数值")
    return a


def _label(v):
    return " ".join(str(v).split())


def malaysia(book, year):
    menu = rows(book, f"List Table {year}")
    if f"List of Input-Output Tables {year}:" not in {_label(a) for a in menu[1][:2]}:
        raise ValueError("马来西亚投入产出表年份不符")
    for n, origin in ((6, "Domestic Production"), (7, "Imports")):
        title = _label(menu[3 * n + 1][2])
        if (
            title
            != f"{origin} at Basic Prices, Commodity by Commodity (RM’000), {year}"
        ):
            raise ValueError("需要马来西亚基本价格产品表，单位为千林吉特")
    grids = [rows(book, name) for name in SHEETS]
    d, m, c, inv = grids
    codes = list(range(1, 125))
    for k, g in enumerate(grids):
        idx = 126 if k == 3 else 135
        if (
            list(g[1][2:126]) != codes
            or [r[0] for r in g[2:126]] != codes
            or [_label(r[idx]) for r in g[2:126]] != [v[0] for v in LABELS]
            or g[0][2:126] != d[0][2:126]
        ):
            raise ValueError("T6 至 T9 的产品名称或行列顺序不符")
    if any(
        _label(d[i][135]) != label
        for i, label in (
            (130, "Imported Commodities"),
            (131, "Taxes on Products"),
            (132, "Subsidies on Products"),
            (133, "Gross Value Added"),
            (139, "TOTAL OUTPUT"),
        )
    ):
        raise ValueError("马来西亚工作簿的投入汇总行与发布版不一致")
    t = table(
        [v[1] for v in LABELS],
        [str(i) for i in codes],
        list(range(3, 127)),
        "T6 / T7",
        "千林吉特",
        "当年基本价格",
        "马来西亚 DOSM · 124 类产品 × 产品",
    )
    t["sheets"] = {"Domestic": SHEETS[0], "Imports": SHEETS[1]}
    t["source_names"] = [v[0] for v in LABELS]
    t["rows"] = {"ii": 127, "va": 134, "go": 140}
    sums = []
    for origin, g in zip(("Domestic", "Imports"), (d, m)):
        if list(g[1][126:135]) != list(range(125, 134)) or any(
            not _label(g[0][i]).endswith(name)
            for i, name in (
                (127, "Private Consumption"),
                (128, "Government Consumption"),
                (129, "Gross Fixed Capital Formation"),
                (130, "Changes in Inventories"),
                (132, "Exports"),
            )
        ):
            raise ValueError("马来西亚最终用途列不符")
        a = _numeric([r[2:135] for r in g[2:126]])
        z = a[:, :124]
        subtotal = _numeric(g[126][2:126])
        _check(z.sum(0), subtotal, "中间投入列合计")
        _check(z.sum(1), a[:, 124], "中间使用行合计")
        _check(a[:, 125:129].sum(1), a[:, 129], "国内最终使用")
        _check(a[:, 129] + a[:, 130], a[:, 131], "最终使用")
        _check(a[:, 124] + a[:, 131], a[:, 132], "总使用")
        t["rows"][origin] = list(range(3, 127))
        t["matrix"][origin] = z.tolist()
        t["final"][origin] = {
            k: a[:, j].tolist()
            for j, k in (
                (125, "CONS_h"),
                (126, "CONS_g"),
                (127, "GFCF"),
                (128, "INVEN"),
                (130, "EXP"),
            )
        }
        sums.append(subtotal)
    _check(sums[1], _numeric(d[130][2:126]), "T7 进口投入与 T6 进口行")
    ii = sums[0] + sums[1]
    taxes, subsidy, va, output = (_numeric(d[i][2:126]) for i in (131, 132, 133, 139))
    if (output <= 0).any():
        raise ValueError("马来西亚产品总产出须为正")
    _check(ii + taxes - subsidy + va, output, "投入与总产出")
    _check(_numeric([r[134] for r in d[2:126]]), output, "国产总使用与总产出")
    t.update(ii=ii.tolist(), va=va.tolist(), go=output.tolist())
    # T9 is a domestic inverse. Adding T7 to T6 here would overstate local output.
    A = np.asarray(t["matrix"]["Domestic"]) / output
    control_a = _numeric([r[2:126] for r in c[2:126]])
    control_b = _numeric([r[2:126] for r in inv[2:126]])
    a_error = _check(A, control_a, "T8 直接消耗系数", RATE_TOL)
    with threadpool_limits(limits=1, user_api="blas"):
        try:
            B = np.linalg.solve(np.eye(len(codes)) - A, np.eye(len(codes)))
        except np.linalg.LinAlgError as e:
            raise ValueError("马来西亚国产投入矩阵不可解") from e
    b_error = _check(B, control_b, "T9 国内逆矩阵", RATE_TOL)
    benchmark = control_b.sum(0)
    _check(benchmark, _numeric(inv[126][2:126]), "T9 列合计", RATE_TOL)
    t["benchmark"] = {
        "coefficient_error": a_error,
        "inverse_error": b_error,
        "cells_per_matrix": int(A.size),
        "tolerance": RATE_TOL,
        "multipliers": benchmark.tolist(),
    }
    return {year: t}
