"""China export processing. Keep both production regimes in one domestic system."""

import csv
import hashlib
import io
import json
import re
from importlib.resources import files
from pathlib import PurePosixPath
from zipfile import ZipFile

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from . import world
from .catalog import EXTENDED, WORLD_FILES

SOURCE = "icio-cn-2021"
SOURCES = (SOURCE, EXTENDED)
SCHEMA = json.loads(files(__package__).joinpath("icio2026.json").read_text("utf-8"))
BASIS = "china_processing"
METHOD = "dual-domestic-1"
REGIMES = ("CN1", "CN2")
# OECD ICIO 2021, Annexes D and E. Use the actual 2021 codes for file coordinates.
CODES = [
    "01T02",
    "03",
    "05T06",
    "07T08",
    "09",
    "10T12",
    "13T15",
    "16",
    "17T18",
    "19",
    "20",
    "21",
    "22",
    "23",
    "24",
    "25",
    "26",
    "27",
    "28",
    "29",
    "30",
    "31T33",
    "35",
    "36T39",
    "41T43",
    "45T47",
    "49",
    "50",
    "51",
    "52",
    "53",
    "55T56",
    "58T60",
    "61",
    "62T63",
    "64T66",
    "68",
    "69T75",
    "77T82",
    "84",
    "85",
    "86T88",
    "90T93",
    "94T96",
    "97T98",
]
LABEL_IDS = [
    "A01_02",
    "A03",
    "B05_06",
    "B07_08",
    "B09",
    "C10T12",
    "C13T15",
    "C16",
    "C17_18",
    "C19",
    "C20",
    "C21",
    "C22",
    "C23",
    "C24",
    "C25",
    "C26",
    "C27",
    "C28",
    "C29",
    "C30",
    "C31T33",
    "D",
    "E",
    "F",
    "G",
    "H49",
    "H50",
    "H51",
    "H52",
    "H53",
    "I",
    "J58T60",
    "J61",
    "J62_63",
    "K",
    "L",
    "M",
    "N",
    "O",
    "P",
    "Q",
    "R",
    "S",
    "T",
]
AREAS = [
    "AUS",
    "AUT",
    "BEL",
    "CAN",
    "CHL",
    "COL",
    "CRI",
    "CZE",
    "DNK",
    "EST",
    "FIN",
    "FRA",
    "DEU",
    "GRC",
    "HUN",
    "ISL",
    "IRL",
    "ISR",
    "ITA",
    "JPN",
    "KOR",
    "LVA",
    "LTU",
    "LUX",
    "MEX",
    "NLD",
    "NZL",
    "NOR",
    "POL",
    "PRT",
    "SVK",
    "SVN",
    "ESP",
    "SWE",
    "CHE",
    "TUR",
    "GBR",
    "USA",
    "ARG",
    "BRA",
    "BRN",
    "BGR",
    "KHM",
    "CHN",
    "HRV",
    "CYP",
    "IND",
    "IDN",
    "HKG",
    "KAZ",
    "LAO",
    "MYS",
    "MLT",
    "MAR",
    "MMR",
    "PER",
    "PHL",
    "ROU",
    "RUS",
    "SAU",
    "SGP",
    "ZAF",
    "TWN",
    "THA",
    "TUN",
    "VNM",
    "ROW",
]
PRODUCERS = AREAS + ["MX1", "MX2", *REGIMES]
ABS_TOL = 0.001  # million USD, six places per published cell


