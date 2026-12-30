"""Bounded, read-only previews for original input-output files."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook


MAX_LIMIT = 100


def _safe_int(value, default=0):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _clean(value):
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _rows_from_csv(payload: bytes, offset: int, limit: int):
    text = payload.decode("utf-8-sig", errors="replace")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample)
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = []
    width = 0
    for index, row in enumerate(reader):
        if index < offset:
            continue
        if len(rows) >= limit:
            break
        values = [_clean(value) for value in row]
        width = max(width, len(values))
        rows.append(values)
    return {
        "columns": [str(i + 1) for i in range(width)],
        "rows": rows,
        "has_more": len(rows) == limit,
    }


def _rows_from_json(payload: bytes, offset: int, limit: int):
    value = json.loads(payload.decode("utf-8"))
    if isinstance(value, list):
        records = value[offset : offset + limit]
    else:
        records = [value]
    return {
        "columns": ["value"],
        "rows": [[_clean(item)] for item in records],
        "has_more": isinstance(value, list) and len(value) > offset + limit,
    }


def _rows_from_workbook(payload: bytes, sheet: str | None, offset: int, limit: int):
    book = load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
    try:
        sheets = list(book.sheetnames)
        selected = sheet if sheet in sheets else sheets[0]
        ws = book[selected]
        rows = []
        width = 0
        iterator = ws.iter_rows(values_only=True)
        for index, row in enumerate(iterator):
            if index < offset:
                continue
            if len(rows) >= limit:
                break
            values = [_clean(value) for value in row]
            width = max(width, len(values))
            rows.append(values)
        return {
            "sheet": selected,
            "sheets": sheets,
            "columns": [str(i + 1) for i in range(width)],
            "rows": rows,
            "has_more": len(rows) == limit,
        }
    finally:
        book.close()


def _read_member(payload: bytes, member: str | None):
    if not payload.startswith(b"PK"):
        return None, payload
    try:
        archive = ZipFile(io.BytesIO(payload))
    except BadZipFile as exc:
        raise ValueError("原件是损坏的 ZIP") from exc
    with archive:
        entries = [
            {
                "name": item.filename,
                "size": item.file_size,
                "compressed_size": item.compress_size,
            }
            for item in archive.infolist()
            if not item.is_dir()
        ]
        if not member:
            return entries, None
        if member not in {item["name"] for item in entries}:
            raise ValueError("ZIP 中不存在所选文件")
        return entries, archive.read(member)


def preview(
    filename: str,
    payload: bytes,
    *,
    member: str | None = None,
    sheet: str | None = None,
    offset: int = 0,
    limit: int = 50,
):
    offset = _safe_int(offset)
    limit = min(MAX_LIMIT, max(1, _safe_int(limit, 50)))
    entries, selected = _read_member(payload, member)
    if entries is not None and selected is None:
        return {
            "filename": Path(filename).name,
            "members": entries,
            "member": None,
            "rows": [],
            "columns": [],
            "has_more": False,
        }
    raw = selected if selected is not None else payload
    name = member or filename
    suffix = Path(name).suffix.lower()
    if suffix in {".csv", ".txt"}:
        data = _rows_from_csv(raw, offset, limit)
    elif suffix in {".json", ".jsonl"}:
        data = _rows_from_json(raw, offset, limit)
    elif suffix in {".xlsx", ".xlsm"}:
        data = _rows_from_workbook(raw, sheet, offset, limit)
    else:
        raise ValueError("原始表预览支持 CSV、JSON 和 XLSX 文件")
    return {
        "filename": Path(filename).name,
        "members": entries,
        "member": member,
        "offset": offset,
        "limit": limit,
        **data,
    }
