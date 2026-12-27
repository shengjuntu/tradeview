"""Inter-country industry accounts. Rows supply, columns use. All prices are current."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from importlib.resources import files
from itertools import islice
from zipfile import ZipFile

import numpy as np
import pandas as pd
from openpyxl import load_workbook
from scipy import linalg
from threadpoolctl import threadpool_limits

from .catalog import WORLD_FILES

SECTOR_NAMES = json.loads(
    files(__package__).joinpath("world_labels.json").read_text("utf-8")
)
ISO = json.loads(files(__package__).joinpath("world_regions.json").read_text())
ADB_ISO = {
    "SWI": "CH",
    "PRC": "CN",
    "GER": "DE",
    "DEN": "DK",
    "SPA": "ES",
    "UKG": "GB",
    "INO": "ID",
    "IRE": "IE",
    "NET": "NL",
    "POR": "PT",
    "ROM": "RO",
    "TAP": "TW",
    "BAN": "BD",
    "MAL": "MY",
    "PHI": "PH",
    "VIE": "VN",
    "MON": "MN",
    "SRI": "LK",
    "FIJ": "FJ",
    "BRU": "BN",
    "BHU": "BT",
    "CAM": "KH",
    "MLD": "MV",
    "NEP": "NP",
    "SIN": "SG",
    "RoW": "ROW",
}
FINAL = {
    "icio": ("HFCE", "NPISH", "GGFC", "GFCF", "INVNT", "DPABR"),
    "figaro": ("P3_S13", "P3_S14", "P3_S15", "P51G", "P5M"),
    "adb": ("F1", "F2", "F3", "F4", "F5"),
}
UNIT = {"icio": "百万美元", "figaro": "百万欧元", "adb": "百万美元"}
EU_1995 = [
    "AT",
    "BE",
    "DE",
    "DK",
    "ES",
    "FI",
    "FR",
    "GB",
    "GR",
    "IE",
    "IT",
    "LU",
    "NL",
    "PT",
    "SE",
]
EU_2004 = ["CY", "CZ", "EE", "HU", "LT", "LV", "MT", "PL", "SI", "SK"]


def eu_members(year):
    result = set(EU_1995)
    if year >= 2004:
        result.update(EU_2004)
    if year >= 2007:
        result.update(("BG", "RO"))
    if year >= 2013:
        result.add("HR")
    if year >= 2020:
        result.discard("GB")
    return result


@dataclass
class Accounts:
    source: str
    countries: list[str]
    sectors: list[str]
    names: list[str]
    z: np.ndarray
    final: np.ndarray
    output: np.ndarray
    va: np.ndarray
    taxes: np.ndarray


def csv_accounts(source, raw):
    spec = {
        "icio": ("V1", ["TLS", "VA", "OUT"], "OUT"),
        "figaro": (
            "rowLabels",
            ["W2_D21X31", "W2_OP_RES", "W2_OP_NRES", "W2_D1", "W2_D29X39", "W2_B2A3G"],
            None,
        ),
    }
    top, summaries, outcol = spec[source]
    header = raw[: raw.index(b"\n", 0, 250000)].decode("utf-8-sig").strip().split(",")
    if (
        header[0] != top
        or not 1000 < len(header) < 5500
        or len(set(header)) != len(header)
    ):
        raise ValueError("原表类型或列标识不符合已登记的跨国发布版")
    frame = pd.read_csv(io.BytesIO(raw), index_col=0)
    if not frame.index.is_unique or list(frame.index[-len(summaries) :]) != summaries:
        raise ValueError("跨国原表行编码或核算合计行不完整")
    idx = list(frame.index[: -len(summaries)])
    if not idx or not all(isinstance(key, str) and "_" in key for key in idx):
        raise ValueError("缺少国家及行业行编码")
    parts = [key.split("_", 1) for key in idx]
    countries = list(dict.fromkeys(c for c, s in parts))
    sectors = [s for c, s in parts if c == countries[0]]
    if (
        len(countries) != {"icio": 77, "figaro": 50}[source]
        or len(sectors) != {"icio": 45, "figaro": 64}[source]
    ):
        raise ValueError("国家或行业数量与发布版不一致")
    expected = [f"{c}_{s}" for c in countries for s in sectors]
    uses = [f"{c}_{s}" for c in countries for s in FINAL[source]]
    if idx != expected or list(frame.columns) != expected + uses + (
        [outcol] if outcol else []
    ):
        raise ValueError("中间投入行列或最终用途编码错位")
    n = len(idx)
    values = frame.to_numpy(dtype=float)
    z = values[:n, :n]
    final = values[:n, n : n + len(uses)].reshape(n, len(countries), -1)
    if source == "icio":
        x = values[:n, -1]
        if not np.allclose(x, values[-1, :n], rtol=1e-8, atol=0.001):
            raise ValueError("OECD 产出的行列合计不符")
        va, tax = values[-2, :n], values[-3, :n]
    else:
        x = z.sum(1) + final.sum((1, 2))
        va = values[-3:, :n].sum(0)
        tax = values[-6:-3, :n].sum(0)
    return Accounts(source, countries, sectors, sectors, z, final, x, va, tax)


def adb_accounts(raw, year):
    with ZipFile(io.BytesIO(raw)) as archive:
        if (
            len(archive.infolist()) > 1000
            or sum(e.file_size for e in archive.infolist()) > 850 * 1024**2
        ):
            raise ValueError("ADB 工作簿解压大小超过所支持版本")
    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        sheet = book[f"ADB MRIO {year}"]
        if not 2200 <= sheet.max_row <= 6000 or not 2525 <= sheet.max_column <= 3200:
            raise ValueError("ADB 工作簿尺寸不符")
        rows = iter(sheet.values)
        title, scope, unit, _, labels, areas, keys = list(islice(rows, 7))
        if (
            title[0] != f"Multiregional Input-Output Table {year}"
            or scope[0] != "62 economies, at current prices (industry by industry)"
            or unit[0] != "In millions of US$"
        ):
            raise ValueError("需要所选年份的 ADB 62 个经济体现价表")
        n = 63 * 35
        sectors = [f"c{i}" for i in range(1, 36)]
        countries = list(dict.fromkeys(areas[4 : 4 + n]))
        expected = [(c, s) for c in countries for s in sectors]
        fd = [(c, s) for c in countries for s in FINAL["adb"]]
        start, end = 4, 4 + n + len(fd)
        if (
            len(countries) != 63
            or list(zip(areas[start:end], keys[start:end])) != expected + fd
            or labels[end] != "TOTAL"
        ):
            raise ValueError("ADB 国家行业与最终用途列错位")
        data = np.empty((n, end - 3))
        for k, pair in enumerate(expected):
            row = next(rows, None)
            if row is None or row[2:4] != pair:
                raise ValueError("ADB 国家行业行列不一致")
            data[k] = row[start : end + 1]
        sums = {}
        for row in rows:
            if row[2] == "ToT":
                sums[row[3]] = np.asarray(row[start : 4 + n], dtype=float)
                if row[3] == "r69":
                    break
        if not np.allclose(data[:, -1], sums["r69"], rtol=1e-7, atol=0.01):
            raise ValueError("ADB 产出行列不符")
        tax = sum(sums[k] for k in ("r99", "r61", "r62", "r63", "trs"))
        return Accounts(
            "adb",
            countries,
            sectors,
            list(labels[4:39]),
            data[:, :n],
            data[:, n:-1].reshape(n, 63, -1),
            data[:, -1],
            sums["r64"],
            tax,
        )
    finally:
        book.close()


def source_entry(key, year):
    try:
        return WORLD_FILES[key][str(year)]
    except KeyError as exc:
        raise ValueError("该发布版未登记这个年份") from exc


def original(key, year, raw, name):
    expected = source_entry(key, year)["name"]
    if key in ("icio", "figaro") and raw.startswith(b"PK"):
        with ZipFile(io.BytesIO(raw)) as z:
            matches = [f for f in z.infolist() if f.filename == expected]
            if len(matches) != 1 or matches[0].file_size > 128 * 1024**2:
                raise ValueError("ZIP 缺少所选来源和年份的唯一年度 CSV 原表")
            raw = z.read(matches[0])
    elif key != "adb" and name != expected:
        raise ValueError(f"请导入所选年份的原始文件 {expected}")
    return raw, expected


def read_accounts(key, payload, year):
    return adb_accounts(payload, year) if key == "adb" else csv_accounts(key, payload)


def compile_accounts(t, year):
    countries = [
        ADB_ISO.get(c, ISO.get(c, c)) if t.source == "adb" else ISO.get(c, c)
        for c in t.countries
    ]
    countries = ["ROW" if c == "FIGW1" else c for c in countries]
    if len(set(countries)) != len(countries):
        raise ValueError("国家编码重复")
    n = len(countries)
    s = len(t.sectors)
    x = t.output
    if (
        t.z.shape != (n * s, n * s)
        or t.final.shape[:2] != (n * s, n)
        or not all(np.isfinite(a).all() for a in (t.z, t.final, x, t.va, t.taxes))
        or np.any(x < 0)
    ):
        raise ValueError("矩阵维度或金额不完整")
    y = t.final.sum(2)
    row_error = x - t.z.sum(1) - y.sum(1)
    col_error = x - t.z.sum(0) - t.va - t.taxes
    # OECD publishes four-decimal cells and independently rounded large control totals.
    # FIGARO prints three-decimal cells. ADB retains workbook precision.
    atol = {"icio": 1.0, "figaro": 0.02, "adb": 0.05}[t.source]
    if np.any(np.maximum(abs(row_error), abs(col_error)) > atol + 1e-6 * x):
        raise ValueError("中间投入、最终用途、增加值与总产出未能核对")
    live = x > 0
    if not live.any() or any(
        np.any(abs(a) > 1e-7)
        for a in (
            t.z[~live],
            t.z[:, ~live],
            t.final[~live],
            t.va[~live],
            t.taxes[~live],
        )
    ):
        raise ValueError("零产出部门存在流量，不能生成跨国结果")
    a = t.z[np.ix_(live, live)] / x[live]
    system = np.eye(a.shape[0]) - a
    with threadpool_limits(limits=2, user_api="blas"):
        try:
            activity = linalg.solve(system, y[live], check_finite=False)
        except linalg.LinAlgError as exc:
            raise ValueError("技术系数系统不可解") from exc
        eq_error = abs(system @ activity - y[live]).max()
    if not np.isfinite(activity).all() or eq_error > 1e-6 + 1e-10 * abs(y).max():
        raise ValueError("最终需求方程求解未通过残差检验")
    if np.any(abs(activity.sum(1) - x[live]) > 5 * atol + 1e-5 * x[live]):
        raise ValueError("各目的地需求还原的总产出超出核对容差")
    value = np.zeros_like(y)
    value[live] = t.va[live, None] / x[live, None] * activity
    # Validate final use against value added and taxes across every origin.
    closure = y.sum(0) - value.sum(0) - (t.taxes[live] / x[live]) @ activity
    if np.any(abs(closure) > 5 * atol + 1e-5 * abs(y).sum(0)):
        raise ValueError("最终吸收额与全球增加值及净税未能核对")
    z = t.z.reshape(n, s, n, s)
    fd = t.final.reshape(n, s, n, -1)
    by_origin = z.sum(1)
    blocks = {}
    for i, c in enumerate(countries):
        output = io.BytesIO()
        np.savez_compressed(
            output,
            z=z[i],
            f=fd[i],
            v=value[i * s : (i + 1) * s],
            incoming=by_origin[:, i, :],
        )
        blocks[c] = output.getvalue()
    meta = {
        "basis": "world",
        "countries": countries,
        "source_codes": t.countries,
        "codes": t.sectors,
        "names": [
            SECTOR_NAMES.get(code, name) for code, name in zip(t.sectors, t.names)
        ],
        "unit": UNIT[t.source],
        "source": t.source,
        "year": year,
        "final_codes": FINAL[t.source],
        "eu": sorted(eu_members(year)) if eu_members(year) <= set(countries) else [],
        "checks": {
            "industries": n * s,
            "inactive": int(sum(~live)),
            "row_max": float(abs(row_error).max()),
            "column_max": float(abs(col_error).max()),
            "residual": float(eq_error),
            "absorption_max": float(abs(closure).max()),
        },
    }
    return meta, blocks


def bilateral(meta, block, origin, destination, sector):
    """Read supplier rows and user columns from one immutable annual revision."""
    countries = meta["countries"]
    sectors = meta["codes"]

    def expand(code):
        if code == "EU" and meta["eu"]:
            return meta["eu"]
        if code not in countries:
            raise ValueError(f"此发布版没有地区 {code}")
        return [code]

    origins, destinations = expand(origin), expand(destination)
    if sector != "ALL" and sector not in sectors:
        raise ValueError("此发布版没有所选行业")
    js = [countries.index(c) for c in destinations]
    use = slice(None) if sector == "ALL" else [sectors.index(sector)]
    flow = np.zeros(len(sectors))
    va = np.zeros(len(sectors))
    final = np.zeros(len(meta["final_codes"]))
    partners = np.zeros(len(countries))
    for c in dict.fromkeys(origins + destinations):
        with np.load(io.BytesIO(block(c)), allow_pickle=False) as data:
            if c in origins:
                flow += data["z"][:, js, :][:, :, use].sum((1, 2))
                va += data["v"][:, js].sum(1)
                final += data["f"][:, js, :].sum((0, 1))
            if c in destinations:
                partners += data["incoming"][:, use].sum(1)
    total = float(partners.sum())
    return {
        "origin": origin,
        "destination": destination,
        "sector": sector,
        "coordinates": {
            "row_regions": [meta["source_codes"][countries.index(c)] for c in origins],
            "column_regions": [meta["source_codes"][j] for j in js],
            "column_sectors": sectors if sector == "ALL" else [sector],
            "layout": "区域、行业两层表头" if meta["source"] == "adb" else "地区_行业",
        },
        "origin_members": origins,
        "destination_members": destinations,
        "unit": meta["unit"],
        "intermediate": float(flow.sum()),
        "final_sales": float(final.sum()),
        "value_added": float(va.sum()),
        "inputs": [
            {"code": sectors[i], "name": meta["names"][i], "amount": float(flow[i])}
            for i in np.argsort(-flow, kind="stable")
        ],
        "partners": [
            {
                "country": countries[i],
                "amount": float(partners[i]),
                "share": float(partners[i] / total) if total else None,
            }
            for i in np.argsort(-partners, kind="stable")
        ],
        "final": dict(zip(meta["final_codes"], final.tolist())),
        "value_by_sector": dict(zip(sectors, va.tolist())),
    }
