"""Bounded WITS downloads. An explicit lack of records differs from an error."""

from __future__ import annotations

import re
import time
from collections import Counter
from xml.etree.ElementTree import ParseError

import requests
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from . import wits
from .store import digest

PRODUCTS = "https://wits.worldbank.org/API/V1/wits/datasource/trn/product/all"
LIMIT = 16 * 1024**2


class SlowDown(wits.UpstreamError):
    pass


def url(code, year):
    return f"{wits.ROOT}/reporter/{code}/partner/000/product/all/year/{year}/datatype/reported"


def download(address):
    deadline = time.monotonic() + 100
    try:
        with requests.get(
            address, timeout=(10, 60), stream=True, allow_redirects=False
        ) as res:
            if res.status_code == 429:
                raise SlowDown("WITS 请求限流，30 分钟后继续")
            buf = bytearray()
            for chunk in res.iter_content(65536):
                buf.extend(chunk)
                if len(buf) > LIMIT or time.monotonic() > deadline:
                    raise wits.UpstreamError("WITS 文件过大或超时")
            if res.status_code == 404 and b"NoRecordsFound" in buf[:180]:
                return None
            if res.status_code != 200:
                raise wits.UpstreamError(f"WITS HTTP {res.status_code}")
            return bytes(buf)
    except requests.RequestException:
        raise wits.UpstreamError("WITS 连接失败或超时") from None


def _doc(raw):
    try:
        if raw and len(raw) <= LIMIT:
            return ElementTree.fromstring(raw, forbid_dtd=True)
    except (ParseError, DefusedXmlException, ValueError):
        pass
    raise wits.UpstreamError("WITS 文件未通过 XML 校验")


def products(raw):
    doc = _doc(raw)
    labels = {}
    for node in doc.findall(".//{*}product"):
        code = node.get("productcode", "")
        label = node.findtext("{*}productdescription", "").strip()
        if re.fullmatch("[0-9]{6}", code) and label:
            labels[code] = re.sub(r"^\d{6}\s*--\s*", "", label)[:300]
    if not labels or doc.get("datasourcecode") != "TRN":
        raise wits.UpstreamError("商品目录为空或来源不符")
    return labels


def parse(raw, reporter, year):
    doc = _doc(raw)
    if not doc.tag.endswith("}StructureSpecificData"):
        raise wits.UpstreamError("税表格式不符")
    rows = {}
    for ds in doc.findall("{*}DataSet"):
        if ds.get("DATASOURCE") != "TRN":
            raise wits.UpstreamError("税表来源不符")
        for s in ds.findall("{*}Series"):
            hs = s.get("PRODUCTCODE", "")
            if (
                s.get("FREQ") != "A"
                or s.get("DATATYPE", "").lower() != "reported"
                or s.get("REPORTER") != reporter
                or s.get("PARTNER") != "000"
                or not re.fullmatch("[0-9]{6}", hs)
                or hs in rows
            ):
                raise wits.UpstreamError("税表出现重复编码或查询维度不符")
            obs = s.findall("{*}Obs")
            if len(obs) != 1:
                raise wits.UpstreamError("同一税号缺少记录或出现歧义")
            a = obs[0]
            edition = a.get("NOMENCODE", "")
            if (
                a.get("TIME_PERIOD") != str(year)
                or a.get("TARIFFTYPE") != "MFN"
                or a.get("OBS_VALUE_MEASURE") != "SimpleAverage"
                or not re.fullmatch(r"H[0-9]{1,2}", edition)
            ):
                raise wits.UpstreamError("税率、年份或 HS 版本不符")
            rows[hs] = (
                edition,
                wits._value(a.get("OBS_VALUE")),
                wits._value(a.get("TOTALNOOFLINES"), True),
                wits._value(a.get("NBR_NA_LINES"), True),
            )
    if not rows:
        raise wits.UpstreamError("未收到有效年度税表")
    return rows


def compare(code, year, raw1, raw2):
    a, b = parse(raw1, code, year - 1), parse(raw2, code, year)
    stats = Counter(previous=len(a), current=len(b), unmatched=len(a.keys() ^ b.keys()))
    changes = []
    for hs in sorted(a.keys() & b.keys()):
        ver, x, n, na = a[hs]
        ver2, y, m, nb = b[hs]
        if ver != ver2:
            stats["different_edition"] += 1
            continue
        if x is None or y is None:
            stats["missing"] += 1
            continue
        stats["comparable"] += 1
        d = round(y - x, 8)
        if abs(d) < 0.00001:
            if d:
                stats["rounding"] += 1
            continue
        changes.append(
            {
                "hs": hs,
                "edition": ver,
                "before": x,
                "after": y,
                "delta": d,
                "partner": "000",
                "reporter": code,
                "day": str(year),
                "lines": [n, m],
                "non_ad": [na, nb],
            }
        )
    meta = dict(
        stats,
        changes=len(changes),
        year=year,
        urls=[url(code, year - 1), url(code, year)],
        sha=[digest(raw1), digest(raw2)],
    )
    return changes, meta
