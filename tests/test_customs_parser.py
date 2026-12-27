from dataclasses import replace
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import Workbook

from trade_view.customs.parser import Scope, parse


PORTAL = Scope("202401", "M", "CNHS2024", "502", "USD", 8)


def test_chinese_portal_columns_and_native_codes_round_trip():
    # Layout and one figure transcribed from the MOFCOM portal capture, not a CSV download:
    # https://picpolicy.mofcom.gov.cn/file/20250212/86891739327667291.pdf#page=48
    original = (
        "数据年月,商品编码,商品名称,贸易伙伴编码,贸易伙伴名称,第一数量,第一计量单位,第二数量,第二计量单位,美元\n"
        '2024年1月,28046190,高纯硅,502,美国,"5,685",千克,0,—,"638,675"\n'
    )
    parsed = parse(original.encode("gb18030"), "海关.csv", PORTAL)
    (row,) = parsed.rows
    assert parsed.scope.partner_code == "502"
    assert parsed.mapping["period"] == "数据年月"
    assert parsed.mapping["quantity_unit"] == "第一计量单位"
    assert row.cmd_code == "28046190"
    assert row.amount == Decimal("638675")
    assert row.quantity == Decimal("5685") and row.quantity_unit == "千克"
    assert row.secondary_quantity is None
    assert row.source_row == 2


def test_missing_and_zero_map_to_separate_values_and_units_are_explicit():
    source = (
        "编号,货值,第一数量,第一计量单位,第二数量,第二计量单位\n"
        "01010101,0,0,千克,5,件\n"
        "01010102,未公布,0,—,0,—\n"
        "01010103,12.345678901234,100,千克,0,—\n"
    )
    parsed = parse(source.encode("utf-8-sig"), "scope.csv", replace(PORTAL, amount_scale=1000),
                   {"cmd_code": "编号", "amount": "货值"})
    zero, missing, amount = parsed.rows
    assert zero.cmd_code == "01010101" and zero.amount == Decimal(0)
    assert zero.quantity == Decimal(0) and zero.quantity_unit == "千克"
    assert zero.secondary_quantity == Decimal(5) and zero.secondary_quantity_unit == "件"
    assert missing.amount is None and missing.quantity is None
    assert amount.amount == Decimal("12345.678901234")
    assert "未列出" in parsed.warnings[-1]


def test_empty_scoped_search_can_be_archived_without_claiming_other_codes():
    data = "商品编码,美元\n".encode()
    with pytest.raises(ValueError, match="空结果"):
        parse(data, "empty.csv", PORTAL)
    chosen = replace(PORTAL, covered_codes=("01010101", "01010101"))
    assert chosen.covered_codes == ("01010101",)
    assert parse(data, "empty.csv", chosen).rows == ()
    with pytest.raises(ValueError, match="超出.*覆盖"):
        parse((data.decode() + "01010102,3\n").encode(), "out-of-scope.csv", chosen)


@pytest.mark.parametrize(("header", "row", "detail"), [
    ("数据年月,商品编码,美元", "202402,01010101,3", "统计年月.*不一致"),
    ("商品编码,贸易伙伴编码,美元", "01010101,842,3", "贸易伙伴.*不一致"),
    ("商品编码,进出口类型,美元", "01010101,出口,3", "进出口方向.*不一致"),
    ("商品编码,贸易方式,美元", "01010101,一般贸易,3", "细分"),
    ("商品编码,收发货人注册地编码,美元", "01010101,310000,4", "细分"),
    ("商品编码,人民币,美元", "01010101,3,4", "匹配多列"),
    ("商品编码,人民币", "01010101,3", "币种或倍率.*不一致"),
    ("商品编码,万美元", "01010101,3", "币种或倍率.*不一致"),
    ("商品编码,美元", "1010101,3", "前导零"),
    ("商品编码,美元", '合计,3', "合计"),
    ("商品编码,美元", '01010101,3\n01010101,4', "重复"),
    ("商品编码,美元", '01010101,"1,23"', "数字格式"),
    ("商品编码,第一数量,美元", "01010101,3,4", "计量单位"),
    ("商品编码,,美元", '01010101,310000,4', "缺少表头"),
])
def test_ambiguous_or_conflicting_inputs_are_rejected(header, row, detail):
    with pytest.raises(ValueError, match=detail):
        parse(f"{header}\n{row}\n".encode(), "scope.csv", PORTAL)


def test_monthly_level_and_currency_cannot_be_inferred_from_filename():
    with pytest.raises(ValueError, match="CNHS 版本"):
        replace(PORTAL, classification_code="CNHS2023")
    with pytest.raises(ValueError, match="CNHS 版本"):
        replace(PORTAL, classification_code="H6")
    with pytest.raises(ValueError, match="币种"):
        replace(PORTAL, currency="EUR")
    scoped = replace(PORTAL, classification_code="H6", hs_level=6,
                     amount_scale=10_000, partner_code="001")
    parsed = parse("商品编码,贸易伙伴编码,万美元\n010101,1,2\n".encode(), "declared.csv", scoped)
    assert parsed.scope.partner_code == "001" and parsed.rows[0].amount == Decimal("20000")


