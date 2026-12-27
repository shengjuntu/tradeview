"""Production lengths and relative GVC position by economy and industry (WWYZ, 2017)."""

import warnings

import numpy as np
from scipy import linalg
from threadpoolctl import threadpool_limits

METHOD = "wwyz-va-v1"


def compatible(reference, other):
    """Only compare like-for-like annual releases, retaining each revision separately."""
    return all(
        reference[key] == other[key]
        for key in (
            "source",
            "unit",
            "countries",
            "source_codes",
            "codes",
            "names",
            "final_codes",
        )
    )


def _lengths(system, cross, local, demand, country_index, backward):
    """Apply the same path accounting in either direction, without building B or B²."""

    def global_solve(rhs):
        return linalg.lu_solve(system, rhs, trans=int(backward))

    def domestic_solve(rhs):
        return np.concatenate(
            [
                linalg.lu_solve(factor, part, trans=int(backward))
                for factor, part in zip(local, np.split(rhs, len(local)))
            ]
        )

    # All paths, then just those containing a cross-border intermediate sale.
    # B-L = L F B. Marking one stage on either side of the first border
    # gives L² F B + L F B² = B²-L² (reversed for backward paths).
    foreign = cross.T if backward else cross
    mass = global_solve(demand)
    stages = global_solve(mass)
    border_flow = foreign @ mass
    shared = domestic_solve(border_flow)
    before = domestic_solve(shared)
    after = domestic_solve(foreign @ stages)
    crossings = global_solve(border_flow)
    # A path can return home. Count actual stages outside the reference
    # economy by marking only those sectors, including repeated foreign visits.
    other = country_index[:, None] != np.arange(len(local))
    abroad = global_solve(other * mass[:, None])[np.arange(len(mass)), country_index]
    local_mass = domestic_solve(demand)
    if not (
        np.allclose(shared + local_mass, mass, rtol=1e-8, atol=1e-8)
        and np.allclose(
            before + after + domestic_solve(local_mass), stages, rtol=1e-8, atol=1e-8
        )
    ):
        raise ValueError("国内与跨境生产环节加总未通过核对")
    return np.column_stack((mass, stages, shared, before, after, abroad, crossings))


def _indicators(row, weight, backward):
    mass, stages, shared, before, after, abroad, crossings = row.tolist()
    result = {
        "total": None,
        "total_abroad": None,
        "gvc": None,
        "home": None,
        "abroad": None,
        "before": None,
        "after": None,
        "crossings": None,
        "reason": None,
    }
    if weight <= 0 or mass <= 0:
        result["reason"] = "行业净最终用途非正" if backward else "行业增加值或产出非正"
        return result
    if stages < mass * (1 - 1e-8) or min(abroad, stages - abroad) < -1e-8 * mass:
        result["reason"] = "净流量使平均长度超出可解释范围"
        return result
    result.update(total=stages / mass, total_abroad=abroad / mass)
    if shared <= 1e-12 * mass:
        result["reason"] = "缺少正的跨境中间投入权重"
        return result
    home = before + after - abroad
    if (
        min(before, after, home, abroad, crossings) < (1 - 1e-8) * shared
        or crossings > before + after - shared + 1e-8 * shared
    ):
        result["reason"] = "净流量使跨境长度超出可解释范围"
        return result
    if backward:
        # Display in chronological order, around the last border before final production.
        before, after = after, before
    result.update(
        gvc=(before + after) / shared,
        home=home / shared,
        abroad=abroad / shared,
        before=before / shared,
        after=after / shared,
        crossings=crossings / shared,
    )
    return result


def calculate(accounts, checkpoint=lambda: None):
    """Return one row per country-sector in original order. World tables only."""
    t = accounts
    n, g = len(t.sectors), len(t.countries)
    size = g * n
    y = t.final.sum(axis=(1, 2))
    if (
        t.z.shape != (size, size)
        or t.output.shape != (size,)
        or not all(np.isfinite(v).all() for v in (t.z, t.va, t.output, y))
        or np.any(t.output < 0)
    ):
        raise ValueError("生产长度所需的原表金额或维度有误")
    scale = np.divide(1.0, t.output, out=np.zeros(size), where=t.output > 0)
    va = t.va * scale
    cross = t.z * scale
    country_index = np.repeat(np.arange(g), n)
    with threadpool_limits(limits=2, user_api="blas"), warnings.catch_warnings():
        warnings.simplefilter("error", linalg.LinAlgWarning)
        try:
            system = linalg.lu_factor(np.eye(size) - cross, overwrite_a=True)
            local = []
            for i in range(g):
                region = slice(i * n, (i + 1) * n)
                local.append(linalg.lu_factor(np.eye(n) - cross[region, region]))
                cross[region, region] = 0
            checkpoint()
            forward = _lengths(system, cross, local, y, country_index, False)
            checkpoint()
            backward = _lengths(system, cross, local, va, country_index, True)
        except (linalg.LinAlgError, linalg.LinAlgWarning) as exc:
            raise ValueError("生产长度所需的投入系数系统不可解") from exc
    if not (np.isfinite(forward).all() and np.isfinite(backward).all()):
        raise ValueError("生产长度求解出现非有限数")
    # Summing the weighted paths by start and end must recover the same totals.
    if not np.allclose(
        va @ forward[:, [0, 1, 2, 6]],
        y @ backward[:, [0, 1, 2, 6]],
        rtol=1e-8,
        atol=1e-8,
    ) or not np.isclose(
        va @ (forward[:, 3] + forward[:, 4]),
        y @ (backward[:, 3] + backward[:, 4]),
        rtol=1e-8,
        atol=1e-8,
    ):
        raise ValueError("全球前向与后向生产路径未通过核对")
    rows = []
    for i in range(size):
        f = _indicators(forward[i], t.va[i], False)
        b = _indicators(backward[i], y[i], True)
        if t.output[i] == 0:
            f["reason"] = b["reason"] = "行业总产出为零"
        ratio = f["gvc"] / b["gvc"] if f["gvc"] and b["gvc"] else None
        rows.append({"forward": f, "backward": b, "position": ratio})
    return rows
