"""Verified HS 2022 rules for standalone complete multi-phase AC motors."""

import re
import unicodedata
from decimal import Decimal

WCO_CHAPTER_85 = (
    "https://www.wcoomd.org/-/media/wco/public/global/pdf/topics/nomenclature/"
    "instruments-and-tools/hs-nomenclature-2022/2022/1685_2022e.pdf?la=en"
)
WCO_SOURCE = "WCO《协调制度》2022 年版，第 85 章"

SHIPMENT_OPTIONS = ["独立完整电机", "随设备或配套出货", "电机零部件", "不确定"]
TYPE_OPTIONS = ["三相或多相交流", "单相交流", "直流", "不确定"]
NONSTANDALONE = {SHIPMENT_OPTIONS[1], SHIPMENT_OPTIONS[2], "非独立完整电机"}
QUESTIONS = {
    "shipment": {
        "field": "shipment",
        "label": "本次申报的货物是独立完整电机、电机零部件，还是随设备或配套出货？",
        "options": SHIPMENT_OPTIONS,
    },
    "motor_type": {
        "field": "motor_type",
        "label": "电机使用单相交流、多相交流，还是直流？",
        "options": TYPE_OPTIONS,
    },
    "rated_output": {
        "field": "rated_output",
        "label": "铭牌上的额定机械输出功率是多少？请带单位填写，例如 7.5 kW 或 750 W。",
    },
}

MOTOR = r"(?:电动机|电机|马达|\bmotors?\b)"
HOST = r"(?:泵|风机|压缩机|设备|机械|主机|整机|机组|装置|总成|减速[箱机]|变频器|控制器)"
_MOTOR = re.compile(MOTOR, re.I)
_ATTRIBUTE_MOTOR = re.compile(
    rf"(?:内置|含有|包含|带有|装有|配有|集成|内部有|里面有|搭载)"
    rf"[^。；;，,\n]{{0,24}}{MOTOR}|"
    r"\b(?:with|contains|includes|fitted with|equipped with|powered by)\b"
    r"[^.;,\n]{0,45}\bmotor\b",
    re.I,
)
_STANDALONE = re.compile(
    rf"(?:单独|独立)(?:出货|发货|出口|进口|申报|运输|交付)|"
    rf"(?:单独|独立)(?:的)?[^。；;，,\n]{{0,10}}(?:完整|整台|成品)[^。；;，,\n]{{0,10}}{MOTOR}|"
    r"\b(?:stand[ -]?alone|shipped separately|sold separately)\b",
    re.I,
)
_COMPLETE = re.compile(
    rf"(?:完整|整台|成品)[^。；;，,\n]{{0,14}}{MOTOR}|"
    rf"{MOTOR}(?:本体)?[\s，,]*(?:为|是)?[\s]*(?:完整|整台|成品)|"
    r"\bcomplete\b(?:(?![.;,\n]).){0,48}\bmotors?\b",
    re.I,
)
_PART = re.compile(
    rf"{MOTOR}(?:的)?(?:专用)?(?:零部件|零件|配件|转子|定子|外壳|支架)|"
    rf"(?:仅|只)(?:出口|出货|发货|销售)?(?:电机)?(?:零部件|零件|配件|转子|定子|外壳)|"
    r"\bmotor\s+(?:parts?|rotors?|stators?|housings?)\b|"
    r"\b(?:rotor|stator|housing)\s+for\s+(?:an?\s+)?(?:electric\s+)?motor\b",
    re.I,
)
_ASSEMBLED = re.compile(
    rf"整机(?:出货|发货|出口|进口|申报)|成套(?:出货|发货|出口|进口|申报)|"
    rf"(?:随|和|与)[^。；;，,\n]{{0,16}}{HOST}(?:一同|一起|成套|配套)?(?:出货|发货|出口|进口|申报)|"
    rf"{MOTOR}(?:已|被)?(?:装在|装入|集成于|集成在|安装在|内置于)[^。；;，,\n]{{0,18}}{HOST}|"
    rf"(?:(?:已)?(?:装在|装入|集成于|集成在|安装在|内置于))[^。；;，,\n]{{0,18}}{HOST}|"
    rf"{HOST}[^。；;，,\n]{{0,12}}(?:内置|含有|带有|装有|配有|集成)[^。；;，,\n]{{0,24}}{MOTOR}|"
    rf"(?:带有|带|自带|配有|装有)\s*(?:减速[箱机]|变频器|控制器)的[^。；;，,\n]{{0,16}}{MOTOR}|"
    rf"{MOTOR}[\s，,]*(?:带有|带|自带|配有|装有)\s*(?:减速[箱机]|变频器|控制器)|"
    rf"{MOTOR}(?:驱动|带动)的[^。；;，,\n]{{0,12}}{HOST}|"
    rf"(?:内置|装有|配有|含有|带有|带)[^。；;，,\n]{{0,28}}{MOTOR}的[^。；;，,\n]{{0,12}}{HOST}|"
    r"\b(?:pump|fan|compressor|machine|assembly)\b[^.;,\n]{0,25}\b(?:with|includes|containing)\b"
    r"[^.;,\n]{0,45}\bmotor\b|\bmotor\b[^.;,\n]{0,14}\b(?:installed in|integrated into|built into)\b",
    re.I,
)
_OTHER_SHIPMENT = re.compile(
    rf"(?:并非|不是|不(?:会|能)?)(?:以)?(?:独立|单独)(?:出货|发货|出口|进口|申报)|"
    rf"(?:不完整|非完整|(?:并非|不是)(?:一[台个])?完整)"
    rf"[^。；;，,\n]{{0,14}}{MOTOR}|"
    rf"(?:出货|发货|出口|申报)(?:的(?:商品)?是|为)[^。；;，,\n]{{0,12}}{HOST}",
    re.I,
)
_NEGATIVE_PREFIX = re.compile(
    r"(?:不是|并非|不属(?:于)?|不带|不随|不会|不|没有|未|非|无|排除|"
    r"\bno|\bnot(?:\s+(?:an?|the))?|\bwithout)\s*(?:(?:任何|一[台个件套])\s*)?$",
    re.I,
)
_MULTI = re.compile(
    r"(?:两相|二相|三相|3\s*相|多相|\b(?:three|two|3|2)[ -]?phase\b|"
    r"\b(?:poly|multi)[ -]?phase\b)", re.I,
)
_SINGLE = re.compile(r"单相|一相|\b(?:single|one|1)[ -]?phase\b", re.I)
_AC = re.compile(r"交流|异步|\bAC\b|\binduction\s+motors?\b", re.I)
_DC = re.compile(r"直流|\bDC\b", re.I)
_POWER = re.compile(
    r"(?<![0-9A-Za-z_.,+\-])"
    r"(?P<number>(?:[0-9]{1,8}(?:\.[0-9]{1,6})?|\.[0-9]{1,6}))\s*"
    r"(?P<unit>千瓦|kw|瓦|w)(?![A-Za-z])",
    re.I,
)
_OUTPUT_LABEL = (
    r"(?:额定(?:(?:机械|电机本体|轴端?|电机轴))?输出(?:功率)?|"
    r"额定(?:轴端?|机械)功率|铭牌(?:上(?:所)?标(?:示|注)的?)?(?:额定)?输出(?:功率)?|"
    r"rated\s+(?:(?:shaft|mechanical|motor)\s+)?(?:output(?:\s+power)?|shaft\s+power))"
)
_OUTPUT_PREFIX = re.compile(rf"{_OUTPUT_LABEL}(?:\s*(?:为|是|为:|是:|=|:)\s*)?\s*$", re.I)
_OUTPUT_SUFFIX = re.compile(rf"^\s*(?:为|是|指|的|is(?:\s+the)?)?\s*{_OUTPUT_LABEL}", re.I)
_RANGE_AFTER = re.compile(r"^\s*(?:[/~～—–-]|或|至|到)\s*[0-9.]")
_SUSPECT_CONTEXT = re.compile(r"(?:用(?:于|来)|将来|将|计划|打算)\s*$")


