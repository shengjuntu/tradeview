"""Preview-first, explicit column mapping for user-supplied tariff action tables."""

from __future__ import annotations

import csv
import itertools
import re
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import TextIOWrapper
from pathlib import PurePosixPath
from zipfile import ZipFile, BadZipFile

from .store import connection, digest, encode, stamp
from .wits import area

PORTAL = 'https://ttd.wto.org/en/download/tariff-actions/six-digit'
FILE_LIMIT = 256 * 1024**2
TEXT_LIMIT = 2 * 1024**3
MAX_COLS = 300
FIELDS = {
    'reporter': (
        '进口方',
        [
            'reporter',
            'reportercode',
            'reporteriso3',
            'reporteriso',
            'importer',
            'importercode',
            'importeriso3',
            'importing economy',
            'reporting economy',
            '进口国',
            '进口方',
            '报告方',
        ],
    ),
    'partner': (
        '伙伴',
        [
            'partner',
            'partnercode',
            'partneriso',
            'partneriso3',
            'exporter',
            'exporteriso3',
            'exportercode',
            'tradingpartner',
            'origin',
            '出口国',
            '原产国',
            '伙伴',
        ],
    ),
    'hs': (
        'HS6',
        [
            'hs',
            'hs6',
            'hs6code',
            'hscode',
            'hs6digit',
            'hs6digitcode',
            'product',
            'productcode',
            '商品编码',
            '税号',
        ],
    ),
    'effective': (
        '实施日期',
        [
            'date',
            'implementationdate',
            'dateofimplementation',
            'dateimplemented',
            'dateimplementedfrom',
            'effective',
            'effectivedate',
            'startdate',
            '实施日期',
            '生效日期',
        ],
    ),
    'before': (
        '调整前税率',
        [
            'before',
            'oldrate',
            'ratebefore',
            'previoustariff',
            'previousrate',
            'oldtariff',
            '原税率',
            '调整前税率',
        ],
    ),
    'after': (
        '当期或调整后税率',
        [
            'rate',
            'newrate',
            'tariffrate',
            'effectiveappliedrate',
            'appliedrate',
            'effectivelyappliedduty',
            'effectivelyappliedrate',
            'newtariff',
            'tariffafter',
            'after',
            'appliedtariff',
            'rateafter',
            '调整后税率',
            '税率',
        ],
    ),
    'delta': (
        '变动幅度',
        [
            'change',
            'tariffchange',
            'changepp',
            'changeinrate',
            'dutychange',
            'delta',
            '变动',
            '变动幅度',
        ],
    ),
    'edition': (
        'HS 版本',
        ['nomenclature', 'hsversion', 'hsvintage', 'hsrevision', 'nomencode', 'hs版本'],
    ),
    'measure': (
        '措施或税率类型',
        [
            'tarifftype',
            'dutytype',
            'measure',
            'action',
            'measuretype',
            'policy',
            'type',
            '政策类型',
            '措施',
        ],
    ),
    'reference': (
        '文件出处',
        ['source', 'reference', 'url', 'link', 'document', 'sourceurl', '来源', '文件出处'],
    ),
}
REQUIRED = {'reporter', 'partner', 'hs', 'effective'}
EMPTY = {'', '..', 'NA', 'N/A', 'NAN', 'NULL', '-', '—', '.'}


def clean(v):
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return '' if v is None else str(v).strip()


def _norm(value):
    return re.sub(r'[^a-z0-9\u4e00-\u9fff]', '', value.casefold())


def mapping_for(headers):
    result = {}
    for key, (_, aliases) in FIELDS.items():
        matches = [i for i, h in enumerate(headers) if _norm(h) in {_norm(x) for x in aliases}]
        if len(matches) == 1:
            result[key] = matches[0]
    return result


class ChooseTable(Exception):
    def __init__(self, names):
        self.names = names


def _member(names, selected):
    if not names or len(names) > 500 or len(names) != len(set(names)):
        raise ValueError('未找到可读取的数据表，或表名重复、数量过多')
    if len(names) > 1 and not selected:
        raise ChooseTable(names)
    name = selected or names[0]
    if name not in names:
        raise ValueError('指定的表不存在，请重新预览')
    return name


