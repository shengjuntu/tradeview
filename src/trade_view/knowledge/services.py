from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from .adapters import TushareKnowledgeAdapter
from .db import KnowledgeRepository
from .storage import KnowledgePaths, build_doc_id, write_doc_files


def _symbol_from_ts_code(ts_code: str | None) -> str | None:
    if not ts_code:
        return None
    return str(ts_code).split('.')[0].zfill(6)


def _safe_text(v: Any) -> str:
    if v is None or pd.isna(v):
        return ''
    return str(v)


@dataclass
class KnowledgeSyncResult:
    sync_id: str
    source_type: str
    rows: int
    status: str
    message: str


class KnowledgeEngine:
    def __init__(self, data_dir: str | Path, token: str | None = None) -> None:
        self.paths = KnowledgePaths(Path(data_dir))
        self.paths.ensure()
        self.repo = KnowledgeRepository(self.paths.duckdb_path)
        self._token = token
        self._adapter = None

    @property
    def adapter(self) -> TushareKnowledgeAdapter:
        if self._adapter is None:
            self._adapter = TushareKnowledgeAdapter(token=self._token)
        return self._adapter

    def _normalize_documents(self, source_type: str, df: pd.DataFrame) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        if df is None or df.empty:
            return pd.DataFrame(columns=['doc_id','source_type','symbol','title','pub_time','url','content_text','summary','raw_path','normalized_path','content_hash','extra_json'])
        now = pd.Timestamp.now().tz_localize(None)
        for _, r in df.iterrows():
            if source_type == 'anns_d':
                symbol = _symbol_from_ts_code(r.get('ts_code'))
                title = _safe_text(r.get('title'))
                pub_time = pd.to_datetime(r.get('rec_time') or r.get('ann_date'), errors='coerce')
                content = title
                summary = title
                url = _safe_text(r.get('url'))
            elif source_type == 'research_report':
                symbol = _symbol_from_ts_code(r.get('ts_code'))
                title = _safe_text(r.get('title'))
                pub_time = pd.to_datetime(r.get('trade_date'), errors='coerce')
                content = _safe_text(r.get('abstr'))
                summary = content[:400]
                url = _safe_text(r.get('url'))
            elif source_type == 'news':
                symbol = None
                title = _safe_text(r.get('title'))
                pub_time = pd.to_datetime(r.get('datetime'), errors='coerce')
                content = _safe_text(r.get('content'))
                summary = content[:400]
                url = ''
            elif source_type in {'irm_qa_sh', 'irm_qa_sz'}:
                symbol = _symbol_from_ts_code(r.get('ts_code'))
                q = _safe_text(r.get('q'))
                a = _safe_text(r.get('a'))
                title = q[:120] or f'{source_type}_{symbol or "unknown"}'
                pub_time = pd.to_datetime(r.get('pub_time') or r.get('trade_date'), errors='coerce')
                content = f'Q: {q}\n\nA: {a}'.strip()
                summary = a[:400] if a else q[:400]
                url = ''
            else:
                continue
            payload = r.to_dict()
            payload['source_type'] = source_type
            payload['symbol'] = symbol
            payload['pub_time'] = None if pd.isna(pub_time) else pub_time.isoformat()
            payload['url'] = url
            doc_id = build_doc_id(source_type, symbol, payload['pub_time'], title, content)
            raw_path, normalized_path = write_doc_files(self.paths, source_type, pub_time, doc_id, payload, title, content)
            rows.append({
                'doc_id': doc_id,
                'source_type': source_type,
                'symbol': symbol,
                'title': title,
                'pub_time': None if pd.isna(pub_time) else pd.Timestamp(pub_time).tz_localize(None) if getattr(pub_time, 'tzinfo', None) else pub_time,
                'url': url,
                'content_text': content,
                'summary': summary,
                'raw_path': raw_path,
                'normalized_path': normalized_path,
                'content_hash': hashlib.sha1(content.encode('utf-8')).hexdigest()[:24],
                'extra_json': json.dumps(payload, ensure_ascii=False, default=str),
                'created_at': now,
            })
        return pd.DataFrame(rows)

    def sync(self, source_type: str, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None,
             trade_date: str | None = None, ann_date: str | None = None, src: str | None = None, report_type: str | None = None,
             inst_csname: str | None = None, ind_name: str | None = None) -> dict[str, Any]:
        sync_id = datetime.utcnow().strftime('%Y%m%d_%H%M%S_') + source_type
        started_at = pd.Timestamp.now().tz_localize(None)
        params = {
            'symbols': symbols, 'start_date': start_date, 'end_date': end_date, 'trade_date': trade_date,
            'ann_date': ann_date, 'src': src, 'report_type': report_type, 'inst_csname': inst_csname, 'ind_name': ind_name,
        }
        try:
            if source_type == 'anns_d':
                raw = self.adapter.anns_d(symbols=symbols, start_date=start_date, end_date=end_date, ann_date=ann_date)
            elif source_type == 'research_report':
                raw = self.adapter.research_report(symbols=symbols, start_date=start_date, end_date=end_date, trade_date=trade_date,
                                                   report_type=report_type, inst_csname=inst_csname, ind_name=ind_name)
            elif source_type == 'news':
                if not start_date or not end_date or not src:
                    raise ValueError('news sync requires --start-date --end-date --src')
                raw = self.adapter.news(start_date=start_date, end_date=end_date, src=src)
            elif source_type == 'irm_qa_sh':
                raw = self.adapter.irm_qa_sh(symbols=symbols, start_date=start_date, end_date=end_date, trade_date=trade_date)
            elif source_type == 'irm_qa_sz':
                raw = self.adapter.irm_qa_sz(symbols=symbols, start_date=start_date, end_date=end_date, trade_date=trade_date)
            else:
                raise ValueError(f'unsupported knowledge source: {source_type}')
            docs = self._normalize_documents(source_type, raw)
            if not docs.empty:
                self.repo.upsert_documents(docs)
            finished_at = pd.Timestamp.now().tz_localize(None)
            self.repo.insert_manifest(sync_id, source_type, started_at, finished_at, json.dumps(params, ensure_ascii=False), int(len(docs)), 'ok', 'success')
            return {'sync_id': sync_id, 'source_type': source_type, 'rows': int(len(docs)), 'items': docs[['doc_id','source_type','symbol','title','pub_time','url']].to_dict(orient='records') if not docs.empty else []}
        except Exception as exc:
            finished_at = pd.Timestamp.now().tz_localize(None)
            self.repo.insert_manifest(sync_id, source_type, started_at, finished_at, json.dumps(params, ensure_ascii=False), 0, str(exc), 'failed')
            raise

    def search(self, keyword: str | None = None, symbol: str | None = None, source_type: str | None = None, limit: int = 100) -> pd.DataFrame:
        symbol = str(symbol).zfill(6) if symbol else None
        return self.repo.search(keyword=keyword, symbol=symbol, source_type=source_type, limit=limit)

    def list_stock_docs(self, symbol: str, source_type: str | None = None, limit: int = 200) -> pd.DataFrame:
        return self.repo.list_stock_docs(symbol=symbol, source_type=source_type, limit=limit)

    def list_manifests(self, source_type: str | None = None, limit: int = 100) -> pd.DataFrame:
        return self.repo.list_manifests(source_type=source_type, limit=limit)



    def summarize_stock_docs(self, symbol: str, limit: int = 5) -> dict[str, Any]:
        payload = self.repo.source_breakdown(symbol, limit_docs=limit)
        counts = payload.get('source_counts', [])
        latest_docs = payload.get('latest_docs', [])
        parts: list[str] = []
        if counts:
            parts.append('来源分布：' + '，'.join(f"{row['source_type']} {row['cnt']}篇" for row in counts))
        if latest_docs:
            parts.append('最近材料：' + '；'.join(f"[{row.get('source_type')}] {row.get('title')}" for row in latest_docs[:3]))
        return {
            'symbol': str(symbol).zfill(6),
            'source_counts': counts,
            'latest_docs': latest_docs,
            'summary_text': ' '.join(parts).strip(),
        }

    def export_schema(self) -> None:
        self.repo.export_catalog(self.paths.schema_dir)
