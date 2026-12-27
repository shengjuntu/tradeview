"""Checked transcriptions of NBS yearbook tables, pinned to the original files."""

import json
from hashlib import sha256
from importlib.resources import files
from io import BytesIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np

SOURCE = "nbs-history"
EDITIONS = json.loads(
    files(__package__).joinpath("nbs_history.json").read_text(encoding="utf-8")
)
LIMIT = 8 * 1024**2


def entries():
    return {
        y: {
            "url": d["urls"][0],
            "urls": d["urls"],
            "homepage": d["urls"][0],
            "name": f"NBS-{y}.zip",
        }
        for y, d in EDITIONS.items()
    }


def descriptions():
    return {
        year: {
            "edition": d["edition"],
            "split": "split" in d,
            "industries": len(d["names"]),
            "urls": d["urls"],
            "coefficients": "complete" in d,
        }
        for year, d in EDITIONS.items()
    }


def filenames(year):
    return [u.rsplit("/", 1)[1] for u in EDITIONS[str(year)]["urls"]]


def bundle(year, parts):
    """Emit the same digest for different ZIP metadata and member order."""
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for name, part in zip(filenames(year), parts, strict=True):
            archive.writestr(ZipInfo(name), part)
    return out.getvalue()


def original(year, payload):
    names = filenames(year)
    try:
        with ZipFile(BytesIO(payload)) as archive:
            if sorted(archive.namelist()) != sorted(names):
                raise ValueError(f"{year} 年 ZIP 须恰好包含 " + "、".join(names))
            parts = []
            for name, digest in zip(names, EDITIONS[str(year)]["sha256"], strict=True):
                if archive.getinfo(name).file_size > LIMIT:
                    raise ValueError("年鉴文件过大")
                body = archive.read(name)
                if sha256(body).hexdigest() != digest:
                    raise ValueError(
                        f"{name} 与已核对的年鉴原件不符，请检查年份或修订版"
                    )
                parts.append(body)
    except (BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ValueError("请导入包含年鉴原件的未加密 ZIP") from exc
    return bundle(year, parts)


def _check(label, left, right, limit):
    gap = np.abs(left - right)
    if not np.all(np.isfinite(gap)) or np.max(gap) > limit + 1e-8:
        raise ValueError(f"年鉴的{label}未通过核对")
    return round(float(gap.max()), 9)


def _reported(values):
    return [float(v) if np.isfinite(v) else None for v in values]


def _coefficients(record, flows, go, year):
    """Compare only cells with published values. Competitive inverse excludes identity."""
    a = flows / go
    ident = np.eye(len(go))
    b = np.linalg.solve(ident - a, ident) - ident
    result = {}
    warnings = []
    for key, label, calc in (
        ("direct", "直接消耗系数", a),
        ("complete", "完全消耗系数", b),
    ):
        ref = np.asarray(record[key], dtype=float)
        valid = np.isfinite(ref)
        if ref.shape != a.shape or not valid.any():
            raise ValueError("年鉴系数表缺少可核验数值")
        tolerance = 1e-8 if year <= 2010 else 1e-5
        diff = np.abs(ref - calc)
        for i, j in np.argwhere(valid & (diff > tolerance)):
            # One printed outlier, retained for audit. Any new mismatch blocks import.
            if not (
                year == 2015
                and key == "complete"
                and (i, j) == (1, 10)
                and ref[i, j] == 0.042517
                and round(float(calc[i, j]), 6) == 0.329049
            ):
                raise ValueError(f"{label}与流量复算不符，行 {i + 1} 列 {j + 1}")
            warnings.append(
                {
                    "kind": label,
                    "row": record["names"][i],
                    "column": record["names"][j],
                    "published": float(ref[i, j]),
                    "computed": round(float(calc[i, j]), 6),
                }
            )
        result[key] = {
            "compared": int(valid.sum()),
            "missing": int((~valid).sum()),
            "passed": int((valid & (diff <= tolerance)).sum()),
            "max_gap": float(diff[valid].max()),
            "tolerance": tolerance,
        }
    return {**result, "warnings": warnings}


def compile_table(year):
    """Run after exact source authentication. No recognition of unseen editions."""
    r = EDITIONS[str(year)]
    n = len(r["names"])
    go, ii, va = (np.asarray(r[k], dtype=float) for k in ("go", "ii", "va"))
    basic = np.asarray(r["basic"], dtype=float)
    uses = np.asarray(r["uses"], dtype=float)
    z = np.nan_to_num(basic[:, :n])
    if not np.all(go > 0):
        raise ValueError("无效的行业总产出")
    gap = 0.00001 if year <= 2010 else 0.5
    _check("中间投入", z.sum(0), ii, gap)
    _check("中间使用", z.sum(1), basic[:, n], gap)
    _check("总产出", go, uses[:, -1], gap)
    _check("总投入", ii + va, go, gap)
    note = {
        "edition": r["edition"],
        "urls": r["urls"],
        "sha256": r["sha256"],
        "warnings": [],
        "reported": {"Total": [row[:n] for row in r["basic"]]},
        "flow_blanks": int(np.isnan(basic[:, :n]).sum()),
    }
    if "complete" in r:
        note.update(_coefficients(r, z, go, year))
    if "split" not in r:
        f = np.nan_to_num(uses)
        note["final_gap"] = _check(
            "最终使用分项",
            f[:, 4] + f[:, 7] + f[:, 8],
            f[:, 9],
            1 if year == 2002 else gap,
        )
        note["balance_gap"] = _check(
            "供需平衡",
            basic[:, n] + f[:, 9] - f[:, 10] + f[:, 11],
            go,
            1 if year == 2002 else gap,
        )
        matrix = {"Total": z.tolist()}
        final = {
            "Total": {
                k: _reported(uses[:, i])
                for k, i in (
                    ("最终消费", 4),
                    ("资本形成", 7),
                    ("出口", 8),
                    ("进口", 10),
                    ("其他", 11),
                )
            }
        }
        table = r["first"]
    else:
        split = np.asarray(r["split"], dtype=float)
        parts = {"Domestic": split[:n], "Imports": split[n + 1 : 2 * n + 1]}
        matrix = {}
        final = {}
        blank = 0
        for key, rows in parts.items():
            block = np.nan_to_num(rows[:, :n])
            blank += int(np.isnan(rows[:, :n]).sum())
            _check("分来源中间使用", block.sum(1), np.nan_to_num(rows[:, n]), gap)
            _check(
                "分来源中间投入",
                block.sum(0),
                split[n if key == "Domestic" else 2 * n + 1, :n],
                gap,
            )
            _check(
                "分来源最终使用",
                np.nansum(rows[:, n + 1 : n + 5], axis=1),
                np.nan_to_num(rows[:, n + 5]),
                gap,
            )
            matrix[key] = block.tolist()
            note["reported"][key] = [_reported(row[:n]) for row in rows]
            final[key] = {
                k: _reported(rows[:, n + 1 + i])
                for i, k in enumerate(("最终消费", "固定资本形成", "存货变动", "EXP"))
            }
        d, m = np.nan_to_num(parts["Domestic"]), np.nan_to_num(parts["Imports"])
        _check("国产产出", d[:, -1], go, 0.11)
        _check("国产品供需平衡", d[:, n] + d[:, n + 5], go, 0.11)
        _check(
            "进口品供需平衡", m[:, n] + m[:, n + 5], np.nan_to_num(uses[:, -2]), 0.11
        )
        # Reconstruct sector output from domestic final uses and intermediate flows.
        inverse_system = np.eye(n) - d[:, :n] / go
        implied = np.linalg.solve(inverse_system, d[:, n + 5])
        note["output_gap"] = _check("国产最终使用反推总产出", implied, go, 1)
        _check(
            "进口合计",
            m[:, -1 if year == 2017 else -2],
            np.nan_to_num(uses[:, -2]),
            0.11,
        )
        _check("出口", d[:, n + 4] + m[:, n + 4], np.nan_to_num(uses[:, -4]), 0.11)
        _check("最终使用", d[:, n + 5] + m[:, n + 5], uses[:, -3], 0.11)
        _check("分来源增加值", split[-2, :n], va, 0.11)
        _check("分来源总投入", split[-1, :n], go, 0.11)
        note.update(
            flow_blanks=blank,
            split_cells=n * n,
            split_gap=_check("国产加进口", d[:, :n] + m[:, :n], z, 0.11),
        )
        table = "3-21" if year == 2017 else "3-23"
    title = f"表 {table}"
    entry = {
        "codes": [f"S{i + 1:02d}" for i in range(n)],
        "names": list(r["names"]),
        "classification": f"年鉴 {n} 部门 · 分组 {r['group']}",
        "price": "当年生产者价格",
        "unit": "万元" if year <= 2010 else "亿元",
        "matrix": matrix,
        "final": final,
        "go": go.tolist(),
        "ii": ii.tolist(),
        "va": va.tolist(),
        "sheet": f"{year} 年投入产出表 · {title}",
        "coordinate_format": "nbs-history",
        "total_labels": {
            k: f"表 {r['first']} · {label}"
            for k, label in (
                ("go", "总投入"),
                ("ii", "中间投入合计"),
                ("va", "增加值合计"),
            )
        },
        "verification": note,
        "rounding": 0.1 if year >= 2012 else 0,
    }
    if year == 2017:
        entry["source_names"] = ["农林牧渔产品", *entry["names"][1:]]
    return entry