@contextmanager
def rows(file, name, member='', header_row=1):
    if not isinstance(header_row, int) or not 1 <= header_row <= 50:
        raise ValueError('请选择 1 到 50 之间的表头行')
    file.seek(0)
    ext = PurePosixPath(name).suffix.lower()
    if ext not in {'.csv', '.tsv', '.zip', '.xlsx'}:
        raise ValueError('仅接受 CSV、TSV、含这些文件的 ZIP 或 XLSX')
    archive = book = reader = None
    try:
        if ext in ('.zip', '.xlsx'):
            archive = ZipFile(file)
            if len(archive.infolist()) > 2500 or any(i.flag_bits & 1 for i in archive.infolist()):
                raise ValueError('拒绝加密或成员过多的文件')
        if ext == '.xlsx':
            from openpyxl import load_workbook

            if sum(i.file_size for i in archive.infolist()) > 256 * 1024**2:
                raise ValueError('工作簿过大，请先保存为 CSV')
            archive.close()
            file.seek(0)
            book = load_workbook(file, read_only=True, data_only=True, keep_links=False)
            names = [ws.title for ws in book.worksheets]
            member = _member(names, member)
            sheet = book[member]
            if (sheet.max_column or 0) > MAX_COLS:
                raise ValueError('工作表列过多')
            stream = sheet.iter_rows(values_only=True)
        else:
            if ext == '.zip':
                names = [
                    info.filename
                    for info in archive.infolist()
                    if not info.is_dir()
                    and info.filename.lower().endswith(('.csv', '.tsv'))
                    and not info.filename.startswith('__MACOSX/')
                    and len(info.filename) <= 380
                ]
                member = _member(names, member)
                if archive.getinfo(member).file_size > TEXT_LIMIT:
                    raise ValueError('单个解压表超过 2 GiB，请先按经济体分表')
                stream_file = archive.open(member)
            else:
                names = [name]
                member = _member(names, member)
                stream_file = file
            reader = TextIOWrapper(stream_file, encoding='utf-8-sig', newline='')
            sample = reader.read(16384)
            reader.seek(0)
            try:
                delimiter = csv.Sniffer().sniff(sample, delimiters=',;\t|').delimiter
            except csv.Error:
                delimiter = '\t' if member.lower().endswith('.tsv') else ','
            stream = csv.reader(reader, delimiter=delimiter, strict=True)
        headers = [clean(h) for h in next(itertools.islice(stream, header_row - 1, None), ())]
        if not 4 <= len(headers) <= MAX_COLS or any(len(h) > 250 for h in headers):
            raise ValueError('表头无法识别，请核对表头行及文件格式')

        def generate():
            for line, vals in enumerate(stream, header_row + 1):
                cells = [clean(v) for v in vals]
                if not any(cells):
                    continue
                if len(cells) != len(headers):
                    raise ValueError(f'第 {line} 行列数与表头不符')
                yield line, cells

        yield names, member, headers, generate()
    except (
        BadZipFile,
        KeyError,
        UnicodeError,
        csv.Error,
        EOFError,
        NotImplementedError,
        SyntaxError,
    ) as exc:
        raise ValueError('表格无法读取，请确认 ZIP 完整、文本为 UTF-8，或另存 CSV') from exc
    finally:
        if reader and ext == '.zip':
            reader.close()
        elif reader:
            reader.detach()
        if book:
            book.close()
        if archive:
            archive.close()


def preview(file, name, member, header_row, sha):
    try:
        return _preview(file, name, member, header_row, sha)
    except ChooseTable as exc:
        return dict(name=name, sha=sha, members=exc.names, member=exc.names[0], choose=True)


def _preview(file, name, member, header_row, sha):
    with rows(file, name, member, header_row) as (names, selected, headers, stream):
        sample = [[s[:220] for s in row] for _, row in itertools.islice(stream, 4)]
        if not sample:
            raise ValueError('没有可预览的记录')
        return dict(
            name=name,
            sha=sha,
            members=names,
            member=selected,
            headers=headers,
            sample=sample,
            mapping=mapping_for(headers),
            header_row=header_row,
            fields={k: v[0] for k, v in FIELDS.items()},
        )


