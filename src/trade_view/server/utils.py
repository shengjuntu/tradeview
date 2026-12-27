from __future__ import annotations

import math
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

_SECRET_KEY = re.compile(r'(token|password|passwd|secret|api[_-]?key|authorization|credential)', re.I)
_SECRET_TEXT = re.compile(r'(?i)((?:token|password|secret|api[_-]?key|authorization)\s*[=:]\s*)[^\s,;\}\]\"\']+')


def to_jsonable(value: Any) -> Any:
    """Convert nested research values into strict JSON, including missing values."""
    if isinstance(value, pd.DataFrame):
        return [to_jsonable(r) for r in value.to_dict(orient='records')]
    if isinstance(value, pd.Series):
        return {str(k): to_jsonable(v) for k, v in value.to_dict().items()}
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, np.ndarray)):
        return [to_jsonable(v) for v in value]
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return None if pd.isna(value) else value.isoformat()
    if isinstance(value, pd.Timedelta):
        return None if pd.isna(value) else str(value)
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def secret_values(value: Any = None) -> set[str]:
    """Collect only explicitly sensitive values for scrubbing upstream messages."""
    values = {v for k, v in os.environ.items() if _SECRET_KEY.search(k) and len(v) >= 4}
    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, child in obj.items():
                if _SECRET_KEY.search(str(key)) and isinstance(child, (str, int)) and len(str(child)) >= 4:
                    values.add(str(child))
                else:
                    walk(child)
        elif isinstance(obj, (list, tuple)):
            for child in obj:
                walk(child)
    walk(value)
    return values


def redact_text(value: str, secrets: Iterable[str] = ()) -> str:
    text = str(value)
    for secret in sorted(set(secrets) | secret_values(), key=len, reverse=True):
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return _SECRET_TEXT.sub(r'\1[REDACTED]', text)


def redact_sensitive(value: Any, secrets: Iterable[str] = ()) -> Any:
    if isinstance(value, dict):
        return {str(k): '[REDACTED]' if _SECRET_KEY.search(str(k)) else redact_sensitive(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(v, secrets) for v in value]
    if isinstance(value, str):
        return redact_text(value, secrets)
    return to_jsonable(value)


def ok_response(data: Any | None = None) -> dict[str, Any]:
    return {'ok': True, 'data': to_jsonable({} if data is None else data)}


def job_response(job_id: str, job_type: str, status: str = 'queued') -> dict[str, Any]:
    return ok_response({'job': {'job_id': job_id, 'job_type': job_type, 'status': status}})
