"""Product- and industry-based official national tables, retaining publisher coordinates."""

import json
from urllib.parse import parse_qs, urlsplit

from .parse import cells, num, signed_sum, table


def rows(wb, name):
    sheet = wb[name]
    if not (0 < (sheet.max_column or 0) <= 500 and 0 < (sheet.max_row or 0) <= 1000):
        raise ValueError("工作表范围与已支持的发布版不符")
    return list(sheet.values)


def ons(wb):
    domestic = rows(wb, "IOT")
    imports = rows(wb, "Imports use pxp")
    if (
        "Blue Book 2026" not in str(wb["Menu"]["C4"].value)
        or domestic[0][0] != "2022 Input-Output Analytical Tables"
        or "domestic use, basic prices, product by product" not in domestic[1][0]
    ):
        raise ValueError("需要英国 2022 年产品对产品分析表")
    idx = [j for j, v in enumerate(domestic[3]) if str(v).startswith("CPA_")]
    codes = [domestic[3][j] for j in idx]
    t = table(
        [domestic[4][j].strip() for j in idx],
        codes,
        [j + 1 for j in idx],
        "IOT",
        "百万英镑",
        "当年基本价格",
        "CPA · 产品×产品",
    )
    t["sheets"] = {"Domestic": "IOT", "Imports": "Imports use pxp"}
    sums = []
    for origin, grid in (("Domestic", domestic), ("Imports", imports)):
        if [grid[3][j] for j in idx] != codes:
            raise ValueError("英国产地表列代码不一致")
        by = {r[0]: (k, r) for k, r in enumerate(grid, 1) if r[0] is not None}
        records = [by[k] for k in codes]
        t["rows"][origin] = [p for p, _ in records]
        t["matrix"][origin] = [cells(r, idx) for _, r in records]
        sums.append(cells(by["_T"][1], idx))
        groups = {
            "最终消费": ["P3 S1"],
            "资本形成": ["P51G", "P52", "P53"],
            "EXP": ["P61EU", "P61RW", "P62"],
        }
        t["final"][origin] = {
            label: [
                signed_sum(cells(r, [grid[3].index(k) for k in keys]))
                for _, r in records
            ]
            for label, keys in groups.items()
        }
        if origin == "Domestic":
            for key, row in (("va", "GVA"), ("go", "P1")):
                t[key] = cells(by[row][1], idx)
                t["rows"][key] = by[row][0]
    t["ii"] = [signed_sum(v) for v in zip(*sums)]
    t["total_labels"] = {"ii": "IOT 与 Imports use pxp · 两张表的 _T 行"}
    return {2022: t}


def abs_table(wb):
    header = " ".join(str(r[0]) for r in rows(wb, "Contents")[:4])
    grid = rows(wb, "Table 5")
    if "2023-24" not in header or "direct allocation of imports" not in str(grid[1][1]):
        raise ValueError("需要澳大利亚 2023–24 财年表 5")
    idx = [j for j, v in enumerate(grid[0]) if str(v).isdigit()]
    codes = [str(grid[0][j]).zfill(4) for j in idx]
    by = {
        str(r[0]).zfill(4): (k, r) for k, r in enumerate(grid, 1) if str(r[0]).isdigit()
    }
    records = [by[c] for c in codes]
    t = table(
        [grid[1][j] for j in idx],
        codes,
        [j + 1 for j in idx],
        "Table 5",
        "百万澳元",
        "当年基本价格",
        "IOIG · 行业×行业 · 财年止于 2024 年 6 月",
    )
    t["matrix"]["Domestic"] = [cells(r, idx) for _, r in records]
    t["rows"]["Domestic"] = [p for p, _ in records]
    summary = {str(r[1]).strip(): (k, r) for k, r in enumerate(grid, 1) if r[1]}
    bycode = {str(r[0]): r for r in grid if r[0]}
    for key, label in (("go", "Australian Production"), ("va", "Value Added")):
        pos, r = summary[label]
        t[key] = cells(r, idx)
        t["rows"][key] = pos
    t["import_inputs"] = [
        signed_sum(cells(bycode["P5"], [j]) + cells(bycode["P6"], [j])) for j in idx
    ]
    t["ii"] = [
        signed_sum([num(bycode["T1"][j]), m]) for j, m in zip(idx, t["import_inputs"])
    ]
    t["total_labels"] = {"ii": "Table 5 · T1 + P5 + P6 行"}
    t["final"]["Domestic"] = {
        k: [num(r[grid[2].index(q)]) for _, r in records]
        for k, q in (
            ("居民消费", "Q1"),
            ("政府消费", "Q2"),
            ("私人固定资本形成", "Q3"),
            ("公营公司固定资本形成", "Q4"),
            ("政府固定资本形成", "Q5"),
            ("存货变动", "Q6"),
            ("EXP", "Q7"),
        )
    }
    return {2024: t}


