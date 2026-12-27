"""Grouped WWZ decomposition by exporting industry and first foreign destination."""

import io

import numpy as np
from scipy import linalg
from threadpoolctl import threadpool_limits

METHOD = "wwz-grouped-v1"
# The first two columns are independent controls read from the source table.
COLUMNS = (
    "intermediate_exports",
    "final_exports",
    "domestic_final",
    "domestic_intermediate",
    "returned_domestic",
    "foreign_final",
    "foreign_intermediate",
    "domestic_double",
    "foreign_double",
    "valuation",
)
LABELS = (
    "最终品出口中的本国增加值（境外吸收）",
    "中间品出口中的本国增加值（境外吸收）",
    "最终回到本国的本国增加值",
    "最终品出口中的外国增加值",
    "中间品出口中的外国增加值",
    "本国增加值的重复计算",
    "外国增加值的重复计算",
    "产品净税及原表估价调整",
)
ABS_TOL = {"icio": 1.0, "figaro": 0.02, "adb": 0.05}


def compile_exports(t, checkpoint=lambda: None):
    """One shared global factorization; only country by industry results are persisted."""
    with threadpool_limits(limits=2, user_api="blas"):
        return _compute(t, checkpoint)


def _compute(t, checkpoint):
    g, n = len(t.countries), len(t.sectors)
    size = n * g
    x = t.output
    scale = np.divide(1.0, x, out=np.zeros(size), where=x > 0)
    a = t.z * scale
    system = np.eye(size) - a
    factor = linalg.lu_factor(system, overwrite_a=True)
    y = t.final.sum(axis=2)
    intermediate = t.z.reshape(size, g, n).sum(axis=2)
    va = t.va * scale
    tax = t.taxes * scale
    origin_va = np.zeros((size, g))
    final_returning = np.zeros_like(y)
    final_abroad = y.sum(axis=1, keepdims=True) - y
    local_va = np.empty(size)
    local_final = np.empty(size)
    local_reexports = np.empty(size)
    for country in range(g):
        rows = slice(country * n, (country + 1) * n)
        home = np.eye(n) - a[rows, rows]
        origin_va[rows, country] = va[rows]
        final_returning[rows, country] = final_abroad[rows, country]
        final_abroad[rows, country] = 0
        foreign = np.arange(g) != country
        gross = (intermediate[rows][:, foreign] + y[rows][:, foreign]).sum(axis=1)
        local_va[rows] = linalg.solve(home.T, va[rows])
        local_final[rows], local_reexports[rows] = linalg.solve(
            home, np.column_stack((y[rows, country], gross))
        ).T
    checkpoint()
    content = linalg.lu_solve(factor, origin_va, trans=1)
    tax_content = linalg.lu_solve(factor, tax, trans=1)
    # Each RHS partitions final uses by final producer and place of absorption.
    abroad, returned, reexport = np.split(
        linalg.lu_solve(factor, np.column_stack((final_abroad, y, final_returning))),
        3,
        axis=1,
    )

    def shipments(flows, activity):
        return np.einsum("irj,rj->ir", flows, activity.reshape(g, n))

    blocks = {}
    for country in range(g):
        checkpoint()
        rows = slice(country * n, (country + 1) * n)
        flows = a[rows].reshape(n, g, n)

        domestic = content[rows, country, None]
        foreign = content[rows][:, np.arange(g) != country].sum(axis=1, keepdims=True)
        local = local_va[rows, None]
        inter, final = intermediate[rows], y[rows]
        amounts = np.stack(
            (
                inter,
                final,
                domestic * final,
                local * shipments(flows, abroad[:, country]),
                local * shipments(flows, returned[:, country]),
                foreign * final,
                foreign * shipments(flows, local_final),
                local * shipments(flows, reexport[:, country])
                + (domestic - local) * inter,
                foreign * shipments(flows, local_reexports),
                tax_content[rows, None] * (inter + final),
            ),
            axis=-1,
        )
        amounts[:, country] = 0  # domestic transactions do not cross a border
        if not np.isfinite(amounts).all():
            raise ValueError("出口分解出现非有限数，未保存")
        buf = io.BytesIO()
        np.savez_compressed(buf, amounts=amounts)
        blocks[country] = buf.getvalue()
    return blocks


def select(meta, exporter, partner, sector):
    countries = meta["countries"]
    if exporter not in countries:
        raise ValueError("请选择原表中的单个出口经济体")
    if partner == "ALL":
        selected = [c for c in countries if c != exporter]
    elif partner == "EU" and meta["eu"]:
        selected = [c for c in meta["eu"] if c != exporter]
    elif partner in countries and partner != exporter:
        selected = [partner]
    else:
        raise ValueError("请选择出口经济体以外的贸易伙伴")
    if sector != "ALL" and sector not in meta["codes"]:
        raise ValueError("此表没有所选出口行业")
    industries = (
        list(range(len(meta["codes"])))
        if sector == "ALL"
        else [meta["codes"].index(sector)]
    )
    return industries, [countries.index(p) for p in selected]


def result(meta, block, exporter, partner, sector):
    industries, partners = select(meta, exporter, partner, sector)
    with np.load(io.BytesIO(block), allow_pickle=False) as data:
        amounts = data["amounts"][np.ix_(industries, partners)].sum(axis=(0, 1))
    gross = float(amounts[:2].sum())
    total = float(amounts[2:].sum())
    gap = gross - total
    tolerance = ABS_TOL[meta["source"]] + 1e-5 * abs(gross)
    return {
        "state": "ready",
        "method": METHOD,
        "source": meta["source"],
        "unit": meta["unit"],
        "exporter": exporter,
        "partner": partner,
        "sector": sector,
        "intermediate_exports": float(amounts[0]),
        "final_exports": float(amounts[1]),
        "gross_exports": gross,
        "sum_components": total,
        "difference": gap,
        "tolerance": tolerance,
        "balanced": abs(gap) <= tolerance,
        "components": [
            {
                "code": code,
                "label": label,
                "amount": float(value),
                "per_100": float(100 * value / gross) if gross > 0 else None,
            }
            for code, label, value in zip(COLUMNS[2:], LABELS, amounts[2:])
        ],
    }
