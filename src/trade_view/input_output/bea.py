"""BEA commodity-by-industry import use, in domestic port values."""

from openpyxl.utils import get_column_letter

from .parse import num


def published(v):
    return None if v == "..." else num(v)


def parse_imports(wb, years):
    summary = wb["Import Reconcilliation"]
    if summary.max_row != 20 or summary.max_column != 29:
        raise ValueError("BEA 调节表格式与发布版不符")
    bridge = list(summary.values)
    if "Total imports (import matrix)" not in str(bridge[13][0]):
        raise ValueError("缺少 BEA 进口矩阵调节表")
    result = {}
    for year in years:
        ws = wb[str(year)]
        if ws.max_row != 80 or ws.max_column != 95:
            raise ValueError("BEA 进口矩阵尺寸与该发布版不符")
        grid = list(ws.values)
        if [r[0] for r in grid[:4]] != [
            "Import Matrix, Before Redefinitions",
            "(Millions of dollars)",
            "Bureau of Economic Analysis",
            str(year),
        ] or grid[5][1] != "Commodity / Industry":
            raise ValueError("需要 BEA 按美国口岸价值计价的年度进口矩阵")
        end = grid[5].index("T001")
        imports = grid[5].index("F050")
        codes = [str(c) for c in grid[5][2:end]]
        products = [str(r[0]) for r in grid[7:]]
        if len(set(codes)) != len(codes) or len(set(products)) != len(products):
            raise ValueError("BEA 商品或使用行业编码重复")
        values = [[published(v) for v in r[2:end]] for r in grid[7:]]
        differences = []
        partial = 0
        for row, record in zip(values, grid[7:]):
            listed = [v for v in row if v is not None]
            subtotal = published(record[end])
            if subtotal is None:
                if any(listed):
                    raise ValueError("进口用途有金额但缺少公布的小计")
                continue
            delta = abs(sum(listed) - subtotal)
            if delta > (len(listed) + 1) / 2:
                if len(listed) == len(row):
                    raise ValueError("完整商品行未能核对进口用途小计")
                partial += 1
            differences.append(delta)
        total = -sum(published(r[imports]) or 0 for r in grid[7:])
        reference = num(bridge[13][bridge[4].index(year)])
        if (
            not differences
            or reference is None
            or abs(total - reference) > (len(products) + 1) / 2
        ):
            raise ValueError("BEA 原表与进口调节表未能核对")
        result[year] = {
            "basis": "import_use",
            "matrix": {"Imports": values},
            "sheet": str(year),
            "unit": "百万美元",
            "price": "美国口岸价值，当年价格",
            "classification": "BEA 商品×使用行业（重定义前）",
            "codes": codes,
            "names": list(grid[6][2:end]),
            "product_codes": products,
            "product_names": [r[1] for r in grid[7:]],
            "checks": {
                "rows": len(differences),
                "partial_subtotals": partial,
                "max_absolute_difference": max(differences),
                "published_imports": reference,
            },
        }
    return result


def industry_use(t, code):
    j = t["codes"].index(code)
    column = get_column_letter(j + 3)
    rows = [
        {"code": c, "name": name, "amount": row[j], "cell": f"{t['sheet']}!{column}{i}"}
        for i, (c, name, row) in enumerate(
            zip(t["product_codes"], t["product_names"], t["matrix"]["Imports"]), 8
        )
    ]
    listed = [r["amount"] for r in rows if r["amount"] is not None]
    return {
        "basis": "import_use",
        "listed_total": sum(listed) if listed else None,
        "listed": len(listed),
        "products": sorted(
            rows,
            key=lambda r: (r["amount"] is not None, r["amount"] or 0),
            reverse=True,
        ),
    }