def eurostat(source, payload):
    doc = json.loads(payload)
    geo = parse_qs(urlsplit(source.urls[0]).query)["geo"][0]
    year = source.years[0]
    expected = ["freq", "unit", "stk_flow", "prd_use", "prd_ava", "geo", "time"]
    if (
        not isinstance(doc, dict)
        or doc.get("id") != expected
        or doc.get("extension", {}).get("id") != "NAIO_10_CP1700"
        or doc.get("source") != "ESTAT"
    ):
        raise ValueError("需要 Eurostat NAIO_10_CP1700 的 JSON-stat 原表")
    dims = [doc["dimension"][k]["category"]["index"] for k in expected]
    if any(
        list(dims[pos]) != [key]
        for pos, key in ((0, "A"), (1, "MIO_EUR"), (5, geo), (6, str(year)))
    ):
        raise ValueError("原表年份、国家或金额单位不匹配")
    shape = doc["size"]
    value = doc["value"]
    if (
        not isinstance(value, dict)
        or shape != [len(axis) for axis in dims]
        or any(sorted(axis.values()) != list(range(len(axis))) for axis in dims)
    ):
        raise ValueError("JSON-stat 维度或数值索引不完整")

    def at(flow, col, row):
        # Flatten JSON-stat dimensions in published order; singleton axes have index 0.
        offset = (dims[2][flow] * shape[3] + dims[3][col]) * shape[4] + dims[4][row]
        return num(value.get(str(offset)))

    codes = [
        "CPA_" + v
        for v in [
            "A01",
            "A02",
            "A03",
            "B",
            "C10-12",
            "C13-15",
            "C16",
            "C17",
            "C18",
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
            "C31_32",
            "C33",
            "D",
            "E36",
            "E37-39",
            "F",
            "G45",
            "G46",
            "G47",
            "H49",
            "H50",
            "H51",
            "H52",
            "H53",
            "I",
            "J58",
            "J59_60",
            "J61",
            "J62_63",
            "K64",
            "K65",
            "K66",
            "L68A",
            "L68B",
            "M69_70",
            "M71",
            "M72",
            "M73",
            "M74_75",
            "N77",
            "N78",
            "N79",
            "N80-82",
            "O",
            "P",
            "Q86",
            "Q87_88",
            "R90-92",
            "R93",
            "S94",
            "S95",
            "S96",
            "T",
            "U",
        ]
    ]
    labels = doc["dimension"]["prd_use"]["category"]["label"]
    t = table(
        [labels[k] for k in codes],
        codes,
        [],
        "NAIO_10_CP1700",
        "百万欧元",
        "当年基本价格",
        "CPA · 产品×产品",
    )
    t["coordinate_format"] = "json-stat"
    t["rounding"] = {"FR": 0.01, "ES": 0.1, "DE": 1}[geo]
    for origin, flow in (("Domestic", "DOM"), ("Imports", "IMP")):
        t["matrix"][origin] = [[at(flow, c, r) for c in codes] for r in codes]
        t["final"][origin] = {
            k: [at(flow, c, r) for r in codes]
            for c, k in (("P3", "最终消费"), ("P5", "资本形成"), ("P6", "EXP"))
            if c in dims[3]
        }
    for key, r in (("ii", "CPA_TOTAL"), ("go", "P1"), ("va", "B1G")):
        t[key] = [at("TOTAL", c, r) for c in codes]
    for j, c in enumerate(codes):
        for matrix_row, r in enumerate(codes):
            pair = signed_sum(
                [t["matrix"][o][matrix_row][j] for o in ("Domestic", "Imports")]
            )
            official = at("TOTAL", c, r)
            if (
                pair is None
                or official is None
                or abs(pair - official) > 2 * t["rounding"] + 1e-8
            ):
                raise ValueError(f"国产、进口与总表的单元格未能核对：{r} / {c}")
        domestic_output = at("DOM", c, "P1")
        if (
            domestic_output is None
            or t["go"][j] is None
            or abs(domestic_output - t["go"][j]) > t["rounding"] + 1e-8
        ):
            raise ValueError("国产表与总表的总产出口径不一致")
    published = at("TOTAL", "TOTAL", "P1")
    if (
        not codes
        or published is None
        or abs(sum(t["go"]) - published) > (len(codes) + 1) * t["rounding"] / 2
    ):
        raise ValueError("部门产出合计未通过核对，可能同时含有父级和子级产品")
    return {year: t}
