"""Normalise published symmetric tables while retaining worksheet coordinates."""

import hashlib
import io
import json
import math
import re
from collections import defaultdict
from importlib.resources import files
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook

from .catalog import wiod_member


def num(value):
    if value is None or value == "":
        return None
    result = float(str(value).replace(",", ""))
    if not math.isfinite(result):
        raise ValueError("金额不是有限数值")
    return result


def signed_sum(values):
    return None if any(v is None for v in values) else math.fsum(values)


def cells(row, indexes):
    return [num(row[i]) for i in indexes]


def table(names, codes, cols, sheet, unit, price, classification):
    if not codes or len(set(codes)) != len(codes):
        raise ValueError("行业代码为空或重复")
    return {
        "names": names,
        "codes": codes,
        "cols": cols,
        "sheet": sheet,
        "unit": unit,
        "price": price,
        "classification": classification,
        "rows": {},
        "matrix": {},
        "final": {},
        "checks": {},
    }


def wiod(wb, source):
    country = source.wiod_country
    if wb["Notes"]["B1"].value != country:
        raise ValueError(f"所选 WIOD 文件的国家须为 {country}")
    sheet = wb["National IO-tables"]
    if (sheet.max_row or 0) > 5000 or (sheet.max_column or 0) > 150:
        raise ValueError("WIOD 表超过该版本的工作表范围")
    stream = iter(
        sheet.iter_rows(
            max_row=sheet.max_row or 5000,
            max_col=sheet.max_column or 150,
            values_only=True,
        )
    )
    header, names = next(stream), next(stream)
    stop = header.index("CONS_h")
    idx = list(range(4, stop))
    codes = list(header[4:stop])
    years = defaultdict(dict)
    for pos, row in enumerate(stream, 3):
        year, code, _, origin = row[:4]
        if not isinstance(year, int):
            continue
        key = (code, origin)
        if key in years[year]:
            raise ValueError("WIOD 表内存在重复的行业与产地")
        years[year][key] = (pos, row)
    result = {}
    for year, data in years.items():
        t = table(
            list(names[4:stop]),
            codes,
            [i + 1 for i in idx],
            sheet.title,
            "百万美元",
            "当年基本价格",
            "ISIC Rev.4",
        )
        for origin in ("Domestic", "Imports"):
            sector_rows = [data[code, origin] for code in codes]
            t["matrix"][origin] = [cells(row, idx) for _, row in sector_rows]
            t["rows"][origin] = [p for p, _ in sector_rows]
            t["final"][origin] = {
                header[i]: [num(row[i]) for _, row in sector_rows]
                for i in range(stop, len(header))
                if header[i] and header[i] != "GO"
            }
        for key, label in (("ii", "II_fob"), ("va", "VA"), ("go", "GO")):
            pos, row = data[label, "TOT"]
            t[key] = cells(row, idx)
            t["rows"][key] = pos
        result[year] = t
    return result


def chinese(wb, source):
    year = source.years[0]
    for sheet in wb.worksheets:
        if (sheet.max_row or 0) > 1500 or (sheet.max_column or 0) > 600:
            continue
        grid = list(
            sheet.iter_rows(
                max_row=sheet.max_row or 1500,
                max_col=sheet.max_column or 600,
                values_only=True,
            )
        )
        heading = " ".join(str(v) for row in grid[:3] for v in row if v is not None)
        if str(year) not in heading or "投入产出" not in heading:
            continue
        if source.kind == "beijing" and "北京" not in heading:
            continue
        if source.kind == "national" and not re.search(
            r"(中国|全国)(?:\s*\d{4}\s*年)?\s*投入产出", heading
        ):
            continue
        for h, row in enumerate(grid[:20]):
            indexes = [i for i, v in enumerate(row) if re.fullmatch(r"\d{2,3}", str(v))]
            if len(indexes) < 2 or h == 0:
                continue
            first = indexes[0]
            if first < 1:
                continue
            codes = [str(row[i]) for i in indexes]
            names = [str(grid[h - 1][i] or c) for i, c in zip(indexes, codes)]
            by = {
                str(r[first - 1]).strip(): (p, r)
                for p, r in enumerate(grid[h + 1 :], h + 2)
            }
            if not all(code in by for code in codes) or "GO" not in row:
                continue
            unit = re.search(r"单位\s*[：:]\s*(亿元|万元|千元|元)", heading)
            if not unit:
                raise ValueError("无法确认原表金额单位")
            t = table(
                names,
                codes,
                [i + 1 for i in indexes],
                sheet.title,
                unit[1],
                "当年生产者价格" if "生产者价格" in heading else "见原表说明",
                "原表部门分类",
            )
            records = [by[c] for c in codes]
            t["rows"]["Total"] = [p for p, _ in records]
            t["matrix"]["Total"] = [cells(r, indexes) for _, r in records]
            t["go"] = [num(r[row.index("GO")]) for _, r in records]
            t["go_col"] = row.index("GO") + 1
            for key, code in (("va", "TVA"), ("ii", "TII")):
                pos, r = by[code]
                t["rows"][key] = pos
                t[key] = cells(r, indexes)
            # Disjoint top-level uses, without adding detail and subtotals twice.
            groups = {
                "TC": "最终消费",
                "TCE": "最终消费",
                "FC": "最终消费",
                "GCF": "资本形成",
                "EX": "出口",
                "OF": "省外流出",
            }
            t["final"]["Total"] = {
                label: [num(r[row.index(code)]) for _, r in records]
                for code, label in groups.items()
                if code in row
            }
            return {year: t}
    raise ValueError("未识别对应年份、地区及对称表的表头（含行业代码、TII、TVA、GO）")


def parse(source, payload, *, selected_year=None):
    from .asean import thailand, vietnam
    from .bea import parse_imports
    from .dosm import malaysia
    from .national import abs_table, eurostat, ons

    try:
        if source.kind == "estat":
            return eurostat(source, payload)
        with ZipFile(io.BytesIO(payload)) as z:
            infos = z.infolist()
            if len(infos) > 4000 or sum(i.file_size for i in infos) > 256 * 1024**2:
                raise ValueError("文件解压后超过上限")
            if source.kind == "yearbook":
                reference = json.loads(
                    files(__package__).joinpath("nbs2023.json").read_text("utf-8")
                )
                for name, digest in reference["sha256"].items():
                    if hashlib.sha256(z.read(name)).hexdigest() != digest:
                        raise ValueError("年鉴图版已修订，需要重新核对数字")
                return {2023: reference["table"]}
            if source.kind == "wiod" and wiod_member(source) in z.namelist():
                return parse(source, z.read(wiod_member(source)))
        wb = load_workbook(
            io.BytesIO(payload), read_only=True, data_only=True, keep_links=False
        )
        try:
            if source.kind == "wiod":
                result = wiod(wb, source)
            elif source.kind == "bea_import":
                result = parse_imports(wb, source.years)
            elif source.kind == "nso_vietnam":
                result = vietnam(wb)
            elif source.kind == "dosm-malaysia":
                result = malaysia(wb, selected_year or source.years[-1])
            elif source.kind == "nesdc":
                result = thailand(wb)
            elif source.kind == "ons":
                result = ons(wb)
            elif source.kind == "abs":
                result = abs_table(wb)
            else:
                result = chinese(wb, source)
        finally:
            wb.close()
        if not result or not set(result).issubset(source.years):
            raise ValueError("文件的年份不在该数据源的覆盖范围内")
        return result
    except (BadZipFile, KeyError, StopIteration, IndexError, ParseError) as exc:
        raise ValueError("文件格式与所选数据源不符或工作表不完整") from exc
