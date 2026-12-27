from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
from trade_view.common.db import serialized_repository


@serialized_repository
class KnowledgeRepository:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.path))
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.execute(
            '''
            CREATE TABLE IF NOT EXISTS knowledge_document (
                doc_id TEXT PRIMARY KEY,
                source_type TEXT,
                symbol TEXT,
                title TEXT,
                pub_time TIMESTAMP,
                url TEXT,
                content_text TEXT,
                summary TEXT,
                raw_path TEXT,
                normalized_path TEXT,
                content_hash TEXT,
                extra_json TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            '''
        )
        self.conn.execute(
            '''
            CREATE TABLE IF NOT EXISTS knowledge_sync_manifest (
                sync_id TEXT PRIMARY KEY,
                source_type TEXT,
                started_at TIMESTAMP,
                finished_at TIMESTAMP,
                params_json TEXT,
                rows INTEGER,
                message TEXT,
                status TEXT
            )
            '''
        )

    def upsert_documents(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        ids = df['doc_id'].astype(str).tolist()
        placeholders = ','.join(['?'] * len(ids))
        self.conn.execute(f'DELETE FROM knowledge_document WHERE doc_id IN ({placeholders})', ids)
        self.conn.register('_knowledge_df', df)
        try:
            self.conn.execute('INSERT INTO knowledge_document SELECT * FROM _knowledge_df')
        finally:
            self.conn.unregister('_knowledge_df')

    def insert_manifest(self, sync_id: str, source_type: str, started_at: Any, finished_at: Any, params_json: str, rows: int, message: str, status: str) -> None:
        self.conn.execute('DELETE FROM knowledge_sync_manifest WHERE sync_id = ?', [sync_id])
        self.conn.execute(
            'INSERT INTO knowledge_sync_manifest(sync_id, source_type, started_at, finished_at, params_json, rows, message, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            [sync_id, source_type, started_at, finished_at, params_json, int(rows), message, status],
        )

    def search(self, keyword: str | None = None, symbol: str | None = None, source_type: str | None = None, limit: int = 100) -> pd.DataFrame:
        sql = (
            'SELECT * FROM knowledge_document WHERE '
            '(? IS NULL OR symbol = ?) AND (? IS NULL OR source_type = ?) AND '
            '(? IS NULL OR title ILIKE ? OR content_text ILIKE ? OR summary ILIKE ?) '
            'ORDER BY pub_time DESC NULLS LAST, created_at DESC LIMIT ?'
        )
        like = f'%{keyword}%' if keyword else None
        return self.conn.execute(sql, [symbol, symbol, source_type, source_type, keyword, like, like, like, int(limit)]).df()

    def list_stock_docs(self, symbol: str, source_type: str | None = None, limit: int = 200) -> pd.DataFrame:
        return self.conn.execute(
            'SELECT * FROM knowledge_document WHERE symbol = ? AND (? IS NULL OR source_type = ?) ORDER BY pub_time DESC NULLS LAST LIMIT ?',
            [str(symbol).zfill(6), source_type, source_type, int(limit)],
        ).df()

    def list_manifests(self, source_type: str | None = None, limit: int = 100) -> pd.DataFrame:
        return self.conn.execute(
            'SELECT * FROM knowledge_sync_manifest WHERE (? IS NULL OR source_type = ?) ORDER BY started_at DESC LIMIT ?',
            [source_type, source_type, int(limit)],
        ).df()

    def catalog(self) -> dict[str, Any]:
        tables = self.conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='main' ORDER BY table_name").df()
        out = {'tables': []}
        for table_name in tables['table_name'].tolist():
            cols = self.conn.execute('SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position', [table_name]).df()
            out['tables'].append({'table_name': table_name, 'columns': cols.to_dict(orient='records')})
        return out



    def source_breakdown(self, symbol: str, limit_docs: int = 5) -> dict[str, Any]:
        symbol = str(symbol).zfill(6)
        counts = self.conn.execute(
            'SELECT source_type, COUNT(*) AS cnt FROM knowledge_document WHERE symbol = ? GROUP BY source_type ORDER BY cnt DESC, source_type',
            [symbol],
        ).df()
        latest = self.conn.execute(
            'SELECT doc_id, source_type, symbol, title, pub_time, summary, normalized_path, url FROM knowledge_document WHERE symbol = ? ORDER BY pub_time DESC NULLS LAST, created_at DESC LIMIT ?',
            [symbol, int(limit_docs)],
        ).df()
        return {
            'symbol': symbol,
            'source_counts': counts.to_dict(orient='records'),
            'latest_docs': latest.to_dict(orient='records'),
        }

    def export_catalog(self, schema_dir: Path) -> None:
        schema_dir.mkdir(parents=True, exist_ok=True)
        catalog = self.catalog()
        (schema_dir / 'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')
        for table in catalog['tables']:
            lines = [f"# {table['table_name']}", '', '| column | type |', '|---|---|']
            for col in table['columns']:
                lines.append(f"| {col['column_name']} | {col['data_type']} |")
            (schema_dir / f"{table['table_name']}.md").write_text('\n'.join(lines), encoding='utf-8')
