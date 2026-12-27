"""Validate a single explicitly scoped customs CSV or XLSX export."""
from collections.abc import Iterator, Mapping
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
from io import BytesIO, StringIO
from pathlib import PurePath
import re
from typing import Any
import unicodedata
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_XLSX_BYTES = 100 * 1024 * 1024
MAX_ROWS = 100_000
MAX_COLUMNS = 96
MAX_HEADER_ROW = 100
MAX_CELL_CHARS = 4_000

ALIASES = {
    'cmd_code': ('商品编码', '商品代码', 'HS编码', 'HS代码', 'Commodity code', 'HS code'),
    'amount': ('金额', '统计金额', '贸易额', 'Amount', 'Trade value', '美元', '人民币', '人民币元',
               '美元值', '人民币值', '元', '千美元', '万美元', '千元', '万元', '百万美元',
               '百万元', '亿美元', '亿元', '人民币(元)', '人民币值(元)', '金额(美元)', '金额(人民币)', 'USD', 'CNY'),
    'quantity': ('第一数量', '数量', 'Quantity', 'Primary quantity'),
    'quantity_unit': ('第一计量单位', '第一数量单位', '数量单位', '计量单位', 'Quantity unit', 'Primary quantity unit'),
    'secondary_quantity': ('第二数量', 'Secondary quantity'),
    'secondary_quantity_unit': ('第二计量单位', '第二数量单位', 'Secondary quantity unit'),
    'period': ('数据年月', '统计年月', '年月', '统计月', 'Period', 'Month'),
    'partner_code': ('贸易伙伴编码', '贸易伙伴代码', '伙伴编码', '伙伴代码', '原产国编码',
                     '目的国编码', 'Partner code'),
    'flow_code': ('进出口类型', '进出口方向', '贸易流向', 'Flow', 'Flow code'),
    'currency': ('币制', '币种', 'Currency'),
    'classification_code': ('商品分类版本', '税则版本', 'HS版本', 'Classification code', 'HS version'),
}

