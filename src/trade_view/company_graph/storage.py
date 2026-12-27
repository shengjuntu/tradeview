from __future__ import annotations

import hashlib
import json
import re
from tempfile import NamedTemporaryFile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd


@dataclass
class CompanyGraphPaths:
    data_dir: Path

    @property
    def root_dir(self) -> Path:
        return self.data_dir / 'company_graph'

    @property
    def raw_dir(self) -> Path:
        return self.root_dir / 'raw'

    @property
    def docs_dir(self) -> Path:
        return self.root_dir / 'docs'

    @property
    def duckdb_path(self) -> Path:
        return self.root_dir / 'company_graph.duckdb'

    @property
    def schema_dir(self) -> Path:
        return self.root_dir / 'workspace' / 'schema'

    def ensure(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.docs_dir.mkdir(parents=True, exist_ok=True)
        self.schema_dir.mkdir(parents=True, exist_ok=True)


def _slug(value: str | None) -> str:
    if not value:
        return 'unknown'
    out = ''.join(ch if ch.isalnum() else '_' for ch in str(value).strip())
    return out.strip('_') or 'unknown'


def save_raw_table(paths: CompanyGraphPaths, table_name: str, df: pd.DataFrame, key: str = 'all') -> str:
    out_dir = paths.raw_dir / table_name
    out_dir.mkdir(parents=True, exist_ok=True)
    fp = out_dir / f'{_slug(key)}.parquet'
    (df if df is not None else pd.DataFrame()).to_parquet(fp, index=False)
    return str(fp)


def write_announcement_doc(paths: CompanyGraphPaths, payload: dict[str, Any]) -> tuple[str, str]:
    symbol = str(payload.get('symbol') or payload.get('ts_code') or 'unknown').split('.')[0]
    ann_date = str(payload.get('ann_date') or 'unknown')
    title = str(payload.get('title') or '')
    url = str(payload.get('url') or '')
    source_type = _slug(str(payload.get('source_type') or payload.get('provider') or 'anns_d'))
    doc_id = hashlib.sha1(f'{source_type}|{symbol}|{ann_date}|{title}|{url}'.encode('utf-8')).hexdigest()[:24]
    raw_dir = paths.docs_dir / source_type / symbol
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_fp = raw_dir / f'{doc_id}.json'
    md_fp = raw_dir / f'{doc_id}.md'
    raw_fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    md_fp.write_text(
        f'# {title}\n\n- source: {source_type}\n- symbol: {symbol}\n- ann_date: {ann_date}\n- url: {url}\n',
        encoding='utf-8',
    )
    return str(raw_fp), str(md_fp)


def _pdf_size(path: Path) -> int:
    """Check PDF file boundaries and cross-reference location without reading a full report."""
    try:
        with path.open('rb') as handle:
            if not re.match(rb'%PDF-\d\.\d(?:\s|$)', handle.read(16)):
                return 0
            size = handle.seek(0, 2)
            handle.seek(max(0, size - 8192))
            trailer = re.search(rb'startxref\s+(\d{1,20})\s+%%EOF\s*$', handle.read())
            if trailer is None:
                return 0
            pointer = int(trailer.group(1))
            if not 0 < pointer < size:
                return 0
            handle.seek(pointer)
            # PDF 1.5+ permits a cross-reference stream in an indirect object.
            if re.match(rb'(?:xref\b|\d+\s+\d+\s+obj\b)', handle.read(64)):
                return size
    except FileNotFoundError:
        pass
    return 0


def download_announcement_pdf(paths: CompanyGraphPaths, payload: dict[str, Any], doc_id: str | None = None, overwrite: bool = False, timeout: float = 30.0) -> dict[str, Any]:
    """Stream a report into a private pending file and publish verified bytes atomically."""
    url = str(payload.get('url') or '').strip()
    if not url:
        return {'pdf_path': '', 'pdf_status': 'missing_url', 'pdf_size': 0, 'pdf_error': 'missing url'}

    symbol = str(payload.get('symbol') or payload.get('ts_code') or 'unknown').split('.')[0]
    ann_date = str(payload.get('ann_date') or 'unknown')
    title = str(payload.get('title') or '')
    source_type = _slug(str(payload.get('source_type') or payload.get('provider') or 'anns_d'))
    if not doc_id:
        doc_id = hashlib.sha1(f'{source_type}|{symbol}|{ann_date}|{title}|{url}'.encode('utf-8')).hexdigest()[:24]

    pdf_fp = paths.docs_dir / source_type / symbol / f'{doc_id}.pdf'
    pending: Path | None = None
    existing_size = 0
    try:
        import requests

        pdf_fp.parent.mkdir(parents=True, exist_ok=True)
        existing_size = _pdf_size(pdf_fp)
        if existing_size and not overwrite:
            return {'pdf_path': str(pdf_fp), 'pdf_status': 'exists', 'pdf_size': existing_size, 'pdf_error': ''}

        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36',
            'Referer': 'https://www.cninfo.com.cn/',
        }
        with requests.get(url, headers=headers, timeout=timeout, stream=True) as resp:
            resp.raise_for_status()
            with NamedTemporaryFile(dir=pdf_fp.parent, prefix=pdf_fp.stem + '-', suffix='.tmp', delete=False) as handle:
                pending = Path(handle.name)
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        handle.write(chunk)
        size = _pdf_size(pending)
        if not size:
            raise ValueError('下载内容不是完整的 PDF 文件')
        pending.replace(pdf_fp)
        return {'pdf_path': str(pdf_fp), 'pdf_status': 'downloaded', 'pdf_size': size, 'pdf_error': ''}
    except Exception as exc:
        return {'pdf_path': str(pdf_fp) if existing_size else '', 'pdf_status': 'failed',
                'pdf_size': existing_size, 'pdf_error': f'{type(exc).__name__}: {exc}'}
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