def coefficients(domestic, imports, va, taxes, output):
    """Return embodied amounts per unit of exports for each regime-industry."""
    size = len(output)
    if (
        domestic.shape != (size, size)
        or any(v.shape != (size,) for v in (imports, va, taxes))
        or not all(np.isfinite(v).all() for v in (domestic, imports, va, taxes, output))
        or np.any(output < 0)
    ):
        raise ValueError("国内投入系统的维度或金额不正确")
    idle = output == 0
    if any(
        np.any(v)
        for v in (
            domestic[idle],
            domestic[:, idle],
            imports[idle],
            va[idle],
            taxes[idle],
        )
    ):
        raise ValueError("零产出部门存在非零流量")
    if np.max(abs(output - domestic.sum(0) - imports - va - taxes)) > ABS_TOL:
        raise ValueError("国产投入、进口投入、增加值及净税未能还原产出")
    scale = np.divide(1.0, output, out=np.zeros(size), where=~idle)
    inputs = domestic * scale
    direct = imports * scale
    rates = np.vstack((direct, va * scale, taxes * scale))
    # Solve three transposed systems together. CN1 supplying CN2 is domestic.
    with threadpool_limits(limits=1, user_api="blas"):
        try:
            full = np.linalg.solve((np.eye(size) - inputs).T, rates.T).T
        except np.linalg.LinAlgError as exc:
            raise ValueError("中国分组投入矩阵不可解") from exc
    if not np.all(np.isfinite(full)) or not np.allclose(
        full - full @ inputs, rates, atol=1e-10, rtol=1e-9
    ):
        raise ValueError("两组国内供应链求解未通过残差核对")
    return np.vstack((direct, full[0] - direct, full[1:])).T


def _parse(raw, year):
    df = pd.read_csv(io.BytesIO(raw), index_col=0)
    industries = [f"{c}_{k}" for c in PRODUCERS for k in CODES]
    uses = [f"{c}_{k}" for c in AREAS for k in world.FINAL["icio"]]
    tax_rows = [c + "_TAXSUB" for c in AREAS]
    if list(df.index) != industries + tax_rows + ["VALU", "OUTPUT"] or list(
        df.columns
    ) != industries + uses + ["TOTAL"]:
        raise ValueError(
            "需要 OECD ICIO 2021 分组版，须含完整 CN1、CN2 行列及 67 个最终用途地区"
        )
    return _compile(
        df.to_numpy(dtype=np.float64, copy=False),
        year,
        SOURCE,
        AREAS,
        PRODUCERS,
        CODES,
        LABEL_IDS,
    )


def _compile(a, year, source, regions, producers, codes, labels):
    s = len(codes)
    n = len(producers) * s
    if not np.isfinite(a).all():
        raise ValueError("原表金额不完整")
    x = a[:n, -1]
    row_err = np.max(abs(x - a[:n, :-1].sum(1)))
    col_err = np.max(abs(x - a[:-1, :n].sum(0)))
    if (
        np.any(x < 0)
        or not np.array_equal(x, a[-1, :n])
        or max(row_err, col_err) > ABS_TOL
    ):
        raise ValueError("原表总产出与投入、使用金额未能核对")
    # CHN and MEX are empty production placeholders. Their final demand is real.
    for country in ("CHN", "MEX"):
        first = regions.index(country) * s
        if np.any(a[first : first + s]) or np.any(a[:, first : first + s]):
            raise ValueError("分组与全国生产行列同时存在，不能重复计量")
    cn = slice(n - 2 * s, n)
    if source == EXTENDED and not np.any(x[cn] > 0):
        raise ValueError("扩展表缺少中国分组产出")
    domestic = a[cn, cn]
    imports = a[: cn.start, cn].sum(0)
    taxes = a[n:-2, cn].sum(0)
    rates = coefficients(domestic, imports, a[-2, cn], taxes, x[cn])
    intermediate = a[cn, :n].reshape(2 * s, len(producers), s).sum(2)
    # First foreign destination, not final absorption. Combine both Mexican blocks once.
    destinations = [i for i, c in enumerate(regions) if c != "CHN"]
    sales = intermediate[:, destinations].copy()
    sales[:, destinations.index(regions.index("MEX"))] += intermediate[:, -4:-2].sum(1)
    final = a[cn, n:-1].reshape(2 * s, len(regions), -1).sum(2)
    final_exports = final[:, destinations]
    exports = sales.sum(1) + final_exports.sum(1)
    direct_check = x[cn] - domestic.sum(1) - final[:, regions.index("CHN")]
    export_error = np.max(abs(exports - direct_check))
    balance = abs(exports * (1 - rates.sum(1)))
    if (
        export_error > ABS_TOL
        or np.any(balance > 0.005 + 1e-7 * abs(exports))
        or np.any(exports[x[cn] == 0] != 0)
    ):
        raise ValueError("分组出口合计或出口投入分解未通过核对")
    partners = [regions[j] for j in destinations]
    areas = [world.ISO.get(c, c) for c in partners]
    return {
        "basis": BASIS,
        "source": source,
        "method": METHOD,
        "year": year,
        "unit": "百万美元",
        "codes": codes,
        "names": [world.SECTOR_NAMES[c] for c in labels],
        "countries": areas,
        "source_codes": partners,
        "eu": sorted(world.eu_members(year) & set(areas)),
        "checks": {
            "row_max": float(row_err),
            "column_max": float(col_err),
            "export_max": float(export_error),
            "decomposition_max": float(balance.max()),
        },
        "amounts": {
            "rates": rates.tolist(),
            "intermediate": sales.tolist(),
            "final": final_exports.tolist(),
        },
    }


