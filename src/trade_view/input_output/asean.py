"""National symmetric tables from Vietnam NSO and Thailand NESDC."""

from math import isclose

from .national import rows
from .parse import num, table


def reconcile(actual, control):
    if not isclose(actual, control, abs_tol=0.02, rel_tol=1e-7):
        raise ValueError("国家原表的合计或总产出未通过核对")


def vietnam(book):
    sheet = "E_IO CB 2019 23032025"
    grid = rows(book, sheet)
    if (
        grid[0][0].strip() != "INPUT-OUTPUT TABLE IN 2019 AT BASIC PRICES"
        or grid[1][0] != "Unit: million dong"
    ):
        raise ValueError("请选择越南统计局 2019 年基本价格表")
    products = grid[5:176]
    keys = list(range(1, 172))
    if list(grid[2][2:173]) != keys or [r[1] for r in products] != keys:
        raise ValueError("越南原表产品行列编码不一致")
    for i, label in (
        (176, "Intermediate consumption at basic prices"),
        (185, "Value added at basic prices"),
        (186, "Gross output at basic prices"),
    ):
        if grid[i][0].strip() != label:
            raise ValueError("越南原表合计行不符")
    t = table(
        [r[0] for r in products],
        [str(k) for k in keys],
        list(range(3, 174)),
        sheet,
        "百万越南盾",
        "当年基本价格",
        "171 类产品 × 产品",
    )
    t["matrix"]["Total"] = [[num(v) for v in r[2:173]] for r in products]
    t["rows"] = {"Total": list(range(6, 177)), "ii": 177, "va": 186, "go": 187}
    for k in ("ii", "va", "go"):
        t[k] = [num(v) for v in grid[t["rows"][k] - 1][2:173]]
    t["final"]["Total"] = {
        label: [num(r[i]) for r in products]
        for label, i in (
            ("CONS_h", 175),
            ("CONS_g", 176),
            ("固定资产形成", 178),
            ("流动资产形成", 179),
            ("EXP", 180),
        )
    }
    for j, r in enumerate(products):
        reconcile(sum(t["matrix"]["Total"][j]), r[173])
        reconcile(r[173] + r[174] + r[177] + r[180] - r[181], t["go"][j])
        reconcile(t["ii"][j] + grid[177][2 + j] + t["va"][j], t["go"][j])
    return {2019: t}


THAI_NAMES = [
    "农业",
    "采矿",
    "食品制造",
    "纺织",
    "木材及木制品",
    "造纸和印刷",
    "橡胶、化工及石油",
    "非金属制品",
    "金属及机械",
    "其他制造",
    "公用事业",
    "建筑",
    "批发零售",
    "运输与通信",
    "服务",
    "未分类",
]


def thailand(book):
    sheet = "DataIO2021x16"
    grid = rows(book, sheet)
    if grid[0][0] != "INPUT - OUTPUT TABLE OF THAILAND 2021 (16 Sectors)" or list(
        grid[1][:7]
    ) != ["ROW", "COLUMN", "PURCHASER", "WHOLESALE", "RETAIL", "TRANSPORT", "IMPORT"]:
        raise ValueError("请选择泰国 NESDC 2021 年 16 行业购买者价格原表")
    lookup = {}
    for pos, r in enumerate(grid[2:], 3):
        pair = r[:2]
        if pair in lookup:
            raise ValueError("泰国原表行列组合重复")
        lookup[pair] = (pos, num(r[2]))

    def value(supplier, user):
        return lookup[supplier, user][1]

    codes = [f"{j:03d}" for j in range(1, 17)]
    t = table(
        THAI_NAMES,
        codes,
        list(range(1, 17)),
        sheet,
        "千泰铢",
        "当年购买者价格（中间投入）",
        "NESDC 16 行业",
    )
    t["coordinate_format"] = "nesdc-long"
    t["matrix"]["Total"] = [[value(i, j) for j in codes] for i in codes]
    t["source_rows"] = [[lookup[i, j][0] for j in codes] for i in codes]
    for k, control in (("ii", "190"), ("va", "209"), ("go", "210")):
        t[k] = [value(control, j) for j in codes]
    t["total_labels"] = {
        "ii": "ROW=190 / COLUMN",
        "va": "ROW=209 / COLUMN",
        "go": "ROW=210 / COLUMN",
    }
    t["final"]["Total"] = {
        label: [value(i, j) for i in codes]
        for label, j in (
            ("私人消费", "301"),
            ("CONS_g", "302"),
            ("GFCF", "303"),
            ("INVEN", "304"),
            ("一般出口", "305"),
            ("特殊出口", "306"),
        )
    }
    for j, code in enumerate(codes):
        reconcile(sum(t["matrix"]["Total"][j]), value(code, "190"))
        reconcile(t["ii"][j] + t["va"][j], t["go"][j])
        reconcile(sum(v[j] for v in t["final"]["Total"].values()), value(code, "309"))
    return {2021: t}
