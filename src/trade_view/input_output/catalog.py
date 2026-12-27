"""Publisher-scoped adapters. National, regional and harmonised releases stay distinct."""

import json
from dataclasses import dataclass
from importlib.resources import files

from . import nbs


@dataclass(frozen=True)
class Source:
    label: str
    region: str
    years: tuple[int, ...]
    homepage: str
    kind: str
    urls: tuple[str, ...] = ()
    wiod_code: str = ""
    wiod_country: str = ""


YEARBOOK = "https://www.stats.gov.cn/sj/ndsj/2025/html/"
BEIJING = "https://tjj.beijing.gov.cn/ztzl/trccdc/"
NATIONAL_YEARS = (2002, 2005, 2007, 2010, 2012, 2015, 2017, 2018, 2020, 2023)
SOURCES = {
    nbs.SOURCE: Source(
        "国家统计局 · 中国历史表",
        "中国全国",
        tuple(map(int, nbs.EDITIONS)),
        nbs.EDITIONS["2023"]["urls"][0],
        nbs.SOURCE,
        tuple(nbs.EDITIONS["2023"]["urls"]),
    ),
    "nbs-2023": Source(
        "国家统计局 · 中国统计年鉴 2025",
        "中国全国",
        (2023,),
        YEARBOOK + "C03-21.jpg",
        "yearbook",
        tuple(YEARBOOK + f"C03-{i}.jpg" for i in (21, 22)),
    ),
    "wiod-china": Source(
        "WIOD · 2016 NIOT",
        "中国全国（国际协调表）",
        tuple(range(2000, 2015)),
        "https://dataverse.nl/api/access/datafile/199099",
        "wiod",
        ("https://dataverse.nl/api/access/datafile/199099",),
        "CHN",
        "China",
    ),
    "beijing-2023": Source(
        "北京市统计局 · 北京地区投入产出表",
        "中国北京",
        (2023,),
        BEIJING,
        "beijing",
        (BEIJING + "dcsj/202606/P020260630604077928412.xlsx",),
    ),
}
for year in NATIONAL_YEARS:
    key = f"nbs-workbook-{year}"
    SOURCES[key] = Source(
        "国家统计局 · 全国投入产出工作簿",
        "中国全国",
        (year,),
        "https://data.stats.gov.cn/",
        "national",
    )


ONS = "https://www.ons.gov.uk"
ONS_PATH = "/economy/nationalaccounts/supplyandusetables/datasets/ukinputoutputanalyticaltablesdetailed"
ABS = "https://www.abs.gov.au/statistics/economy/national-accounts/australian-national-accounts-input-output-tables/2023-24"
SOURCES["ons-2022"] = Source(
    "英国 ONS · 2022 修订版",
    "英国",
    (2022,),
    ONS + ONS_PATH + "/2022revised",
    "ons",
    (ONS + "/file?uri=" + ONS_PATH + "/2022revised/iot2022revisedproduct.xlsx",),
)
SOURCES["abs-2023-24"] = Source(
    "澳大利亚 ABS · 2023–24 财年",
    "澳大利亚",
    (2024,),
    ABS,
    "abs",
    (ABS + "/520905500105.xlsx",),
)
EUROSTAT = (
    "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/naio_10_cp1700"
)
for country, name in (("DE", "德国"), ("FR", "法国"), ("ES", "西班牙")):
    year = 2020 if country == "DE" else 2022
    SOURCES[f"estat-{country.lower()}-{year}"] = Source(
        "Eurostat · " + name + "国家对称表",
        name,
        (year,),
        "https://ec.europa.eu/eurostat/databrowser/view/naio_10_cp1700/",
        "estat",
        (f"{EUROSTAT}?geo={country}&time={year}&unit=MIO_EUR",),
    )
for key, code, country, label in (
    ("wiod-usa", "USA", "United States", "美国"),
    ("wiod-indonesia", "IDN", "Indonesia", "印度尼西亚"),
):
    SOURCES[key] = Source(
        "WIOD · " + label + " 2016 NIOT",
        label + "（国际协调表）",
        tuple(range(2000, 2015)),
        SOURCES["wiod-china"].homepage,
        "wiod",
        SOURCES["wiod-china"].urls,
        code,
        country,
    )


def wiod_member(source):
    return f"{source.wiod_code}_NIOT_nov16.xlsx"


