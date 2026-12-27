"""Flows use supplying industries as rows and using industries as columns."""

from openpyxl.utils import get_column_letter

from .parse import signed_sum


def ratio(value, denominator):
    return (
        value / denominator
        if value is not None and denominator not in (None, 0)
        else None
    )


def matrix(t):
    if len(t["matrix"]) == 1:
        return next(iter(t["matrix"].values()))
    return [
        [signed_sum([d, m]) for d, m in zip(dr, mr)]
        for dr, mr in zip(t["matrix"]["Domestic"], t["matrix"]["Imports"])
    ]


def location(t, i, j):
    if t.get("coordinate_format") == "nbs-history":
        return f"{t['sheet']} · {t['names'][i]} 行 / {t['names'][j]} 列"
    if t.get("coordinate_format") == "nesdc-long":
        return f"{t['sheet']}!C{t['source_rows'][i][j]}"
    if t.get("coordinate_format") == "json-stat":
        return f"DOM + IMP · prd_ava={t['codes'][i]} / prd_use={t['codes'][j]}"
    if "printed" in t:
        return f"表 3-21 · {t['names'][i]} 行 / {t['names'][j]} 列"
    column = get_column_letter(t["cols"][j])
    if "sheets" in t:
        return " + ".join(
            f"{t['sheets'][o]}!{column}{t['rows'][o][i]}" for o in t["matrix"]
        )
    return (
        t["sheet"]
        + " · "
        + " + ".join(column + str(t["rows"][o][i]) for o in t["matrix"])
    )


def import_share(t, j):
    if "import_inputs" in t:
        return ratio(t["import_inputs"][j], t["ii"][j])
    if "Imports" not in t["matrix"]:
        return None
    return ratio(signed_sum([r[j] for r in t["matrix"]["Imports"]]), t["ii"][j])


def sector(t, code):
    if t.get("basis") == "import_use":
        from .bea import industry_use

        return industry_use(t, code)
    i = t["codes"].index(code)
    z = matrix(t)
    industry_sales = signed_sum(z[i])

    def item(k, amount, denom, row, col):
        return {
            "code": t["codes"][k],
            "name": t["names"][k],
            "amount": amount,
            "share": ratio(amount, denom),
            "coefficient": ratio(amount, t["go"][col]),
            "cell": location(t, row, col),
        }

    suppliers = [item(k, r[i], t["ii"][i], k, i) for k, r in enumerate(z)]
    buyers = [item(k, v, industry_sales, i, k) for k, v in enumerate(z[i])]

    def order(record):
        return (record["amount"] is not None, record["amount"] or 0)

    final = {
        origin: {k: v[i] for k, v in groups.items()}
        for origin, groups in t["final"].items()
    }

    def total_cell(key):
        if "benchmark" in t:
            col = get_column_letter(t["cols"][i])
            return (
                f"T6!{col}127 + T7!{col}127"
                if key == "ii"
                else f"T6!{col}{t['rows'][key]}"
            )
        if key in t.get("total_labels", {}):
            return t["total_labels"][key] + " · " + t["codes"][i]
        if t.get("coordinate_format") == "json-stat":
            field = {"ii": "CPA_TOTAL", "va": "B1G", "go": "P1"}[key]
            return f"TOTAL · prd_ava={field} / prd_use={code}"
        if "printed" in t:
            return (
                "表 3-22 · 总产出列"
                if key == "go"
                else "表 3-21 · "
                + {"ii": "中间投入合计", "va": "增加值合计"}[key]
                + "行"
            )
        if key == "go" and "go_col" in t:
            return get_column_letter(t["go_col"]) + str(t["rows"]["Total"][i])
        return get_column_letter(t["cols"][i]) + str(t["rows"][key])

    return {
        **({"source_name": t["source_names"][i]} if "source_names" in t else {}),
        "ii": t["ii"][i],
        "va": t["va"][i],
        "go": t["go"][i],
        "import_share": import_share(t, i),
        "total_cells": {k: total_cell(k) for k in ("ii", "go", "va")},
        "final": final,
        "suppliers": sorted(suppliers, key=order, reverse=True),
        "buyers": sorted(buyers, key=order, reverse=True),
    }


def validate(t):
    if t.get("basis") == "import_use":
        # The parser reconciles commodity rows and the separate national reconciliation sheet.
        return
    z = matrix(t)
    n = len(t["codes"])
    if len(z) != n or any(len(row) != n for row in z):
        raise ValueError("行业行列不齐")
    diffs = []
    for j, total in enumerate(t["ii"]):
        computed = signed_sum([r[j] for r in z])
        if computed is not None and "import_inputs" in t:
            computed = signed_sum([computed, t["import_inputs"][j]])
        if total is not None and computed is not None:
            diffs.append(abs(computed - total))
            if abs(computed - total) > max(
                (n + 1) * t.get("rounding", 0.1 if "printed" in t else 0) / 2,
                0.01,
                abs(total) * 1e-6,
            ):
                raise ValueError(f"中间投入合计未通过核对：{t['codes'][j]}")
    if not diffs:
        raise ValueError("没有可核对的行业投入合计")
    t["checks"] = {"columns": len(diffs), "max_absolute_difference": max(diffs)}
