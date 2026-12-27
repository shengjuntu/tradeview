"""Bounded lexical candidate retrieval against the local HS 2022 catalog."""

import re
from collections import defaultdict

from .database import connection

VERSION = "H6"
MAX_TERMS = 16
MAX_HINTS = 12
MAX_RESULTS = 60
MAX_EXACT_CODES = 64
MAX_CHILDREN_PER_HEADING = 18
_CODE = re.compile(r"(?:[0-9]{2}|[0-9]{4}(?:\.[0-9]{2}|[0-9]{2})?|[0-9]{2}\.[0-9]{2}(?:\.[0-9]{2})?)")
_WORDS = re.compile(r"[a-z]+")
_STOP = {
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "in", "is", "it",
    "of", "on", "or", "the", "to", "with", "without", "not", "than", "thereof",
    "any", "whether", "those", "including", "excluding", "other", "no",
}
_WEAK = {
    "accessory", "apparatus", "article", "device", "equipment", "good", "industrial",
    "item", "machine", "material", "part", "piece", "product", "set", "type", "use",
    "used", "various", "kw", "kva", "volt", "rpm",
}
_COLUMNS = "code, level, description, parent_code"


def normalize_code(value: str) -> str | None:
    """Normalize an HS chapter, heading or subheading without inferring a suffix."""
    if not isinstance(value, str) or not _CODE.fullmatch(value.strip()):
        return None
    return value.strip().replace(".", "")


def _codes(values, max_count):
    return list(dict.fromkeys(code for value in values[:max_count]
                              if (code := normalize_code(value)) is not None))


def catalog_ready() -> bool:
    with connection() as db:
        return db.execute("SELECT 1 FROM hs_codes WHERE version=? LIMIT 1", (VERSION,)).fetchone() is not None


def _with_path(row, rows):
    path = []
    current = row
    while current is not None:
        path.append({key: current[key] for key in ("code", "level", "description")})
        parent = rows.get(current["parent_code"])
        current = parent if parent is not None and parent["level"] < current["level"] else None
    return {**row, "path": list(reversed(path))}


def catalog_rows(codes: list[str]) -> dict[str, dict]:
    """Fetch exact codes by canonical key, with their local hierarchy path."""
    targets = _codes(codes, MAX_EXACT_CODES)
    if not targets:
        return {}
    marks = ",".join("?" for _ in targets)
    with connection() as db:
        rows = db.execute(
            f"""
            WITH RECURSIVE ancestry({_COLUMNS}) AS (
                SELECT {_COLUMNS} FROM hs_codes
                WHERE version=? AND code IN ({marks})
                UNION
                SELECT p.code,p.level,p.description,p.parent_code
                FROM ancestry AS a CROSS JOIN hs_codes AS p
                WHERE p.version=? AND p.code=a.parent_code AND p.level<a.level
            )
            SELECT * FROM ancestry
            """, (VERSION, *targets, VERSION),
        ).fetchall()
    by_code = {row["code"]: dict(row) for row in rows}
    return {code: _with_path(by_code[code], by_code) for code in targets if code in by_code}


def _singular(word):
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _words(text):
    return tuple(_singular(word) for word in _WORDS.findall(text.lower()) if word not in _STOP)


def _terms(values):
    normalized = []
    for value in values[:MAX_TERMS]:
        if not isinstance(value, str):
            continue
        words = _words(value[:160])[:10]
        if any(len(word) > 1 and word not in _WEAK for word in words) and words not in normalized:
            normalized.append(words)
    return [(words, set(words)) for words in normalized]


def _lexical_score(words, queries):
    token_set = set(words)
    score = 0
    for query, target in queries:
        matched = target & token_set
        if not (matched - _WEAK):
            continue
        if matched == target:
            width = len(query)
            exact = any(words[i:i + width] == query for i in range(len(words) - width + 1))
            score += 8 + 5 * len(target) + 10 * exact + 5 * (words[:width] == query)
        elif len(target) >= 3 and 3 * len(matched) >= 2 * len(target):
            score += 3 * len(matched)
    if score:
        # Prefer a focused product title over a long catalog entry with the same terms.
        score += 8 / (len(words) + 1)
    return score


def shortlist(terms: list[str], code_hints: list[str], limit: int = 24) -> list[dict]:
    """Recall exact hints, lexical hits and nearby child codes from HS 2022."""
    limit = min(limit, MAX_RESULTS)
    queries = _terms(terms)
    hints = _codes(code_hints, MAX_HINTS)
    if limit < 1 or not (queries or hints):
        return []

    with connection() as db:
        rows = {row["code"]: dict(row) for row in db.execute(
            f"SELECT {_COLUMNS} FROM hs_codes WHERE version=? ORDER BY code", (VERSION,)
        )}

    scores = {}
    child_codes = defaultdict(list)
    for code, item in rows.items():
        if item["parent_code"] is not None:
            child_codes[item["parent_code"]].append(code)
        if queries and (score := _lexical_score(_words(item["description"]), queries)):
            scores[code] = score

    for code in hints:
        if code in rows:
            scores[code] = scores.get(code, 0) + 22

    # Expand strong four-digit matches just one level to expose subheading options
    # even when their titles consist only of power ranges or labels such as "Other".
    headings = [code for code in sorted(scores, key=lambda item: (-scores[item], item))
                if rows[code]["level"] == 4][:4]
    for code in headings:
        for child in child_codes[code][:MAX_CHILDREN_PER_HEADING]:
            scores.setdefault(child, scores[code] / 3)

    # Allow a classifier to stop at a heading when a leaf was recalled but its
    # additional qualifiers are not established.
    for code, score in list(scores.items()):
        parent = rows.get(rows[code]["parent_code"])
        if rows[code]["level"] == 6 and parent is not None and parent["level"] == 4:
            scores.setdefault(parent["code"], score / 2)

    order = sorted(scores, key=lambda code: (-scores[code], code))
    return [_with_path(rows[code], rows) for code in order[:limit]]