SOURCES["bea-import-use"] = Source(
    "美国 BEA · 进口使用矩阵",
    "美国",
    tuple(range(1997, 2024)),
    "https://www.bea.gov/industry/input-output-accounts-data",
    "bea_import",
    (
        "https://apps.bea.gov/industry/xls/io-annual/ImportMatrices_Before_Redefinitions_SUM_1997-2023.xlsx",
    ),
)

# Release manifests point at immutable annual files or the publisher's multi-year bundle.

WORLD_FILES = json.loads(
    files(__package__).joinpath("world_sources.json").read_text("utf-8")
)
EXTENDED = "icio-cn-2026"
WORLD_FILES[EXTENDED] = {}
for start in range(1995, 2025, 5):
    bundle = f"{start}-{start + 4}_EXT.zip"
    for year in range(start, start + 5):
        WORLD_FILES[EXTENDED][str(year)] = {
            "name": f"{year}_EXT.csv",
            "bundle": bundle,
            "url": "https://webfs-sti.oecd.org/files/STI-PIE/ICIO/2026/" + bundle,
        }

for key, label, homepage in (
    (
        "icio-cn-2021",
        "OECD ICIO · 中国出口加工分拆（2021 版）",
        "https://www.oecd.org/en/data/datasets/inter-country-input-output-tables.html",
    ),
    (
        EXTENDED,
        "OECD ICIO · 中国出口加工分拆（2026 版，试用）",
        "https://www.oecd.org/en/data/datasets/inter-country-input-output-tables.html",
    ),
    (
        "icio",
        "OECD ICIO · 2023 普通版",
        "https://www.oecd.org/en/data/datasets/inter-country-input-output-tables.html",
    ),
    (
        "figaro",
        "Eurostat FIGARO · 2026 行业表",
        "https://ec.europa.eu/eurostat/web/esa-supply-use-input-tables/database",
    ),
    (
        "adb",
        "亚洲开发银行 · 62 个经济体现价表",
        "https://kidb.adb.org/globalization/current",
    ),
):
    entries = WORLD_FILES[key]
    SOURCES[key] = Source(
        label,
        "跨国产业联系",
        tuple(sorted(map(int, entries))),
        homepage,
        key,
        (entries.get("2020", entries[max(entries)])["url"],),
    )

SOURCES["nso-vietnam-2019"] = Source(
    "越南统计局 · 基本价格投入产出表",
    "越南",
    (2019,),
    "https://www.nso.gov.vn/bai-top/2025/05/bang-can-doi-lien-nganh-nam-2019/",
    "nso_vietnam",
    ("https://www.nso.gov.vn/wp-content/uploads/2025/05/IO-2019.xlsx",),
)
SOURCES["nesdc-2021"] = Source(
    "泰国 NESDC · 16 行业投入产出表",
    "泰国",
    (2021,),
    "https://www.nesdc.go.th/en/info/input-output-tables-i-o-tables-en/",
    "nesdc",
    ("https://www.nesdc.go.th/en/?p=43988&ddl=43989",),
)


# National releases with one complete workbook per reference year.
ANNUAL_WORKBOOKS = {
    nbs.SOURCE: nbs.entries(),
    "dosm-malaysia": {
        str(year): {
            "url": "https://www.dosm.gov.my/portal-main/release-document-log?release_document_id="
            + str(ident),
            "name": f"DOSM-Malaysia-{year}.xlsx",
            "homepage": "https://www.dosm.gov.my/portal-main/release-content/" + page,
        }
        for year, ident, page in (
            (2021, 7705, "malaysia-input-output-tables-2021"),
            (2022, 21662, "input-output-tables-malaysia-2022"),
        )
    },
}
ANNUAL_FILES = WORLD_FILES | ANNUAL_WORKBOOKS
_my = ANNUAL_WORKBOOKS["dosm-malaysia"]
SOURCES["dosm-malaysia"] = Source(
    "马来西亚统计局 DOSM · 产品表",
    "马来西亚",
    tuple(map(int, _my)),
    _my["2022"]["homepage"],
    "dosm-malaysia",
    tuple(v["url"] for v in _my.values()),
)


def default_year(key):
    source = SOURCES[key]
    return 2020 if key in {"figaro", "adb", "icio"} else source.years[-1]
