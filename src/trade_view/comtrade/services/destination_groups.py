"""Geographic buckets for already reconciled UN Comtrade destination rows."""

from collections import defaultdict
from math import fsum
from typing import Literal

DestinationGrouping = Literal["country", "bloc", "eu", "asean", "continent"]


# UNSD M49 Regions joined to UN Comtrade Partner Areas by ISO alpha-3.
# Historical Comtrade areas with unambiguous geography are assigned explicitly.
# Source: https://unstats.un.org/unsd/methodology/m49/overview/
# https://comtradeapi.un.org/files/v1/app/reference/partnerAreas.json
_CONTINENTS = {
    "africa": (
        12, 24, 72, 86, 108, 120, 132, 140, 148, 174, 175, 178, 180, 204, 226, 230, 231, 232, 260,
        262, 266, 270, 288, 324, 384, 404, 426, 430, 434, 450, 454, 466, 478, 480, 504, 508, 516,
        562, 566, 624, 638, 646, 654, 678, 686, 690, 694, 706, 710, 716, 728, 729, 732, 736, 748,
        768, 788, 800, 818, 834, 854, 894,
    ),
    "americas": (
        28, 32, 44, 52, 60, 68, 74, 76, 84, 92, 124, 136, 152, 170, 188, 192, 212, 214, 218, 222,
        238, 239, 254, 304, 308, 312, 320, 328, 332, 340, 388, 474, 484, 500, 530, 531, 532, 533,
        534, 535, 558, 590, 591, 592, 600, 604, 630, 652, 658, 659, 660, 662, 663, 666, 670, 740,
        780, 796, 840, 841, 842, 850, 858, 862,
    ),
    "asia": (
        4, 31, 48, 50, 51, 64, 96, 104, 116, 144, 156, 158, 196, 268, 275, 344, 356, 360, 364, 368,
        376, 392, 398, 400, 408, 410, 414, 417, 418, 422, 446, 458, 462, 496, 512, 524, 586, 588,
        608, 626, 634, 682, 699, 702, 704, 720, 760, 762, 764, 784, 792, 795, 860, 866, 868, 886,
        887,
    ),
    "europe": (
        8, 20, 40, 56, 58, 70, 100, 112, 191, 200, 203, 208, 233, 234, 246, 248, 250, 251, 276, 278,
        280, 292, 300, 336, 348, 352, 372, 380, 412, 428, 438, 440, 442, 470, 498, 499, 528, 578,
        579, 616, 620, 642, 643, 674, 688, 703, 705, 724, 744, 752, 756, 757, 804, 807, 826, 831,
        832, 833, 890, 891,
    ),
    "oceania": (
        16, 36, 90, 162, 166, 184, 242, 258, 296, 316, 334, 488, 520, 540, 548, 554, 570, 574, 580,
        581, 582, 583, 584, 585, 598, 612, 772, 776, 798, 849, 872, 876, 882,
    ),
}


_REGION = {code: name for name, codes in _CONTINENTS.items() for code in codes}
_NAMES = {"africa": "非洲", "americas": "美洲", "asia": "亚洲", "europe": "欧洲",
          "oceania": "大洋洲", "unclassified": "未归类地区", "eu": "欧盟", "asean": "东盟"}

# Use the accession month. A monthly release has no daily trade breakdown.
# https://european-union.europa.eu/principles-countries-history/eu-countries_en
# https://www.consilium.europa.eu/en/documents/treaties-agreements/agreement/?id=2019047
_EU_ENTRY = {
    "195801": (56, 250, 251, 276, 280, 380, 442, 528),
    "197301": (208, 372, 826),
    "198101": (300,), "198601": (620, 724),
    "199501": (40, 246, 752),
    "200405": (196, 203, 233, 348, 428, 440, 470, 616, 703, 705),
    "200701": (100, 642),
    "201307": (191,),
}
# https://asean.org/about-us/
_ASEAN_ENTRY = {
    "196708": (360, 458, 608, 702, 764),
    "198401": (96,),
    "199507": (704,),
    "199707": (418, 104),
    "199904": (116,),
    "202510": (626,),
}
_EU = {code: month for month, codes in _EU_ENTRY.items() for code in codes}
_ASEAN = {code: month for month, codes in _ASEAN_ENTRY.items() for code in codes}

