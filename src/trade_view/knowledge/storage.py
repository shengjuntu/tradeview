from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd


def _slug(s: str, max_len: int = 64) -> str:
    s = re.sub(r'[^0-9A-Za-z\u4e00-\u9fff._-]+', '_', str(s or '').strip())
    s = s.strip('_')
    return s[:max_len] or 'doc'


@dataclass
class KnowledgePaths:
    data_dir: Path

    @property
    def root_dir(self) -> Path:
        return self.data_dir / 'knowledge'

    @property
    def raw_dir(self) -> Path:
        return self.root_dir / 'raw'

    @property
    def normalized_dir(self) -> Path:
        return self.root_dir / 'normalized'

    @property
    def duckdb_path(self) -> Path:
        return self.root_dir / 'knowledge.duckdb'

    @property
    def schema_dir(self) -> Path:
        return self.root_dir / 'workspace' / 'schema'

    def ensure(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.normalized_dir.mkdir(parents=True, exist_ok=True)
        self.schema_dir.mkdir(parents=True, exist_ok=True)


def build_doc_id(source_type: str, symbol: str | None, pub_time: Any, title: str, content: str) -> str:
    base = f'{source_type}|{symbol or ""}|{pub_time}|{title}|{content[:256]}'
    return hashlib.sha1(base.encode('utf-8')).hexdigest()[:24]


def write_doc_files(paths: KnowledgePaths, source_type: str, pub_time: Any, doc_id: str, payload: dict[str, Any], title: str, body_text: str) -> tuple[str, str]:
    if pd.isna(pub_time) or pub_time is None:
        day = 'unknown_date'
    else:
        day = pd.to_datetime(pub_time).strftime('%Y%m%d')
    raw_dir = paths.raw_dir / source_type / day
    norm_dir = paths.normalized_dir / source_type / day
    raw_dir.mkdir(parents=True, exist_ok=True)
    norm_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f'{doc_id}_{_slug(title)}.json'
    md_path = norm_dir / f'{doc_id}_{_slug(title)}.md'
    raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    md_lines = [f'# {title or doc_id}', '']
    for key in ['source_type', 'symbol', 'pub_time', 'url']:
        val = payload.get(key)
        if val:
            md_lines.append(f'- **{key}**: {val}')
    md_lines += ['', '## Content', '', body_text or '(empty)', '']
    md_path.write_text('\n'.join(md_lines), encoding='utf-8')
    return str(raw_path), str(md_path)