def _text(value):
    return unicodedata.normalize("NFKC", value).strip() if isinstance(value, str) else ""


def _has(pattern, text, *, prospective=False):
    for item in pattern.finditer(text):
        before = text[max(0, item.start() - 20):item.start()]
        if _NEGATIVE_PREFIX.search(before):
            continue
        if prospective and _SUSPECT_CONTEXT.search(before):
            continue
        return True
    return False


def _answer(answers, key, options, aliases):
    value = _text(answers.get(key)).casefold()
    if value in options:
        return value
    return aliases.get(value)


def _shipment_facts(text):
    result = set()
    if _has(_COMPLETE, text) and _has(_STANDALONE, text):
        result.add(SHIPMENT_OPTIONS[0])
    if _has(_ASSEMBLED, text, prospective=True):
        result.add(SHIPMENT_OPTIONS[1])
    if _has(_PART, text):
        result.add(SHIPMENT_OPTIONS[2])
    if _has(_OTHER_SHIPMENT, text):
        result.add("非独立完整电机")
    return result


def _type_facts(text):
    result = set()
    ac = _has(_AC, text)
    if ac and _has(_MULTI, text):
        result.add(TYPE_OPTIONS[0])
    if ac and _has(_SINGLE, text):
        result.add(TYPE_OPTIONS[1])
    if _has(_DC, text):
        result.add(TYPE_OPTIONS[2])
    return result


def _watts(match):
    number = Decimal(match["number"])
    return number * 1000 if match["unit"].casefold() in {"kw", "千瓦"} else number


