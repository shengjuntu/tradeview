from collections.abc import Mapping
import re


_CODE_PREFIX = re.compile(r"^(?P<code>[0-9]{2,8})\s*-\s*")
_HS_CODE = re.compile(r"(?:[0-9]{2}|[0-9]{4}|[0-9]{6})\Z")
_LEVEL_MARKERS = re.compile(r"^(?:-+(?:\s+|$))+")
_COMPACT_LEVEL_MARKERS = re.compile(r"^-+(?=[^\W\d_])")
# Combined HS uses strings like "Horses :-- Pure-bred" for historical codes.
_INLINE_LEVEL = re.compile(r"\s*:\s*-{2,}\s*|(?<=\s)-{3,}(?=\s)")
CODE_KEYS = ("id", "code", "cmdCode", "commodityCode")
LEVEL_KEYS = ("aggrlevel", "aggrLevel", "level")
DESCRIPTION_KEYS = ("text", "description", "cmdDesc", "commodityDescription")
RECORD_KEYS = ("data", "results", "items", "dataset")


def clean_description(value, code=None):
    """Remove the reference's matching code and hierarchy markers from text."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    prefix = _CODE_PREFIX.match(text)
    matching_prefix = prefix and (code is None or str(code) == prefix["code"])
    if matching_prefix:
        text = text[prefix.end():]
    text = _LEVEL_MARKERS.sub("", text)
    if matching_prefix:
        # Some historical rows omit the space after the last hierarchy dash.
        text = _COMPACT_LEVEL_MARKERS.sub("", text)
    return " ".join(_INLINE_LEVEL.sub(" — ", text).split())


def _record_candidate(value):
    return isinstance(value, Mapping) and any(key in value for key in CODE_KEYS)


def _records(obj):
    if isinstance(obj, list):
        return obj
    if not isinstance(obj, Mapping):
        return []
    for key in RECORD_KEYS:
        wrapped = obj.get(key)
        if isinstance(wrapped, (list, Mapping)):
            records = _records(wrapped)
            if any(_record_candidate(row) for row in records):
                return records
    if _record_candidate(obj):
        return [obj]
    # Older exports use a custom collection key. Skip unrelated metadata lists.
    for value in obj.values():
        if isinstance(value, list) and any(_record_candidate(row) for row in value):
            return value
    return []


def _code(item):
    for key in CODE_KEYS:
        raw = item.get(key)
        if isinstance(raw, str):
            candidate = raw.strip()
        elif isinstance(raw, int) and not isinstance(raw, bool):
            candidate = str(raw)
            # Restore leading zeroes only when the input declares a valid width.
            width = next(
                (int(str(item[name]).strip()) for name in LEVEL_KEYS
                 if name in item and str(item[name]).strip() in {"2", "4", "6"}),
                None,
            )
            if width:
                if len(candidate) > width:
                    continue
                candidate = candidate.zfill(width)
        else:
            continue
        if _HS_CODE.fullmatch(candidate):
            return candidate
    return None


def parse(payload, version="H6"):
    """Return deduplicated rows with parents and leaves resolved in the catalog.

    Complete reference files use the direct HS prefix as parent. Partial local
    files link to the closest available ancestor so every item remains browsable.
    """
    descriptions = {}
    for item in _records(payload):
        if not isinstance(item, Mapping):
            continue
        code = _code(item)
        if code is None:
            continue
        for key in DESCRIPTION_KEYS:
            description = clean_description(item.get(key), code)
            if description:
                descriptions[code] = description
                break

    parents = {
        code: next((code[:width] for width in range(len(code) - 2, 0, -2)
                    if code[:width] in descriptions), None)
        for code in descriptions
    }
    has_children = set(parents.values())
    return [
        (version, code, len(code), description, parents[code], int(code not in has_children))
        for code, description in descriptions.items()
    ]