# Verified coverage in the Comtrade partner notes. Apply the smaller USA
# grouping first so a component is never compared to a subtotal containing it.
_COMTRADE_OVERLAPS = (
    (251, (250,)),
    (579, (578, 744)),
    (757, (756, 438)),
    (699, (356,)),
    (532, (530, 533)),
    (841, (840, 630)),
    (842, (840, 841, 630, 850)),
)


def disjoint_destinations(rows):
    remaining = {row["key"]: row for row in rows}
    exclusions = []
    conflict = False
    for broader, components in _COMTRADE_OVERLAPS:
        broader_row = remaining.get(broader)
        narrow_rows = [remaining[code] for code in components if code in remaining]
        if broader_row is None or not narrow_rows:
            continue
        broader_amount = broader_row["observed_value_usd"]
        narrow_total = fsum(row["observed_value_usd"] or 0 for row in narrow_rows)
        if broader_amount is not None and broader_amount >= narrow_total:
            for row in narrow_rows:
                exclusions.append({"item": remaining.pop(row["key"]), "reason": "included_in_broader",
                                   "related_partner_code": broader})
        else:
            conflict = conflict or broader_amount is not None
            exclusions.append({"item": remaining.pop(broader),
                               "reason": "contradictory_scope" if broader_amount is not None else "broader_amount_missing",
                               "related_partner_code": narrow_rows[0]["key"]})
    return list(remaining.values()), exclusions, conflict


def _bucket(code, grouping, month):
    if grouping == "continent":
        return _REGION.get(code, "unclassified")
    if grouping in ("bloc", "eu") and code in _EU and _EU[code] <= month and (code != 826 or month < "202002"):
        return "eu"
    if grouping in ("bloc", "asean") and code in _ASEAN and _ASEAN[code] <= month:
        return "asean"
    return code


def partner_candidates(key, grouping, months, codes):
    """Apply reporting-month membership, retaining related customs areas for reconciliation."""
    selected = {key} if isinstance(key, int) else {
        code for code in codes if any(_bucket(code, grouping, month) == key for month in months)
    }
    # Process from broader group to narrower ones, so nested overlaps are retained.
    for broader, components in reversed(_COMTRADE_OVERLAPS):
        related = {broader, *components}
        if selected & related:
            selected.update(related)
    return tuple(sorted(selected | {0}))


def accepts_partner_group(grouping, key):
    groups = {"continent": {*_CONTINENTS, "unclassified"}, "bloc": {"eu", "asean"},
              "eu": {"eu"}, "asean": {"asean"}}
    return key in groups.get(grouping, ())


def group_destinations(rows, grouping, month):
    if grouping == "country":
        return rows, {}
    buckets = defaultdict(list)
    for row in rows:
        buckets[_bucket(row["key"], grouping, month)].append(row)
    result, member_items = [], {}
    for key, members in buckets.items():
        if isinstance(key, int):
            result.append(members[0])
            continue
        members.sort(key=lambda member: (member["observed_value_usd"] is None,
                                         -(member["observed_value_usd"] or 0), member["key"]))
        member_items[key] = members
        amounts = [m["observed_value_usd"] for m in members if m["observed_value_usd"] is not None]
        subtotal = fsum(amounts) if amounts else None
        verified = all(m["value_usd"] is not None for m in members)
        result.append({"key": key, "name": _NAMES[key], "value_usd": subtotal if verified else None,
                       "observed_value_usd": subtotal, "member_count": len(members),
                       "unknown_amounts": len(members) - len(amounts), "file_id": None, "task_id": None})
    return result, member_items
