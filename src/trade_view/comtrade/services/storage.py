"""Write matched Comtrade JSON and Parquet artifacts before registering their paths."""

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.services.activity import report


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def discard_result(result: dict) -> None:
    """Undo a completed filesystem write when its database transaction rolls back."""
    for key in ("json_path", "parquet_path"):
        if result.get(key):
            Path(result[key]).unlink(missing_ok=True)


def save_result(task, payload: dict) -> dict:
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) or not row for row in rows):
        raise ValueError("贸易响应没有可落盘的有效记录。")
    declared = payload.get("count", len(rows))
    if isinstance(declared, bool) or str(declared) != str(len(rows)):
        raise ValueError(f"响应 count={declared} 与实际 {len(rows)} 行不符。")

    period = str(task.period)
    json_dir = settings.data_dir / "raw" / "un_comtrade" / period[:4] / period / f"reporter_{task.reporter_code}"
    parquet_dir = settings.data_dir / "parquet" / "un_comtrade" / f"year={period[:4]}" / f"month={period[4:6]}"
    json_dir.mkdir(parents=True, exist_ok=True)
    parquet_dir.mkdir(parents=True, exist_ok=True)
    stem = f"task_{task.id}_{uuid4().hex}"
    json_path = json_dir / f"{stem}.json"
    parquet_path = parquet_dir / f"{stem}.parquet"
    staged_json = json_path.with_suffix(".json.part")
    staged_parquet = parquet_path.with_suffix(".parquet.part")
    result = {
        "json_path": str(json_path.resolve()),
        "parquet_path": str(parquet_path.resolve()),
        "records": len(rows),
    }
    try:
        report("writing_json", rows=len(rows))
        with staged_json.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
        # A field may first appear on a later record. Building each column
        # directly also keeps nullable integer values out of a float conversion.
        report("writing_parquet", rows=len(rows))
        columns = dict.fromkeys(key for row in rows for key in row)
        frame = pa.table({key: [row.get(key) for row in rows] for key in columns})
        pq.write_table(frame, staged_parquet)
        report("checking_files")
        with pq.ParquetFile(staged_parquet) as stored:
            if stored.metadata.num_rows != len(rows):
                raise ValueError("Parquet 文件行数与原始贸易响应不符。")
        result["sha256"] = _sha256(staged_json)
        result["parquet_sha256"] = _sha256(staged_parquet)
        os.replace(staged_json, json_path)
        os.replace(staged_parquet, parquet_path)
        return result
    except BaseException:
        discard_result(result)
        raise
    finally:
        staged_json.unlink(missing_ok=True)
        staged_parquet.unlink(missing_ok=True)
