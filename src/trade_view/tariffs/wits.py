"""UNCTAD TRAINS annual tariff series, one reporter/partner/product at a time."""

from __future__ import annotations

import json
import re
import time
from decimal import Decimal, InvalidOperation
from importlib.resources import files
from xml.etree.ElementTree import ParseError

import requests
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

# From https://wits.worldbank.org/API/V1/wits/datasource/trn/country/ALL
MARKETS = json.loads(files(__package__).joinpath('markets.json').read_text(encoding='utf8'))
CODES = {row[0]: k for k, row in MARKETS.items()}
CODES.update({'WLD': '000', 'EUU': '918'})
ROOT = 'https://wits.worldbank.org/API/V1/SDMX/V21/datasource/TRN'
METHODS = {'reported': '报告税率', 'aveestimated': '含估算从价等值'}
MAX_XML = 4 * 1024 * 1024


class UpstreamError(Exception):
    pass


def area(value):
    """Use the same codes for recognised jurisdictions throughout the two datasets."""
    code = str(value).strip().upper()
    if code.isascii() and code.isdigit() and len(code) <= 3:
        code = code.zfill(3)
    if not re.fullmatch('[A-Z0-9]{3}', code) or code == 'ALL':
        raise ValueError('经济体需使用三位代码或 ISO3')
    return CODES.get(code, code)


def series_url(reporter, partner, hs_code, method):
    if reporter not in MARKETS or not MARKETS[reporter][2]:
        raise ValueError('该经济体未列入 WITS 报告方目录')
    if partner != '000' and (partner not in MARKETS or not MARKETS[partner][3]):
        raise ValueError('该伙伴未列入 WITS 伙伴目录')
    if method not in METHODS or not re.fullmatch('[0-9]{6}', hs_code) or reporter == partner:
        raise ValueError('请检查六位 HS 编码、伙伴及税率口径')
    return f'{ROOT}/reporter/{reporter}/partner/{partner}/product/{hs_code}/year/all/datatype/{method}'


def _value(text, integer=False):
    if text in (None, '', 'NA', 'N/A', '..', 'NaN'):
        return None
    try:
        v = Decimal(text)
    except (InvalidOperation, ValueError):
        raise UpstreamError('WITS 返回了不可识别的数值') from None
    if not v.is_finite() or abs(v) > 1e9 or (integer and (v != int(v) or v < 0)):
        raise UpstreamError('WITS 数值超出范围')
    return int(v) if integer else float(v)


def parse(raw, reporter, partner, hs_code, method):
    try:
        doc = ElementTree.fromstring(raw, forbid_dtd=True)
    except (ParseError, DefusedXmlException, ValueError):
        raise UpstreamError('WITS 响应不是可验证的 SDMX XML，已保留旧数据') from None
    if not doc.tag.endswith('}StructureSpecificData') or len(raw) > MAX_XML:
        raise UpstreamError('WITS 响应格式不符')
    rows = {}
    for dataset in doc.findall('{*}DataSet'):
        if dataset.get('DATASOURCE') != 'TRN':
            raise UpstreamError('预期 TRAINS 数据')
        for series in dataset.findall('{*}Series'):
            if (
                series.get('FREQ'),
                series.get('REPORTER'),
                series.get('PARTNER'),
                series.get('PRODUCTCODE'),
                series.get('DATATYPE', '').lower(),
            ) != ('A', reporter, partner, hs_code, method):
                raise UpstreamError('WITS 返回的报告方、伙伴、商品或口径不匹配')
            for obs in series.findall('{*}Obs'):
                item = obs.attrib
                year = item.get('TIME_PERIOD', '')
                if (
                    not re.fullmatch('(19|20)[0-9]{2}', year)
                    or item.get('OBS_VALUE_MEASURE') != 'SimpleAverage'
                ):
                    raise UpstreamError('WITS 缺少年份或未提供简单平均口径')
                kind = item.get('TARIFFTYPE', '')
                ver = item.get('NOMENCODE', '')
                if not re.fullmatch('H[0-9]{1,2}', ver) or kind not in ('MFN', 'PREF'):
                    raise UpstreamError('WITS 返回了未知税种或 HS 版本')
                record = dict(
                    year=int(year),
                    edition=ver,
                    kind=kind,
                    rate=_value(item.get('OBS_VALUE')),
                    minimum=_value(item.get('MIN_RATE')),
                    maximum=_value(item.get('MAX_RATE')),
                    lines=_value(item.get('TOTALNOOFLINES'), True),
                    non_ad_valorem=_value(item.get('NBR_NA_LINES'), True),
                    pref_lines=_value(item.get('NBR_PREF_LINES'), True),
                    mfn_lines=_value(item.get('NBR_MFN_LINES'), True),
                    excluded=item.get('EXCLUDEDFROM', '')[:1200],
                )
                if year in rows and rows[year] != record:
                    raise UpstreamError('WITS 同一年出现不同记录，未覆盖历史')
                rows[year] = record
    if not rows:
        raise UpstreamError('WITS 未返回有效观测，未覆盖历史')
    return [rows[y] for y in sorted(rows)]


def retrieve(reporter, partner, hs_code, method):
    url = series_url(reporter, partner, hs_code, method)
    deadline = time.monotonic() + 105
    try:
        with requests.get(url, stream=True, timeout=(12, 90), allow_redirects=False) as res:
            data = bytearray()
            for chunk in res.iter_content(32768):
                if time.monotonic() > deadline or len(data) + len(chunk) > MAX_XML:
                    raise UpstreamError('WITS 下载超时或响应过大')
                data.extend(chunk)
            if res.status_code == 404 and b'NoRecordsFound' in data[:180]:
                return url, bytes(data), []
            if res.status_code != 200:
                raise UpstreamError(f'WITS 返回 HTTP {res.status_code}，请稍后重试')
    except requests.RequestException:
        raise UpstreamError('WITS 访问失败或超时，请检查网络后重试') from None
    return url, bytes(data), parse(bytes(data), reporter, partner, hs_code, method)