def _output_facts(text):
    result = set()
    for item in _POWER.finditer(text):
        suffix = text[item.end():]
        before = text[max(0, item.start() - 100):item.start()]
        if _has(_OUTPUT_PREFIX, before) or _OUTPUT_SUFFIX.search(suffix):
            if _RANGE_AFTER.search(suffix) or _watts(item) <= 0:
                return set(), True
            result.add(_watts(item))
    return result, len(result) > 1


def _resolve(values, answer, *, ambiguous=False):
    """Treat a contradiction as missing until the description is corrected."""
    if ambiguous or len(values) > 1 or (answer is not None and values and answer not in values):
        return None, None, True
    if answer is not None:
        return answer, "answer", False
    if values:
        return next(iter(values)), "description", False
    return None, None, False


def _watt_label(value):
    return f"{value:f}".partition(".")[0] + " W" if value == value.to_integral() else (
        f"{value:f}".rstrip("0").rstrip(".") + " W"
    )


def _candidate(code, reason, status):
    return {
        "code": code, "reason": reason, "status": status,
        "source": WCO_SOURCE, "source_url": WCO_CHAPTER_85,
    }


def evaluate_motor(description: str, answers: dict) -> dict | None:
    """Use observed descriptions or confirmed answers, never a model's extracted facts."""
    text = _text(description)
    first_motor = _MOTOR.search(text)
    if not first_motor or not _has(_MOTOR, text):
        return None

    shipment_text = _shipment_facts(text)
    if not shipment_text and _has(_ATTRIBUTE_MOTOR, text[:first_motor.end()]):
        return None
    shipment_answer = _answer(answers, "shipment", SHIPMENT_OPTIONS[:3], {
        "standalone": SHIPMENT_OPTIONS[0], "complete standalone motor": SHIPMENT_OPTIONS[0],
        "assembled": SHIPMENT_OPTIONS[1], "part": SHIPMENT_OPTIONS[2],
        "单独出货的完整电机": SHIPMENT_OPTIONS[0],
    })
    shipment, shipment_source, shipment_conflict = _resolve(shipment_text, shipment_answer)
    motor_text = _type_facts(text)
    motor_answer = _answer(answers, "motor_type", TYPE_OPTIONS[:3], {
        "三相交流": TYPE_OPTIONS[0], "多相交流": TYPE_OPTIONS[0],
        "multi-phase ac": TYPE_OPTIONS[0], "three-phase ac": TYPE_OPTIONS[0],
        "single-phase ac": TYPE_OPTIONS[1], "dc": TYPE_OPTIONS[2],
    })
    motor_type, type_source, type_conflict = _resolve(motor_text, motor_answer)

    powers, power_ambiguous = _output_facts(text)
    answer_text = _text(answers.get("rated_output"))
    answer_match = _POWER.fullmatch(answer_text)
    answer_power = _watts(answer_match) if answer_match else None
    if answer_power is not None and answer_power <= 0:
        answer_power = None
    output, output_source, output_conflict = _resolve(powers, answer_power, ambiguous=power_ambiguous)

    outcome = {"facts": [], "questions": [], "candidates": [], "assessment": "needs_details", "notes": []}
    details = (
        ("shipment", "出货形态", shipment, shipment_source, shipment_conflict),
        ("motor_type", "电机类型", motor_type, type_source, type_conflict),
        ("rated_output", "额定输出功率", output, output_source, output_conflict),
    )
    for field, label, value, source, conflict in details:
        if value is not None:
            outcome["facts"].append({
                "field": field, "label": label,
                "value": _watt_label(value) if field == "rated_output" else value,
                "source": source,
            })
        if conflict:
            outcome["notes"].append(f"{label}存在矛盾或多个值，请核对原描述、铭牌或发货清单。")

    if shipment in NONSTANDALONE or (
        shipment_conflict and shipment_text.intersection(NONSTANDALONE)
    ):
        if shipment_conflict:
            outcome["questions"].append(QUESTIONS["shipment"])
        outcome["assessment"] = "insufficient" if not shipment_conflict else "needs_details"
        outcome["notes"].append("该货物需按零部件或整机的实际申报状态重新检索。")
        return outcome
    if motor_type in TYPE_OPTIONS[1:3]:
        return None

    outcome["questions"] = [QUESTIONS[field] for field, _, value, _, _ in details if value is None]
    if outcome["questions"]:
        outcome["candidates"] = [_candidate("8501", "描述提到电动机，具体子目取决于出货形态、电机类型和额定输出。", "candidate")]
        return outcome

    if output <= Decimal("37.5"):
        code, band = "850110", "不超过 37.5 W，适用该功率专列子目"
    elif output <= 750:
        code, band = "850151", "超过 37.5 W，且不超过 750 W"
    elif output <= 75000:
        code, band = "850152", "超过 750 W，且不超过 75 kW"
    else:
        code, band = "850153", "超过 75 kW"
    outcome["assessment"] = "candidates"
    outcome["candidates"] = [_candidate(
        code, f"独立完整的多相交流电机，额定机械输出 {_watt_label(output)}，{band}。", "supported"
    )]
    return outcome