def _book(*, another_sheet=False, formula=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "逐月"
    sheet.append(["自定义导出"])
    sheet.append(["Commodity Code", "Amount", "Currency"])
    sheet.append([1010101, "=1+1" if formula else 0.00000001, "USD"])
    sheet["A3"].number_format = "00000000"
    if another_sheet:
        book.create_sheet("说明")
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def test_excel_uses_selected_sheet_physical_row_and_excel_code_format():
    with pytest.raises(ValueError, match="工作表"):
        parse(_book(another_sheet=True), "scope.xlsx", PORTAL, header_row=2)
    parsed = parse(_book(another_sheet=True), "scope.xlsx", PORTAL, sheet="逐月", header_row=2)
    assert parsed.sheet == "逐月"
    assert parsed.rows[0].source_row == 3
    assert parsed.rows[0].cmd_code == "01010101"
    assert parsed.rows[0].amount == Decimal("0.00000001")


def test_excel_formula_xml_entity_and_legacy_binary_refused():
    with pytest.raises(ValueError, match="公式"):
        parse(_book(formula=True), "formula.xlsx", PORTAL, header_row=2)
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("bad.xml", b'<!DOCTYPE sheet [<!ENTITY name "blob">]><sheet />')
    with pytest.raises(ValueError, match="XML"):
        parse(data.getvalue(), "entity.xlsx", PORTAL)
    with pytest.raises(ValueError, match="另存"):
        parse(b"not legacy", "old.xls", PORTAL)


def test_csv_quoted_multiline_comments_keep_physical_source_row():
    data = '说明,"两\n行"\n商品编码,美元\n01010101,3\n'
    parsed = parse(data.encode(), "quoted.csv", PORTAL, header_row=3)
    assert parsed.rows[0].source_row == 4


def test_query_metadata_limits_scope_without_matching_table_columns():
    heading = (
        "进出口类型:,进口,起止时间:,2024年1月-1月,币制:,美元\n"
        "商品:,28046190,贸易伙伴:,502\n"
        "贸易方式:,,收发货人注册地:,\n"
    )
    data = heading + "商品编码,美元\n28046190,9\n"
    result = parse(data.encode(), "query.csv", PORTAL, header_row=4)
    assert result.rows[0].source_row == 5
    with pytest.raises(ValueError, match="单月"):
        parse(data.replace("1月-1月", "1月-2月").encode(), "wrong-month.csv", PORTAL, header_row=4)
    with pytest.raises(ValueError, match="细分"):
        parse(data.replace("贸易方式:,,", "贸易方式:,一般贸易,").encode(), "by-mode.csv", PORTAL, header_row=4)
    covered = replace(PORTAL, covered_codes=("28046190", "01010101"))
    with pytest.raises(ValueError, match="覆盖商品"):
        parse(data.encode(), "too-wide.csv", covered, header_row=4)

    with pytest.raises(ValueError, match='没有贸易伙伴编码'):
        parse(data.replace('贸易伙伴:,502', '贸易伙伴:,').encode(), 'world.csv', PORTAL, header_row=4)


def test_dimensions_must_be_identified_and_aggregated_before_publication():
    scope = replace(PORTAL, covered_codes=("01010101",))
    for column, value, error in (("企业类型", "民营企业", "细分"), ("企业类型", "", "细分"),
                                 ("用户自建分组", "组A", "待核对"), ("用户自建分组", "全部", "待核对")):
        raw = f"商品编码,美元,{column}\n01010101,100,{value}\n"
        with pytest.raises(ValueError, match=error):
            parse(raw.encode(), "统计.csv", scope)
    with pytest.raises(ValueError, match="空表"):
        parse("商品编码,美元,企业类型\n".encode(), "统计.csv", scope)
    with pytest.raises(ValueError, match="细分"):
        parse("商品编码,美元,企业类型\n01010101,100,总计\n01010101,20,民营企业\n".encode(),
              "统计.csv", scope)
    raw = "编号,美元,人民币,企业类型,收发货人注册地\n01010101,100,710,总计,全部\n"
    (aggregate,) = parse(raw.encode(), "统计.csv", scope, {"cmd_code": "编号", "amount": "美元"}).rows
    assert (aggregate.amount, aggregate.source_row) == (100, 2)


def test_structured_query_preamble_cannot_hide_a_slice():
    table = "商品编码,美元\n01010101,100\n"
    for preamble, error in (("企业类型：民营企业", "细分"),
                            ("进出口类型:,进口,企业类型,民营企业", "细分"),
                            ("自定义条件,特定子集", "待核对"),
                            ("自定义条件：特定子集", "待核对")):
        with pytest.raises(ValueError, match=error):
            parse((preamble + "\n" + table).encode(), "统计.csv", PORTAL, header_row=2)
    parsed = parse(("企业类型：不限\n" + table).encode(), "统计.csv", PORTAL, header_row=2)
    assert parsed.rows[0].source_row == 3