def read_years(raw, filename, selected, checkpoint):
    """Preserve the complete official archive. Each member has a pinned year and digest."""
    manifest = WORLD_FILES[SOURCE]
    entry = world.source_entry(SOURCE, selected)

    def parse(data, year):
        if checkpoint:
            checkpoint()
        source = manifest[str(year)]
        if hashlib.sha256(data).hexdigest() != source["sha256"]:
            raise ValueError(
                f"{year} 年原表校验值与 OECD ICIO 2021 已核验版本不同，请核对年份与发布版"
            )
        return {
            **_parse(data, year),
            "member": source["name"],
            "member_sha": source["sha256"],
        }

    if not raw.startswith(b"PK"):
        if filename != entry["name"]:
            raise ValueError("请选择 " + entry["name"] + " 或包含它的 OECD 官方 ZIP")
        return {selected: parse(raw, selected)}, filename
    expected = {
        e["name"]: int(y) for y, e in manifest.items() if e["bundle"] == entry["bundle"]
    }
    with ZipFile(io.BytesIO(raw)) as z:
        if sorted(z.namelist()) != sorted(expected) or any(
            x.file_size > 100 * 1024**2 or x.flag_bits & 1 for x in z.infolist()
        ):
            raise ValueError(
                f"请选择完整的 {entry['bundle']}，也可单独导入 {entry['name']}"
            )
        return {y: parse(z.read(name), y) for name, y in expected.items()}, entry[
            "bundle"
        ]


def report(meta, sector="ALL", partner="ALL", *, include_sectors=True):
    """Apply one selection to the flow columns before forming any ratios."""
    if meta.get("basis") != BASIS:
        raise ValueError("需要含中国出口加工分组的原表")
    codes = meta["codes"]
    if sector != "ALL" and sector not in codes:
        raise ValueError("该版没有所选行业")
    countries = meta["countries"]
    members = (
        countries if partner == "ALL" else meta["eu"] if partner == "EU" else [partner]
    )
    if not members or not set(members) <= set(countries):
        raise ValueError("请选择境外伙伴")
    js = [countries.index(c) for c in members]
    data = meta["amounts"]
    mid, final = [np.array(data[k])[:, js].sum(1) for k in ("intermediate", "final")]
    amounts = (mid + final)[:, None] * np.array(data["rates"])
    matrix = np.column_stack((mid, final, amounts)).reshape(2, len(codes), 6)
    selected = matrix.sum(1) if sector == "ALL" else matrix[:, codes.index(sector)]

    def describe(row):
        m, f, d, i, v, t = map(float, row)
        total = m + f
        return {
            "exports": total,
            "intermediate": m,
            "final": f,
            "direct": d,
            "indirect": i,
            "imports": d + i,
            "value_added": v,
            "taxes": t,
            "import_share": (d + i) / total if total > 0 else None,
            "residual": total - (d + i + v + t),
        }

    cn1, cn2 = map(describe, selected)
    total = describe(selected.sum(0))

    def ratio(a, b):
        return float(a / b) if b > 0 else None

    share = ratio(cn2["exports"], total["exports"])
    rows = []
    if include_sectors:
        for i, k in enumerate(codes):
            by_group = matrix[:, i, :2].sum(1)
            rows.append(
                {
                    "code": k,
                    "name": meta["names"][i],
                    "exports": float(by_group.sum()),
                    "processing": float(by_group[1]),
                    "share": ratio(by_group[1], by_group.sum()),
                }
            )
        rows.sort(key=lambda r: -r["processing"])
    return {
        "year": meta["year"],
        "method": meta["method"],
        "sector": sector,
        "partner": partner,
        "members": members,
        "cn1": cn1,
        "cn2": cn2,
        "total": total,
        "processing_share": share,
        "sectors": rows,
    }