DOLLAR_HEADERS = {
    '美元': 1, '美元值': 1, '金额(美元)': 1, 'usd': 1, '千美元': 1000, '万美元': 10_000,
    '百万美元': 1_000_000, '亿美元': 100_000_000,
}
YUAN_HEADERS = {
    '人民币': 1, '人民币元': 1, '人民币值': 1, '金额(人民币)': 1, '元': 1, '人民币(元)': 1,
    '人民币值(元)': 1, 'cny': 1, '千元': 1000, '万元': 10_000, '百万元': 1_000_000, '亿元': 100_000_000,
}
SCALES = (1, 1000, 10_000, 1_000_000, 100_000_000)
SLICE_HEADERS = frozenset({
    '贸易方式', '贸易方式代码', '贸易方式编码', '贸易方式名称', 'trade mode', 'trade mode code',
    '收发货人注册地', '收发货人注册地编码', '收发货人注册地名称', '收发货人所属省市',
    '运输方式', '运输方式代码', '运输方式编码', '运输方式名称', 'transport mode', 'transport mode code',
    '境内货源地', '境内目的地', '关别', '企业性质', '企业类型', '企业所有制', 'customs office',
    'enterprise type', 'enterprise ownership', 'ownership type',
})
# Label columns describe a bound field. Other unmapped headings can be statistical
# dimensions, including dimensions an older importer has never encountered.
DESCRIPTIONS = {
    'cmd_code': {'商品名称', '商品中文名称', '商品英文名称', 'commodity name', 'commodity description'},
    'partner_code': {'贸易伙伴名称', '伙伴名称', '原产国名称', '目的国名称', 'partner name'},
}
EXPLICIT_TOTALS = frozenset({'合计', '全部', '总计', '所有', '不限', 'total', 'all'})
TOTAL_LABELS = EXPLICIT_TOTALS | {''}
NULL_LABELS = frozenset({'', '--', '—', '–', '-', '未公布', '不详', 'na', 'n/a', 'null', '暂无'})
NUMBER = re.compile(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?\Z')
CURRENCY_CODES = {'USD': 'USD', '美元': 'USD', 'CNY': 'CNY', 'RMB': 'CNY',
                  '人民币': 'CNY', '人民币元': 'CNY', '元': 'CNY'}
FLOW_CODES = {'X': 'X', '出口': 'X', 'EXPORT': 'X', 'M': 'M', '进口': 'M', 'IMPORT': 'M'}


def _label(value: Any) -> str:
    if value is None:
        return ''
    return unicodedata.normalize('NFKC', str(value)).strip()


def _period(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        if value.day != 1:
            raise ValueError('月度日期必须是该月1日')
        return f'{value.year:04d}{value.month:02d}'
    match = re.fullmatch(r'([1-9][0-9]{3})(?:[./-]|年)?([0-9]{1,2})月?', _label(value))
    if not match or not 1 <= int(match[2]) <= 12:
        raise ValueError('月份须为有效年月，例如 202401')
    return f'{match[1]}{int(match[2]):02d}'


def _partner(value: Any) -> str:
    text = _label(value)
    if not re.fullmatch(r'[0-9]{1,3}', text) or int(text) == 0:
        raise ValueError('贸易伙伴须使用中国海关按三位表示的原生数字编码')
    return text.zfill(3)


def _commodity(value: Any, level: int) -> str:
    text = _label(value)
    if not re.fullmatch(rf'[0-9]{{{level}}}', text):
        raise ValueError(f'商品编码须为 {level} 位数字。请检查合计、混合层级或表格丢失的前导零')
    return text


@dataclass(frozen=True)
class Scope:
    period: str
    flow_code: str
    classification_code: str
    partner_code: str
    currency: str
    hs_level: int
    covered_codes: tuple[str, ...] = ()
    amount_scale: int = 1

    def __post_init__(self):
        period = _period(self.period)
        classification = _label(self.classification_code).upper()
        partner = _partner(self.partner_code)
        flow = FLOW_CODES.get(_label(self.flow_code).upper())
        currency = CURRENCY_CODES.get(_label(self.currency).upper())
        if not flow or not currency:
            raise ValueError('请指定进出口方向和币种（人民币或美元）')
        if type(self.hs_level) is not int or not (
            classification == f'CNHS{period[:4]}' and self.hs_level == 8
            or re.fullmatch(r'H[0-6]', classification) and self.hs_level in (2, 4, 6)
        ):
            raise ValueError('中国海关 8 位商品需要填写对应数据年份的 CNHS 版本，HS 版本仅接受已汇总的 2、4、6 位')
        if type(self.amount_scale) is not int or self.amount_scale not in SCALES:
            raise ValueError('金额倍率须为 1、1000、10000、1000000 或 100000000')
        if not isinstance(self.covered_codes, (list, tuple)) or len(self.covered_codes) > MAX_ROWS:
            raise ValueError('覆盖商品须为明确的商品编码列表')
        covered = tuple(sorted({_commodity(code, self.hs_level) for code in self.covered_codes}))
        object.__setattr__(self, 'period', period)
        object.__setattr__(self, 'flow_code', flow)
        object.__setattr__(self, 'classification_code', classification)
        object.__setattr__(self, 'partner_code', partner)
        object.__setattr__(self, 'currency', currency)
        object.__setattr__(self, 'covered_codes', covered)


@dataclass(frozen=True)
class Row:
    cmd_code: str
    amount: Decimal | None
    quantity: Decimal | None
    quantity_unit: str | None
    source_row: int
    secondary_quantity: Decimal | None = None
    secondary_quantity_unit: str | None = None


@dataclass(frozen=True)
class Parsed:
    rows: tuple[Row, ...]
    scope: Scope
    mapping: dict[str, str]
    sheet: str | None
    header_row: int
    warnings: tuple[str, ...] = ()


def _decimal(value: Any) -> Decimal | None:
    text = _label(value)
    if text.casefold() in NULL_LABELS:
        return None
    if type(value) is float:
        number = Decimal(text)
    else:
        if len(text) > 45 or not NUMBER.fullmatch(text):
            raise ValueError('数字格式无效。可使用小数和正确的千位分隔，空值保持未提供')
        number = Decimal(text.replace(',', ''))
    if not number.is_finite() or number < 0 or number.adjusted() > 23 or number.as_tuple().exponent < -12:
        raise ValueError('数字超出可入库的精度范围')
    return number


def _measure(value: Any, raw_unit: Any) -> tuple[Decimal | None, str | None]:
    quantity = _decimal(value)
    unit = _label(raw_unit)
    if unit.casefold() in NULL_LABELS:
        if quantity in (None, 0):
            return None, None
        raise ValueError('有数量时必须提供计量单位')
    if len(unit) > 40:
        raise ValueError('计量单位过长')
    return quantity, unit


def _cell(cell: Any) -> Any:
    if getattr(cell, 'data_type', None) == 'f':
        raise ValueError('导入表包含公式。请使用官方原表或导出为已核对的静态数值')
    value = cell.value
    if type(value) is int and re.fullmatch(r'0{2,10}', getattr(cell, 'number_format', '') or ''):
        return str(value).zfill(len(cell.number_format))
    return value


def _csv_rows(data: bytes) -> Iterator[tuple[int, tuple[Any, ...]]]:
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            source = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError('CSV 请使用 UTF-8 或 GB18030 编码')
    if '\0' in source:
        raise ValueError('CSV 包含二进制字符或使用了不支持的编码')
    reader = csv.reader(StringIO(source, newline=''), strict=True)
    try:
        while True:
            first_line = reader.line_num + 1
            yield first_line, tuple(next(reader))
    except StopIteration:
        return
    except csv.Error as exc:
        raise ValueError(f'CSV 第 {reader.line_num} 行格式无效') from exc


def _check_xlsx(data: bytes) -> None:
    with ZipFile(BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > 256 or sum(item.file_size for item in members) > MAX_XLSX_BYTES:
            raise ValueError('XLSX 解压大小或文件数量超出上限')
        for item in members:
            if not item.filename.endswith(('.xml', '.rels')):
                continue
            with archive.open(item) as stream:
                tail = b''
                while chunk := stream.read(65536):
                    current = tail + chunk
                    xml = current.upper()
                    if b'<!DOCTYPE' in xml or b'<!ENTITY' in xml or b'\0' in current:
                        raise ValueError('XLSX 包含不支持的 XML 结构')
                    tail = current[-12:]


def _xlsx_rows(data: bytes, sheet: str | None):
    _check_xlsx(data)
    book = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        if sheet is None:
            if len(book.sheetnames) != 1:
                raise ValueError('工作簿包含多个工作表，请先明确选择一个工作表')
            sheet = book.sheetnames[0]
        if sheet not in book.sheetnames:
            raise ValueError('指定的工作表不存在')
        table = book[sheet]
        if table.max_column and table.max_column > MAX_COLUMNS:
            raise ValueError('工作表列数超出上限')
        table.reset_dimensions()
        yield sheet
        for line, row in enumerate(table.iter_rows(), start=1):
            yield line, tuple(_cell(cell) for cell in row)
    finally:
        book.close()


def _columns(headers: tuple[Any, ...], mapping: Mapping[str, str] | None):
    names = tuple(_label(head) for head in headers)
    indexes = {head.casefold(): index for index, head in enumerate(names) if head}
    if len(indexes) != sum(bool(head) for head in names):
        raise ValueError('存在重名列，需提供可唯一识别的列标题')
    if mapping is not None and (not isinstance(mapping, Mapping) or set(mapping) - set(ALIASES)):
        raise ValueError('字段映射包含未经支持的目标字段')
    bound = {}
    for field, aliases in ALIASES.items():
        if mapping and field in mapping:
            name = _label(mapping[field]).casefold()
            if name not in indexes:
                raise ValueError(f'字段 {field} 指定的列不存在')
            bound[field] = indexes[name]
            continue
        candidates = [indexes[name.casefold()] for name in aliases if name.casefold() in indexes]
        if len(candidates) > 1:
            raise ValueError(f'字段 {field} 匹配多列，请明确指定使用哪一列')
        if candidates:
            bound[field] = candidates[0]
    if len(set(bound.values())) != len(bound):
        raise ValueError('同一原表列不能同时用于多个字段')
    if 'cmd_code' not in bound or 'amount' not in bound:
        raise ValueError('缺少商品编码或金额列，请检查表头行和字段映射')
    for field, index in bound.items():
        name = names[index].casefold()
        if name in SLICE_HEADERS or any(name in labels for labels in DESCRIPTIONS.values()):
            raise ValueError(f'原表列“{names[index]}”不能映射为 {field}')
        if any(other != field and name in {alias.casefold() for alias in aliases}
               for other, aliases in ALIASES.items()):
            raise ValueError(f'原表列“{names[index]}”与所选字段 {field} 不符')
    slices = tuple(indexes[name] for name in SLICE_HEADERS if name in indexes)
    allowed = set(bound.values()) | set(slices)
    for field, labels in DESCRIPTIONS.items():
        if field in bound:
            allowed.update(indexes[name] for name in labels if name in indexes)
    # A file can give the same amount in two currencies with a user-selected column.
    if mapping and 'amount' in mapping:
        allowed.update(index for name, index in indexes.items() if _expected_currency(name))
    unknown = [names[index] for index in indexes.values() if index not in allowed]
    if unknown:
        raise ValueError('有待核对的原表列：' + '、'.join(unknown) + '。请明确字段映射或导出已核对的汇总口径')
    return names, bound, slices


def _expected_currency(header: str) -> tuple[str, int] | None:
    if header.casefold() in DOLLAR_HEADERS:
        return 'USD', DOLLAR_HEADERS[header.casefold()]
    if header.casefold() in YUAN_HEADERS:
        return 'CNY', YUAN_HEADERS[header.casefold()]
    return None


def _make_row(values: tuple[Any, ...], line: int, scope: Scope, columns: dict[str, int]):
    get = lambda field: values[columns[field]] if field in columns else None
    checks = {
        'period': (scope.period, _period, '统计年月'),
        'partner_code': (scope.partner_code, _partner, '贸易伙伴'),
        'flow_code': (scope.flow_code, lambda v: FLOW_CODES.get(_label(v).upper()), '进出口方向'),
        'currency': (scope.currency, lambda v: CURRENCY_CODES.get(_label(v).upper()), '币种'),
        'classification_code': (scope.classification_code, lambda v: _label(v).upper(), '商品分类版本'),
    }
    for field, (expected, normalizer, description) in checks.items():
        if field in columns and normalizer(get(field)) != expected:
            raise ValueError(f'{description}与所填导入范围不一致')
    code = _commodity(get('cmd_code'), scope.hs_level)
    amount = _decimal(get('amount'))
    quantity, unit = _measure(get('quantity'), get('quantity_unit'))
    second, second_unit = _measure(get('secondary_quantity'), get('secondary_quantity_unit'))
    if amount is not None:
        with localcontext() as context:
            context.prec = 48
            amount *= scope.amount_scale
    return Row(code, amount, quantity, unit, line, second, second_unit)


def _preamble_conditions(fields: tuple[Any, ...]):
    labels = [_label(value) for value in fields]
    known = SLICE_HEADERS | {'进出口类型', '币制', '贸易伙伴', '起止时间', '商品',
                             '说明', '来源', '导出时间', '制表时间'}
    index = 0
    while index < len(labels):
        text = labels[index]
        index += 1
        if not text:
            continue
        parts = re.split(r'[:=]', text, maxsplit=1)
        name = parts[0].strip().casefold()
        if name not in known:
            # A stand-alone unstructured title above the table has no filter fields.
            if len(parts) == 1 and sum(bool(cell) for cell in labels) == 1:
                continue
            raise ValueError(f'原表含待核对的查询条件“{name}”')
        value = parts[1].strip() if len(parts) == 2 else ''
        if not value and index < len(labels):
            value = labels[index]
            index += 1
        yield name, value


def _check_preamble(fields: tuple[Any, ...], scope: Scope) -> bool:
    # Conditions in an export header restrict all rows, even without dimension columns.
    partner_unfiltered = False
    for name, value in _preamble_conditions(fields):
        if name == '贸易伙伴':
            if value.casefold() in TOTAL_LABELS:
                partner_unfiltered = True
            elif _partner(value) != scope.partner_code:
                raise ValueError('原表查询条件中的贸易伙伴与所填范围不一致')
        elif name == '进出口类型' and value and FLOW_CODES.get(value.upper()) != scope.flow_code:
            raise ValueError('原表查询条件中的进出口类型与所填范围不一致')
        elif name == '币制' and value and CURRENCY_CODES.get(value.upper()) != scope.currency:
            raise ValueError('原表查询条件中的币制与所填范围不一致')
        elif name in SLICE_HEADERS and value.casefold() not in TOTAL_LABELS:
            raise ValueError(f'原表查询条件按{name}细分，请导出该口径不加细分的表格')
        elif name == '起止时间' and value:
            match = re.fullmatch(r'([1-9][0-9]{3})年([0-9]{1,2})月\s*[-–至]\s*(?:([1-9][0-9]{3})年)?([0-9]{1,2})月', value)
            if match:
                start = _period(f'{match[1]}-{match[2]}')
                end = _period(f'{match[3] or match[1]}-{match[4]}')
            else:
                start = end = _period(value)
            if start != end or start != scope.period:
                raise ValueError('原表查询条件须为同一个声明月份，请按单月重新导出')
        elif name == '商品' and scope.covered_codes and value.casefold() not in TOTAL_LABELS:
            codes = set(filter(None, re.split(r'[,;、\s]+', value)))
            if not set(scope.covered_codes).issubset(codes):
                raise ValueError('声明的覆盖商品超出原表查询条件')
    return partner_unfiltered


def _parse_rows(records, scope: Scope, mapping: Mapping[str, str] | None, header_row: int, sheet: str | None):
    bound = None
    parsed = []
    seen = set()
    permitted = set(scope.covered_codes)
    warnings = []
    partner_unfiltered = False
    for line, fields in records:
        if line > MAX_ROWS + MAX_HEADER_ROW:
            raise ValueError('表格行数超出上限')
        if len(fields) > MAX_COLUMNS or any(len(_label(cell)) > MAX_CELL_CHARS for cell in fields):
            raise ValueError(f'原表第 {line} 行列数或单元格长度超出上限')
        if line < header_row:
            partner_unfiltered = _check_preamble(fields, scope) or partner_unfiltered
            continue
        if line == header_row:
            names, bound, slices = _columns(fields, mapping)
            if partner_unfiltered and 'partner_code' not in bound:
                raise ValueError('原表未按贸易伙伴筛选，也没有贸易伙伴编码列')
            currency_header = _expected_currency(names[bound['amount']])
            if currency_header and currency_header != (scope.currency, scope.amount_scale):
                raise ValueError('金额列标题中的币种或倍率与所填导入范围不一致')
            if not all(field in bound for field in ('period', 'partner_code', 'flow_code', 'classification_code')):
                warnings.append('部分统计维度在数据行中没有独立列，将以所填查询条件为准')
            if not permitted:
                warnings.append('按原表中明确存在的商品记录导入，未列出的编码保持未知')
            continue
        if bound is None or not any(_label(value) for value in fields):
            continue
        try:
            if len(fields) > len(names) and any(_label(value) for value in fields[len(names):]):
                raise ValueError('数据宽度超过表头')
            normalized = fields[:len(names)] + (None,) * max(0, len(names) - len(fields))
            if any(not names[index] and _label(value) for index, value in enumerate(normalized)):
                raise ValueError('带数据的列缺少表头')
            if any(_label(normalized[index]).casefold() not in EXPLICIT_TOTALS for index in slices):
                raise ValueError('细分列必须明确标注合计或不限；请重新导出该口径的汇总表')
            row = _make_row(normalized, line, scope, bound)
            if row.cmd_code in seen:
                raise ValueError('同一商品编码重复，请检查混合合计、细分维度或重复行')
            if permitted and row.cmd_code not in permitted:
                raise ValueError('商品编码超出已声明的覆盖范围')
            if len(parsed) == MAX_ROWS:
                raise ValueError('数据行数超出上限')
            seen.add(row.cmd_code)
            parsed.append(row)
        except ValueError as exc:
            raise ValueError(f'原表第 {line} 行：{exc}') from exc
    if bound is None:
        raise ValueError('指定的表头行在文件中不存在')
    if not parsed and slices:
        raise ValueError('有细分列的空表无法确认合计口径，请核对原查询并导出汇总表')
    if not parsed and not permitted:
        raise ValueError('表中没有数据行。空结果须填明原查询覆盖的精确商品编码')
    return Parsed(tuple(parsed), scope, {field: names[index] for field, index in bound.items()},
                  sheet, header_row, tuple(warnings))


def parse(data: bytes, filename: str, scope: Scope, mapping: Mapping[str, str] | None = None,
          *, sheet: str | None = None, header_row: int = 1) -> Parsed:
    if not data or len(data) > MAX_FILE_BYTES:
        raise ValueError('导入文件为空或超过 20 MiB')
    if type(header_row) is not int or not 1 <= header_row <= MAX_HEADER_ROW:
        raise ValueError('表头行须在第 1 至 100 行内')
    extension = PurePath(filename).suffix.lower()
    if extension == '.csv':
        if sheet:
            raise ValueError('CSV 文件没有工作表')
        return _parse_rows(_csv_rows(data), scope, mapping, header_row, None)
    if extension == '.xlsx':
        try:
            rows = _xlsx_rows(data, sheet or None)
            try:
                resolved_sheet = next(rows)
                return _parse_rows(rows, scope, mapping, header_row, resolved_sheet)
            finally:
                rows.close()
        except (BadZipFile, InvalidFileException, ParseError, RuntimeError, KeyError, IndexError, TypeError, OSError) as exc:
            raise ValueError('XLSX 工作簿损坏、加密或格式无效') from exc
    raise ValueError('请上传 CSV 或 XLSX。旧版 XLS 可先另存为 XLSX')