def _number(text, unit, delta=False):
    if text.upper() in EMPTY:
        return None
    if len(text) > 40:
        raise ValueError('数值过长')
    explicit = text.endswith(('%', '％'))
    if explicit and unit == 'fraction':
        raise ValueError('带百分号的数值请使用百分数口径')
    try:
        value = Decimal(text[:-1] if explicit else text)
        if not value.is_finite() or value.adjusted() < -20 or abs(value) > 1000000:
            raise ValueError('税率异常')
        if unit == 'fraction':
            value *= 100
        if value < 0 and not delta:
            raise ValueError('税率为负，请检查税率与变动列')
        return float(value)
    except InvalidOperation:
        raise ValueError('税率应为数值或空白，不支持混合税表达式') from None


def _day(value):
    if not re.fullmatch(r'(?:19|20)\d{2}(?:-\d\d-\d\d|/\d\d/\d\d|\d{4})', value):
        raise ValueError('实施日请用 YYYY-MM-DD 或 YYYYMMDD')
    t = value.replace('/', '').replace('-', '')
    return date(int(t[:4]), int(t[4:6]), int(t[6:])).isoformat()


def convert(values, mapping, unit):
    def col(key):
        return values[mapping[key]] if key in mapping else ''

    hs = col('hs')
    if not re.fullmatch('[0-9]{5,6}', hs) or hs.zfill(6).startswith('00'):
        raise ValueError('HS6 需为六位数字，可补一个前导零')
    reporter, partner = area(col('reporter')), area(col('partner'))
    if reporter == partner or reporter == '000' or {reporter, partner} & EMPTY:
        raise ValueError('请核对进口方与伙伴')
    effective = _day(col('effective'))
    before = _number(col('before'), unit)
    after = _number(col('after'), unit)
    delta = _number(col('delta'), unit, True)
    if after is None and delta is None:
        raise ValueError('当期税率与变动幅度不能同时缺失')
    if any(len(col(k)) > 800 for k in ('reference', 'measure', 'edition')):
        raise ValueError('类型或出处字段过长')
    details = dict(
        before=before,
        after=after,
        delta=delta,
        edition=col('edition'),
        measure=col('measure'),
        reference=col('reference'),
    )
    return reporter, partner, hs.zfill(6), effective, encode(details)


def commit(root, file, name, member, header_row, sha, settings):
    if settings.get('sha') != sha or not member:
        raise ValueError('文件已变动或未预览，请重新选择')
    release = _day(settings['release'])
    unit = settings['unit']
    mapping = settings['mapping']
    if (
        not REQUIRED.issubset(mapping)
        or not {'after', 'delta'}.intersection(mapping)
        or set(mapping) - FIELDS.keys()
        or len(set(mapping.values())) != len(mapping)
        or unit not in {'percent', 'fraction'}
    ):
        raise ValueError('请核对四个必填维度，至少设置当期税率或变动幅度，各列不能重复')
    opts = dict(member=member, header_row=header_row, unit=unit, mapping=mapping)
    key = digest(encode([sha, release, opts]).encode())
    with rows(file, name, member, header_row) as (_, sel, headers, stream), connection(root) as db:
        if any(type(v) != int or not 0 <= v < len(headers) for v in mapping.values()):
            raise ValueError('列索引无效')
        db.execute('BEGIN IMMEDIATE')
        prior = db.execute('SELECT id,n FROM imports WHERE identity=?', (key,)).fetchone()
        if prior:
            return dict(batch=prior['id'], count=prior['n'], duplicate=True)
        batch = db.execute(
            """INSERT INTO imports(source,source_name,release,created,sha,settings,n,identity)
                    VALUES('wto',?,?,?,?,?,0,?)""",
            (name, release, stamp(), sha, encode(opts), key),
        ).lastrowid
        total = 0
        example = None

        def records():
            nonlocal total, example
            for line, vals in stream:
                try:
                    r, p, hs, day, raw = convert(vals, mapping, unit)
                except ValueError as exc:
                    raise ValueError(f'第 {line} 行导入失败，已回滚。{exc}') from None
                total += 1
                if example is None:
                    example = dict(reporter=r, partner=p, hs=hs, effective=day)
                yield batch, r, p, hs, day, line, raw

        db.executemany('INSERT INTO actions VALUES(?,?,?,?,?,?,?)', records())
        if not total:
            raise ValueError('空表不导入')
        db.execute('UPDATE imports SET n=? WHERE id=?', (total, batch))
        return dict(batch=batch, count=total, example=example, duplicate=False)