def _extended_csv(data, year, checkpoint):
    """Match the 2026 ReadMe coordinates verbatim, including composite region codes."""
    regions = SCHEMA["areas"]
    codes = SCHEMA["codes"]
    producers = [*regions, "MX1", "MX2", "CN1", "CN2"]
    index = [f"{c}_{k}" for c in producers for k in codes]
    n = len(index)
    expected = (
        index + [f"{c}_{k}" for c in regions for k in world.FINAL["icio"]] + ["OUT"]
    )
    if not data or b"\n" not in data[:200000]:
        raise ValueError("缺少扩展表 CSV 表头")
    header = next(csv.reader([data[: data.index(b"\n")].decode("utf-8-sig").strip()]))
    if header[1:] != expected:
        raise ValueError("不是 OECD ICIO 2026 扩展表的完整生产列和最终用途列")
    row_ids = index + ["TLS", "VA", "OUT"]
    a = np.empty((len(row_ids), len(expected)))
    offset = 0
    with pd.read_csv(
        io.BytesIO(data), index_col=0, chunksize=250, na_values=["n.a.", "N.A."]
    ) as reader:
        for chunk in reader:
            if checkpoint:
                checkpoint()
            stop = offset + len(chunk)
            if (
                list(chunk.index) != row_ids[offset:stop]
                or list(chunk.columns) != expected
            ):
                raise ValueError("扩展表生产行、增加值、税或总产出编码与官方目录不一致")
            a[offset:stop, :] = chunk.to_numpy(dtype=np.float64, copy=False)
            offset = stop
    if offset != len(row_ids):
        raise ValueError("扩展表年度原件不完整")
    # ReadMe: CHN and MEX production coordinates are empty in split files.
    # Do not fill missing entries for final purchases or other production cells.
    for country in ("CHN", "MEX"):
        first = regions.index(country) * len(codes)
        for block in (a[first : first + len(codes)], a[:, first : first + len(codes)]):
            block[np.isnan(block)] = 0
    # Summary x final-use cells are not part of any production account.
    tail = a[n:, n:]
    tail[np.isnan(tail)] = 0
    return _compile(a, year, EXTENDED, regions, producers, codes, codes)


def read_extended(raw, filename, selected, checkpoint):
    """Accept an official-format annual file or a complete five-year package."""
    entry = world.source_entry(EXTENDED, selected)
    years = {
        int(k)
        for k, v in WORLD_FILES[EXTENDED].items()
        if v["bundle"] == entry["bundle"]
    }
    seen = set()

    def year_of(name):
        match = re.fullmatch(
            r"(?:ICIO_?2026_)?((?:19|20)\d{2})(?:_EXT)?\.csv",
            PurePosixPath(name).name,
            re.IGNORECASE,
        )
        if not match or int(match[1]) not in years:
            raise ValueError(f"请选择 {entry['bundle']} 或当年原件 {entry['name']}")
        return int(match[1])

    def parse(data, year, name):
        if checkpoint:
            checkpoint()
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            raise ValueError("扩展包内不同年份的原表内容完全相同")
        seen.add(digest)
        return {
            **_extended_csv(data, year, checkpoint),
            "member": name,
            "member_sha": digest,
        }

    if not raw.startswith(b"PK"):
        if year_of(filename) != selected:
            raise ValueError("所选年份与年度 CSV 文件名不一致")
        return {selected: parse(raw, selected, filename)}, filename
    with ZipFile(io.BytesIO(raw)) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        if len(members) != len(years) or any(
            m.file_size > 384 * 1024**2 or m.flag_bits & 1 for m in members
        ):
            raise ValueError("请选择完整的五年扩展表 ZIP 或单年原表")
        entries = {year_of(m.filename): m for m in members}
        if set(entries) != years:
            raise ValueError("扩展表 ZIP 缺年或有重复年份")
        return {
            y: parse(archive.read(m), y, m.filename) for y, m in sorted(entries.items())
        }, entry["bundle"]
