# -*- coding: utf-8 -*-
"""统一价格库：路径 / 品类 / 频率 / 系列命名规则"""
from __future__ import annotations

import re
from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"
DATA_DIR = Path("stock_data/pricedb")
# 频率：日 / 月 / 年（统一入库存"期间起始日"，月频 1960M01 → 1960-01-01）
FREQ_LABEL = {"D": "日频", "M": "月频", "A": "年频", "Q": "季频"}

CATEGORY_LABEL = ["能源", "化工", "塑料", "纺织", "有色", "黑色", "贵金属", "建材", "农产品", "其他"]

# 历史遗留 / 外部源的英文品类 → 本库统一中文品类
CATEGORY_ALIAS = {
    "energy": "能源",
    "agriculture": "农产品",
    "agricultural": "农产品",
    "food": "农产品",
    "beverages": "农产品",
    "timber": "农产品",
    "textiles": "纺织",
    "textile": "纺织",
    "metals": "有色",
    "metal": "有色",
    "base metals": "有色",
    "precious": "贵金属",
    "precious metals": "贵金属",
    "fertilizers": "化工",
    "fertilizer": "化工",
    "chemicals": "化工",
    "plastics": "塑料",
    "other": "其他",
}


def normalize_category(cat: str | None, fallback_text: str = "") -> str:
    """把任意来源的品类标签收敛到统一中文品类"""
    raw = (cat or "").strip()
    if not raw:
        return guess_category(fallback_text)
    if raw in CATEGORY_LABEL:
        return raw
    low = raw.lower()
    if low in CATEGORY_ALIAS:
        return CATEGORY_ALIAS[low]
    return raw if raw in CATEGORY_LABEL else CATEGORY_ALIAS.get(low, raw)

# 关键词 → 品类（供各适配器复用；命中不到就是"其他"）
_CATEGORY_KEYWORDS = {
    "能源": ["crude", "oil", "coal", "gas", "lng", "petroleum", "原油", "煤", "燃气", "焦", "燃料"],
    "贵金属": ["gold", "silver", "platinum", "palladium", "黄金", "白银", "铂", "钯"],
    "有色": ["copper", "aluminum", "aluminium", "zinc", "lead", "nickel", "tin", "铜", "铝", "锌", "铅", "镍", "锡", "氧化铝", "碳酸锂", "工业硅", "多晶硅"],
    "黑色": ["iron ore", "steel", "rebar", "hrc", "铁矿石", "螺纹", "热轧", "线材", "不锈钢", "锰", "硅铁"],
    "化工": ["urea", "phosphate", "potassium", "dap", "chemical", "pta", "methanol", "pvc", "polypropylene", "polyethylene", "尿素", "磷", "钾", "甲醇", "纯碱", "玻璃", "橡胶", "塑料", "苯", "丙烯", "乙二醇", "短纤", "瓶片", "纸浆", "烧碱"],
    "农产品": ["cocoa", "coffee", "tea", "coconut", "groundnut", "maize", "wheat", "rice", "soybean", "soy", "palm", "sugar", "banana", "orange", "beef", "fish", "shrimp", "timber", "log", "cotton", "rubber", "tobacco", "grain", "corn",
              "可可", "咖啡", "茶", "椰", "花生", "玉米", "小麦", "稻", "大豆", "豆", "棕榈", "糖", "香蕉", "橙", "牛肉", "鱼", "虾", "木材", "原木", "棉花", "烟", "菜籽", "菜粕", "苹", "红枣", "生", "淀粉", "粳", "麦", "鸡蛋"],
}


def guess_category(text: str) -> str:
    t = (text or "").lower()
    for cat, kws in _CATEGORY_KEYWORDS.items():
        if any(k.lower() in t for k in kws):
            return cat
    return "其他"


def slug(s: str) -> str:
    """世行商品名 → 稳定代码：Copper, inv. LME → copper；Palm oil → palm_oil"""
    s = str(s).strip().lower()
    s = s.replace("&", "and")
    s = re.sub(r"[^a-z0-9\u4e00-\u9fa5]+", "_", s)
    return re.sub(r"_+", "_", s).strip("_") or "unnamed"


def series_id(source: str, code: str, field: str) -> str:
    """统一主键：source:code.field —— 例如 wb:copper.monthly / ak.fut:CU.close"""
    return f"{source}:{code}.{field}"


def split_id(sid: str) -> tuple[str, str]:
    """'ak.fut:CU.close' → ('ak.fut', 'CU.close')"""
    if ":" not in sid:
        return "", sid
    return tuple(sid.split(":", 1))
