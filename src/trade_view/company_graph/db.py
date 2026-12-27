from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
from trade_view.common.db import serialized_repository


@serialized_repository
class CompanyGraphRepository:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(self.db_path))
        self._init_db()

    @contextmanager
    def _connect(self):
        # Public methods hold the path lock and mutation transaction.
        # Reuse this connection so edge deletion and _upsert commit together.
        yield self.conn

    @staticmethod
    def _table_columns(con: duckdb.DuckDBPyConnection, table: str) -> list[str]:
        rows = con.execute(f"PRAGMA table_info('{table}')").fetchall()
        return [str(r[1]) for r in rows]

    @classmethod
    def _ensure_column(cls, con: duckdb.DuckDBPyConnection, table: str, column: str, ddl: str) -> None:
        if column not in cls._table_columns(con, table):
            con.execute(f'ALTER TABLE {table} ADD COLUMN {ddl}')

    def _init_db(self) -> None:
        with self._connect() as con:
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS sync_manifest (
                    sync_id TEXT,
                    source_type TEXT,
                    rows INTEGER,
                    source_path TEXT,
                    params_json TEXT,
                    synced_at TIMESTAMP,
                    status TEXT,
                    message TEXT
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS company_node (
                    symbol TEXT PRIMARY KEY,
                    ts_code TEXT,
                    name TEXT,
                    area TEXT,
                    industry TEXT,
                    market TEXT,
                    exchange TEXT,
                    list_date DATE,
                    company_name TEXT,
                    chairman TEXT,
                    manager TEXT,
                    secretary TEXT,
                    reg_capital DOUBLE,
                    setup_date DATE,
                    province TEXT,
                    city TEXT,
                    website TEXT,
                    email TEXT,
                    office TEXT,
                    employees INTEGER,
                    main_business TEXT,
                    business_scope TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS product_node (
                    product_key TEXT PRIMARY KEY,
                    product_name TEXT,
                    category TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS industry_node (
                    industry_code TEXT PRIMARY KEY,
                    industry_name TEXT,
                    level TEXT,
                    parent_code TEXT,
                    src TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS theme_node (
                    theme_code TEXT PRIMARY KEY,
                    theme_name TEXT,
                    theme_type TEXT,
                    src TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS company_product_edge (
                    edge_id TEXT PRIMARY KEY,
                    symbol TEXT,
                    product_key TEXT,
                    product_name TEXT,
                    dimension_type TEXT,
                    end_date DATE,
                    bz_item TEXT,
                    bz_sales DOUBLE,
                    bz_profit DOUBLE,
                    bz_cost DOUBLE,
                    curr_type TEXT,
                    update_flag TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS company_industry_edge (
                    edge_id TEXT PRIMARY KEY,
                    symbol TEXT,
                    industry_code TEXT,
                    industry_name TEXT,
                    in_date DATE,
                    out_date DATE,
                    is_new TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS industry_hierarchy_edge (
                    edge_id TEXT PRIMARY KEY,
                    parent_code TEXT,
                    child_code TEXT,
                    src TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS company_theme_edge (
                    edge_id TEXT PRIMARY KEY,
                    symbol TEXT,
                    theme_code TEXT,
                    theme_name TEXT,
                    theme_type TEXT,
                    in_date DATE,
                    out_date DATE,
                    is_new TEXT,
                    src TEXT,
                    updated_at TIMESTAMP
                )
                '''
            )
            con.execute(
                '''
                CREATE TABLE IF NOT EXISTS company_doc_manifest (
                    doc_id TEXT PRIMARY KEY,
                    symbol TEXT,
                    ann_date DATE,
                    title TEXT,
                    url TEXT,
                    raw_path TEXT,
                    normalized_path TEXT,
                    source_type TEXT,
                    content_hash TEXT,
                    pdf_path TEXT,
                    pdf_status TEXT,
                    pdf_size BIGINT,
                    updated_at TIMESTAMP
                )
                '''
            )
            # Migrations for existing V3.5 databases.
            self._ensure_column(con, 'company_product_edge', 'dimension_type', 'dimension_type TEXT')
            self._ensure_column(con, 'theme_node', 'theme_type', 'theme_type TEXT')
            self._ensure_column(con, 'company_theme_edge', 'theme_type', 'theme_type TEXT')
            self._ensure_column(con, 'company_doc_manifest', 'pdf_path', 'pdf_path TEXT')
            self._ensure_column(con, 'company_doc_manifest', 'pdf_status', 'pdf_status TEXT')
            self._ensure_column(con, 'company_doc_manifest', 'pdf_size', 'pdf_size BIGINT')

    def _align_to_table(self, con: duckdb.DuckDBPyConnection, table: str, df: pd.DataFrame) -> pd.DataFrame:
        cols = self._table_columns(con, table)
        aligned = df.copy()
        for col in cols:
            if col not in aligned.columns:
                aligned[col] = pd.NA
        return aligned[cols]

    def _upsert(self, table: str, df: pd.DataFrame, key_cols: list[str]) -> None:
        if df is None or df.empty:
            return
        with self._connect() as con:
            tmp = f'tmp_{table}'
            aligned = self._align_to_table(con, table, df)
            con.register(tmp, aligned)
            where = ' AND '.join([f't.{c} = s.{c}' for c in key_cols])
            cols = self._table_columns(con, table)
            col_sql = ', '.join(cols)
            select_sql = ', '.join([f's.{c}' for c in cols])
            statement = f'INSERT INTO {table} ({col_sql}) SELECT {select_sql} FROM {tmp} s'
            try:
                if table == 'company_doc_manifest':
                    # Updating in place avoids deleting and reinserting an indexed
                    # doc_id in one transaction on older DuckDB releases.
                    if aligned.duplicated(subset=key_cols).any():
                        raise ValueError('Conflicting announcement rows for the same doc_id')
                    updates = ', '.join(f'{c} = excluded.{c}' for c in cols if c not in key_cols)
                    statement += f' ON CONFLICT (doc_id) DO UPDATE SET {updates}'
                else:
                    con.execute(f'DELETE FROM {table} t USING {tmp} s WHERE {where}')
                con.execute(statement)
            finally:
                con.unregister(tmp)

    def insert_manifest(self, rows: pd.DataFrame) -> None:
        if rows is None or rows.empty:
            return
        with self._connect() as con:
            aligned = self._align_to_table(con, 'sync_manifest', rows)
            con.register('tmp_manifest', aligned)
            cols = self._table_columns(con, 'sync_manifest')
            col_sql = ', '.join(cols)
            select_sql = ', '.join([f'm.{c}' for c in cols])
            con.execute(f'INSERT INTO sync_manifest ({col_sql}) SELECT {select_sql} FROM tmp_manifest m')
            con.unregister('tmp_manifest')

    def upsert_company_nodes(self, df: pd.DataFrame) -> None:
        self._upsert('company_node', df, ['symbol'])

    def upsert_product_nodes(self, df: pd.DataFrame) -> None:
        self._upsert('product_node', df, ['product_key'])

    def upsert_industry_nodes(self, df: pd.DataFrame) -> None:
        self._upsert('industry_node', df, ['industry_code'])

    def upsert_theme_nodes(self, df: pd.DataFrame) -> None:
        self._upsert('theme_node', df, ['theme_code'])

    def replace_company_product_edges(self, symbol: str, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        with self._connect() as con:
            con.execute('DELETE FROM company_product_edge WHERE symbol = ?', [str(symbol).zfill(6)])
        self._upsert('company_product_edge', df, ['edge_id'])

    def upsert_company_industry_edges(self, df: pd.DataFrame) -> None:
        """Merge successful partitions without deleting unobserved relations."""
        self._upsert('company_industry_edge', df, ['edge_id'])

    def upsert_company_theme_edges(self, df: pd.DataFrame) -> None:
        """Merge successful partitions without deleting unobserved relations."""
        self._upsert('company_theme_edge', df, ['edge_id'])

    def replace_company_industry_edges(self, symbols: list[str] | None, df: pd.DataFrame) -> None:
        if symbols == [] or df is None or df.empty:
            return
        with self._connect() as con:
            if symbols:
                for sym in [str(s).zfill(6) for s in symbols]:
                    con.execute('DELETE FROM company_industry_edge WHERE symbol = ?', [sym])
            else:
                con.execute('DELETE FROM company_industry_edge')
        self._upsert('company_industry_edge', df, ['edge_id'])

    def replace_industry_hierarchy_edges(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        with self._connect() as con:
            con.execute('DELETE FROM industry_hierarchy_edge')
        self._upsert('industry_hierarchy_edge', df, ['edge_id'])

    def replace_company_theme_edges(self, symbols: list[str] | None, src: str, df: pd.DataFrame) -> None:
        if symbols == [] or df is None or df.empty:
            return
        with self._connect() as con:
            if symbols:
                for sym in [str(s).zfill(6) for s in symbols]:
                    con.execute('DELETE FROM company_theme_edge WHERE symbol = ? AND src = ?', [sym, src])
            else:
                con.execute('DELETE FROM company_theme_edge WHERE src = ?', [src])
        self._upsert('company_theme_edge', df, ['edge_id'])

    def upsert_doc_manifests(self, df: pd.DataFrame) -> None:
        self._upsert('company_doc_manifest', df, ['doc_id'])

    def _query_mainbz(self, con: duckdb.DuckDBPyConnection, symbol: str, where: str, limit: int) -> pd.DataFrame:
        return con.execute(
            f'''
            SELECT *
            FROM company_product_edge
            WHERE symbol = ? AND {where}
            ORDER BY end_date DESC NULLS LAST, bz_sales DESC NULLS LAST
            LIMIT ?
            ''',
            [symbol, int(limit)],
        ).df()

    def get_company_profile(self, symbol: str) -> dict[str, Any]:
        symbol = str(symbol).zfill(6)
        with self._connect() as con:
            company = con.execute('SELECT * FROM company_node WHERE symbol = ?', [symbol]).df()
            products = self._query_mainbz(con, symbol, "COALESCE(dimension_type, 'product') IN ('product', 'segment')", 20)
            business_segments = self._query_mainbz(con, symbol, "COALESCE(dimension_type, 'product') IN ('segment', 'industry')", 20)
            regions = self._query_mainbz(con, symbol, "COALESCE(dimension_type, 'product') = 'region'", 20)
            mainbz = self._query_mainbz(con, symbol, '1=1', 50)
            industries = con.execute('SELECT * FROM company_industry_edge WHERE symbol = ? ORDER BY is_new DESC, in_date DESC NULLS LAST LIMIT 20', [symbol]).df()
            theme_all = con.execute(
                '''
                SELECT *
                FROM company_theme_edge
                WHERE symbol = ?
                ORDER BY
                    CASE COALESCE(theme_type, 'concept')
                        WHEN 'concept' THEN 1
                        WHEN 'event' THEN 2
                        WHEN 'industry' THEN 3
                        WHEN 'region' THEN 4
                        WHEN 'market' THEN 5
                        WHEN 'style' THEN 6
                        WHEN 'index' THEN 7
                        ELSE 8
                    END,
                    is_new DESC, in_date DESC NULLS LAST, theme_name
                LIMIT 200
                ''',
                [symbol],
            ).df()
            if not theme_all.empty:
                theme_type_series = theme_all['theme_type'].fillna('concept') if 'theme_type' in theme_all.columns else pd.Series(['concept'] * len(theme_all), index=theme_all.index)
                themes = theme_all[theme_type_series.isin(['concept', 'event'])].head(50)
                theme_concepts = theme_all[theme_type_series == 'concept'].head(50)
                theme_events = theme_all[theme_type_series == 'event'].head(50)
                theme_industries = theme_all[theme_type_series == 'industry'].head(50)
                theme_styles = theme_all[theme_type_series == 'style'].head(50)
                theme_indices = theme_all[theme_type_series == 'index'].head(50)
                theme_regions = theme_all[theme_type_series == 'region'].head(50)
                theme_markets = theme_all[theme_type_series == 'market'].head(50)
            else:
                themes = theme_concepts = theme_events = theme_industries = theme_styles = theme_indices = theme_regions = theme_markets = theme_all
            docs = con.execute('SELECT * FROM company_doc_manifest WHERE symbol = ? ORDER BY ann_date DESC NULLS LAST LIMIT 20', [symbol]).df()
        return {
            'company': company.to_dict(orient='records')[0] if not company.empty else None,
            # Compatibility key: product + business segment rows, excluding region rows.
            'products': products.to_dict(orient='records'),
            'business_segments': business_segments.to_dict(orient='records'),
            'regions': regions.to_dict(orient='records'),
            'mainbz': mainbz.to_dict(orient='records'),
            'industries': industries.to_dict(orient='records'),
            # Compatibility key: default theme view only includes concept/event-like labels.
            'themes': themes.to_dict(orient='records'),
            'theme_concepts': theme_concepts.to_dict(orient='records'),
            'theme_events': theme_events.to_dict(orient='records'),
            'theme_industries': theme_industries.to_dict(orient='records'),
            'theme_styles': theme_styles.to_dict(orient='records'),
            'theme_indices': theme_indices.to_dict(orient='records'),
            'theme_regions': theme_regions.to_dict(orient='records'),
            'theme_markets': theme_markets.to_dict(orient='records'),
            'theme_all': theme_all.to_dict(orient='records'),
            'docs': docs.to_dict(orient='records'),
        }

    def find_companies_by_theme(self, theme_code: str | None = None, theme_name: str | None = None, theme_type: str | None = None, limit: int = 100) -> pd.DataFrame:
        sql = '''
        SELECT e.symbol, c.name, e.theme_code, e.theme_name, e.theme_type, e.src, e.is_new, e.in_date, e.out_date
        FROM company_theme_edge e
        LEFT JOIN company_node c USING(symbol)
        WHERE 1=1
        '''
        params: list[object] = []
        if theme_code:
            sql += ' AND e.theme_code = ?'
            params.append(theme_code)
        if theme_name:
            sql += ' AND e.theme_name LIKE ?'
            params.append(f'%{theme_name}%')
        if theme_type:
            sql += " AND COALESCE(e.theme_type, 'concept') = ?"
            params.append(theme_type)
        sql += " ORDER BY COALESCE(e.theme_type, 'concept'), e.is_new DESC, e.in_date DESC NULLS LAST LIMIT ?"
        params.append(int(limit))
        with self._connect() as con:
            return con.execute(sql, params).df()

    def export_catalog(self, schema_dir: str | Path) -> None:
        schema_dir = Path(schema_dir)
        schema_dir.mkdir(parents=True, exist_ok=True)
        with self._connect() as con:
            tables = con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='main' ORDER BY table_name").fetchall()
            catalog = []
            for (table_name,) in tables:
                cols = con.execute(f"PRAGMA table_info('{table_name}')").fetchall()
                rows = [{'cid': c[0], 'name': c[1], 'type': c[2], 'notnull': c[3], 'default': c[4], 'pk': c[5]} for c in cols]
                catalog.append({'table_name': table_name, 'columns': rows})
                (schema_dir / f'{table_name}.json').write_text(json.dumps({'table_name': table_name, 'columns': rows}, ensure_ascii=False, indent=2), encoding='utf-8')
                md = [f'# {table_name}', '', '| name | type | pk |', '|---|---|---|']
                md.extend([f"| {r['name']} | {r['type']} | {r['pk']} |" for r in rows])
                (schema_dir / f'{table_name}.md').write_text('\n'.join(md), encoding='utf-8')
            (schema_dir / 'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding='utf-8')

    def product_matches(self, product: str):
        """Product name matches only. They do not establish a trade relationship."""
        if len(product) < 2:
            return []
        with self._connect() as con:
            rows = con.execute("""
                SELECT p.symbol, COALESCE(NULLIF(c.name,''), c.company_name, p.symbol),
                       COALESCE(NULLIF(p.product_name,''),p.bz_item), p.end_date
                FROM company_product_edge p JOIN company_node c USING(symbol)
                WHERE contains(lower(coalesce(p.product_name,'')), lower(?))
                   OR contains(lower(coalesce(p.bz_item,'')), lower(?))
                QUALIFY row_number() OVER(PARTITION BY p.symbol ORDER BY p.end_date DESC NULLS LAST, p.edge_id)=1
                ORDER BY p.end_date DESC NULLS LAST, p.symbol LIMIT 6
            """, [product, product]).fetchall()
        return [dict(symbol=s, name=n, product=p, period=str(d) if d else '') for s,n,p,d in rows]
