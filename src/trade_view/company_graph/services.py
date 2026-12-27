from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable

import pandas as pd
from trade_view.common.db import database_lock

from .adapters import CninfoAnnouncementAdapter, CompanyGraphDataAdapter, TushareCompanyGraphAdapter
from .db import CompanyGraphRepository
from .storage import CompanyGraphPaths, download_announcement_pdf, save_raw_table, write_announcement_doc


def _safe_df(df: Any) -> pd.DataFrame:
    """Return a real DataFrame without relying on DataFrame truthiness."""
    return df if isinstance(df, pd.DataFrame) else pd.DataFrame()


def _now() -> pd.Timestamp:
    return pd.Timestamp.now().tz_localize(None)


def _symbol_from_ts_code(ts_code: str | None) -> str | None:
    if not ts_code:
        return None
    return str(ts_code).split('.')[0].zfill(6)


def _normalize_symbol(symbol: Any) -> str:
    return str(symbol).strip().split('.')[0].zfill(6)


def _edge_id(*parts: Any) -> str:
    return hashlib.sha1('|'.join('' if p is None else str(p) for p in parts).encode('utf-8')).hexdigest()[:24]


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _series_or_default(df: pd.DataFrame, column: str, default: Any = pd.NA) -> pd.Series:
    if column in df.columns:
        return df[column]
    return pd.Series([default] * len(df), index=df.index)


def _error_item(item_key: str, exc: Exception) -> dict[str, Any]:
    return {'item_key': item_key, 'error': str(exc), 'error_type': type(exc).__name__}


def _first_existing_col(df: pd.DataFrame, candidates: list[str]) -> str | None:
    for col in candidates:
        if col in df.columns:
            return col
    return None


def _normalize_symbol_series(series: pd.Series) -> pd.Series:
    text = series.astype(str).str.strip()
    extracted = text.str.extract(r'(\d{6})', expand=False)
    fallback = text.str.split('.').str[0]
    return extracted.fillna(fallback).astype(str).str.zfill(6)



_REGION_EXACT_NAMES = {
    '中国大陆', '大陆', '国内', '境内', '境外', '海外', '国外', '国际',
    '华东', '华南', '华北', '华中', '西南', '西北', '东北',
    '港澳台', '香港', '澳门', '台湾', '其他地区', '其他业务(地区)',
}
_REGION_KEYWORDS = ('(地区)', '地区', '区域', '境内', '境外', '海外', '国外', '中国大陆')
_SEGMENT_KEYWORDS = ('业务', '分销', '销售', '服务', '代理', '自产', '商品')
_INDUSTRY_KEYWORDS = ('(行业)', '行业')


def _clean_mainbz_item(value: Any) -> str:
    if value is None or pd.isna(value):
        return ''
    return str(value).strip()


def _classify_mainbz_dimension(item: Any) -> str:
    """Classify fina_mainbz rows into product/segment/region/industry/other.

    Tushare's fina_mainbz mixes products, business segments, industry splits
    and regional splits in bz_item. We keep one physical edge table but mark
    dimension_type to avoid polluting product graph.
    """
    name = _clean_mainbz_item(item)
    if not name:
        return 'other'
    compact = name.replace(' ', '').replace('（', '(').replace('）', ')')
    if compact in _REGION_EXACT_NAMES or any(k in compact for k in _REGION_KEYWORDS):
        return 'region'
    if any(k in compact for k in _INDUSTRY_KEYWORDS):
        return 'industry'
    if compact.endswith('业') and '业务' not in compact:
        return 'industry'
    if any(k in compact for k in _SEGMENT_KEYWORDS):
        return 'segment'
    if compact in {'其他', '其他业务'}:
        return 'other'
    return 'product'


def _mainbz_dimension_counts(series: pd.Series) -> dict[str, int]:
    if series is None or len(series) == 0:
        return {}
    return {str(k): int(v) for k, v in series.value_counts(dropna=False).sort_index().items()}


_CN_PROVINCES_AND_REGIONS = {
    '北京', '天津', '上海', '重庆', '河北', '山西', '辽宁', '吉林', '黑龙江', '江苏', '浙江', '安徽',
    '福建', '江西', '山东', '河南', '湖北', '湖南', '广东', '海南', '四川', '贵州', '云南', '陕西',
    '甘肃', '青海', '台湾', '内蒙古', '广西', '西藏', '宁夏', '新疆', '香港', '澳门', '京津冀',
    '长三角', '珠三角', '粤港澳大湾区', '雄安新区', '成渝', '东北振兴', '海南自贸区',
}
_THEME_INDEX_KEYWORDS = (
    '同花顺全A', '同花顺沪深', '同花顺创指', '同花顺大盘', '同花顺中盘', '同花顺小盘',
    '金仓', '全收益', '沪深全A', '沪深京', '等权', '指数', '样本', '宽基', '除科创板',
    '除金融', '除石油石化',
)
_THEME_MARKET_KEYWORDS = ('深股通', '沪股通', '陆股通', '港股通', '融资融券', '转融通', '北交所', '科创板', '创业板')
_THEME_STYLE_KEYWORDS = (
    '高估值', '低估值', '高盈利', '低盈利', '高动量', '低动量', '高市净率', '低市净率',
    '高价股', '低价股', '保守投资', '价值投资', '成长', '破净', '低市盈率', '高市盈率',
    '大盘', '中盘', '小盘',
)
_THEME_EVENT_KEYWORDS = (
    '昨日', '近期', '今日', '涨停', '跌停', '连板', '强势', '高振幅', '活跃', '异动', '龙虎榜',
    '新高', '新低', '回调', '反弹', '资金流入', '资金流出',
)
_THEME_INDUSTRY_HINTS = (
    '行业', 'A股)', 'Ⅲ', 'Ⅳ', '工业', '资本品', '经销商', '电子', '半导体', '元器件', '软件',
    '通信', '传媒', '计算机', '医药', '医疗', '化工', '机械', '设备', '汽车', '军工', '电力',
    '新能源', '光伏', '储能', '银行', '证券', '保险', '房地产', '建筑', '建材', '煤炭', '有色',
    '钢铁', '农业', '食品', '饮料', '家电', '纺织', '轻工', '零售', '物流', '运输', '旅游',
)


def _classify_theme_type(theme_name: Any, theme_code: Any = None, src: str | None = None) -> str:
    """Classify Tushare THS/DC labels into concept/index/style/region/etc.

    THS/DC membership payloads mix true concepts with broad indices, styles,
    regions, industries and short-term event labels. Keep all rows but mark the
    type so downstream strategy code can choose a clean subset.
    """
    name = '' if theme_name is None or pd.isna(theme_name) else str(theme_name).strip()
    code = '' if theme_code is None or pd.isna(theme_code) else str(theme_code).strip()
    compact = name.replace(' ', '').replace('（', '(').replace('）', ')')
    if not compact:
        return 'other'
    if compact in _CN_PROVINCES_AND_REGIONS:
        return 'region'
    if any(k in compact for k in _THEME_EVENT_KEYWORDS):
        return 'event'
    if any(k in compact for k in _THEME_MARKET_KEYWORDS):
        return 'market'
    if any(k in compact for k in _THEME_STYLE_KEYWORDS):
        return 'style'
    if any(k in compact for k in _THEME_INDUSTRY_HINTS):
        return 'industry'
    if any(k in compact for k in _THEME_INDEX_KEYWORDS):
        return 'index'
    return 'concept'


def _theme_type_counts(series: pd.Series) -> dict[str, int]:
    if series is None or len(series) == 0:
        return {}
    return {str(k): int(v) for k, v in series.value_counts(dropna=False).sort_index().items()}


def _prepare_index_member_all_edges(members: pd.DataFrame, classify: pd.DataFrame) -> pd.DataFrame:
    """Normalize Tushare index_member_all payloads across schema variants.

    Tushare may return older columns like con_code/index_code or SW-style
    columns like ts_code/l1_code/l2_code/l3_code. We link each company to
    the deepest available industry code, usually l3_code for SW2021.
    """
    stock_col = _first_existing_col(members, ['con_code', 'ts_code', 'code', 'symbol'])
    if stock_col is None:
        raise ValueError(f"index_member_all result missing stock symbol column; columns={list(members.columns)}")

    pairs = [
        ('index_code', 'industry_name'),
        ('industry_code', 'industry_name'),
        ('l3_code', 'l3_name'),
        ('l2_code', 'l2_name'),
        ('l1_code', 'l1_name'),
    ]
    code_col = None
    name_col = None
    for cand_code, cand_name in pairs:
        if cand_code in members.columns:
            code_col = cand_code
            name_col = cand_name if cand_name in members.columns else None
            break
    if code_col is None:
        raise ValueError(f"index_member_all result missing industry code column; expected one of index_code/industry_code/l3_code/l2_code/l1_code; columns={list(members.columns)}")

    out = members.copy()
    out['symbol'] = _normalize_symbol_series(out[stock_col])
    out['industry_code'] = out[code_col].astype(str)
    out['industry_name_member'] = out[name_col].astype(str) if name_col else pd.Series([pd.NA] * len(out), index=out.index)

    if {'industry_code', 'industry_name'}.issubset(classify.columns):
        classify_map = classify[['industry_code', 'industry_name']].drop_duplicates()
    else:
        classify_map = pd.DataFrame(columns=['industry_code', 'industry_name'])
    out = out.merge(classify_map, on='industry_code', how='left')
    out['industry_name'] = out['industry_name'].fillna(out['industry_name_member'])
    return out


class CompanyGraphEngine:
    def __init__(self, data_dir: str | Path, adapter: CompanyGraphDataAdapter | None = None, token: str | None = None) -> None:
        self.paths = CompanyGraphPaths(Path(data_dir))
        self.paths.ensure()
        self.repo = CompanyGraphRepository(self.paths.duckdb_path)
        self._adapter = adapter
        self._cninfo_adapter: CninfoAnnouncementAdapter | None = None
        self._token = token or os.environ.get('TUSHARE_TOKEN')

    @property
    def adapter(self) -> CompanyGraphDataAdapter:
        if self._adapter is None:
            self._adapter = TushareCompanyGraphAdapter(token=self._token)
        return self._adapter

    @property
    def cninfo_adapter(self) -> CninfoAnnouncementAdapter:
        if self._cninfo_adapter is None:
            self._cninfo_adapter = CninfoAnnouncementAdapter()
        return self._cninfo_adapter

    def _insert_manifest(
        self,
        source_type: str,
        rows: int,
        source_path: str = '',
        params: dict[str, Any] | None = None,
        status: str = 'ok',
        message: str = 'success',
    ) -> None:
        ts = _now()
        self.repo.insert_manifest(pd.DataFrame([{
            'sync_id': f"{ts.strftime('%Y%m%d_%H%M%S')}_{source_type}_{hashlib.sha1(_json_dumps(params or {}).encode('utf-8')).hexdigest()[:8]}",
            'source_type': source_type,
            'rows': int(rows),
            'source_path': source_path,
            'params_json': _json_dumps(params or {}),
            'synced_at': ts,
            'status': status,
            'message': message,
        }]))

    def sync_company_basics(self) -> pd.DataFrame:
        basic = _safe_df(self.adapter.fetch_stock_basic())
        company_frames: list[pd.DataFrame] = []
        failed_items: list[dict[str, Any]] = []
        for exchange in ['SSE', 'SZSE', 'BSE']:
            try:
                df = _safe_df(self.adapter.fetch_stock_company(exchange))
            except Exception as exc:
                failed_items.append(_error_item(f'stock_company:{exchange}', exc))
                continue
            if not df.empty:
                company_frames.append(df)
        company = pd.concat(company_frames, ignore_index=True) if company_frames else pd.DataFrame()
        basic_path = save_raw_table(self.paths, 'stock_basic', basic, key='all')
        company_path = save_raw_table(self.paths, 'stock_company', company, key='all')

        if basic.empty:
            self._insert_manifest(
                'company_basic',
                0,
                basic_path,
                params={'company_path': company_path, 'failed_items': failed_items},
                status='partial' if failed_items else 'empty',
                message='stock_basic returned empty',
            )
            return basic

        basic = basic.copy()
        basic['symbol'] = basic['symbol'].astype(str).str.zfill(6)
        basic['list_date'] = pd.to_datetime(basic.get('list_date'), errors='coerce')
        comp = company.copy()
        if not comp.empty:
            if 'ts_code' in comp.columns:
                comp['symbol'] = comp['ts_code'].astype(str).str.split('.').str[0].str.zfill(6)
            elif 'symbol' in comp.columns:
                comp['symbol'] = comp['symbol'].astype(str).str.zfill(6)
            else:
                comp['symbol'] = pd.NA
            if 'setup_date' in comp.columns:
                comp['setup_date'] = pd.to_datetime(comp['setup_date'], errors='coerce')
            comp = comp[comp['symbol'].notna()]
        merged = basic.merge(comp.drop_duplicates('symbol'), on='symbol', how='left', suffixes=('', '_company')) if not comp.empty else basic.copy()

        def pick(name: str, fallback: str | None = None):
            if name in merged.columns:
                return merged[name]
            if fallback and fallback in merged.columns:
                return merged[fallback]
            return pd.Series([pd.NA] * len(merged))

        out = pd.DataFrame({
            'symbol': merged['symbol'],
            'ts_code': pick('ts_code'),
            'name': pick('name'),
            'area': pick('area'),
            'industry': pick('industry'),
            'market': pick('market'),
            'exchange': pick('exchange'),
            'list_date': pick('list_date'),
            'company_name': pick('com_name', 'fullname'),
            'chairman': pick('chairman'),
            'manager': pick('manager'),
            'secretary': pick('secretary'),
            'reg_capital': pd.to_numeric(pick('reg_capital'), errors='coerce'),
            'setup_date': pd.to_datetime(pick('setup_date'), errors='coerce'),
            'province': pick('province'),
            'city': pick('city'),
            'website': pick('website'),
            'email': pick('email'),
            'office': pick('office'),
            'employees': pd.to_numeric(pick('employees'), errors='coerce'),
            'main_business': pick('main_business'),
            'business_scope': pick('business_scope'),
            'updated_at': _now(),
        })
        self.repo.upsert_company_nodes(out)
        self._insert_manifest(
            'company_basic',
            len(out),
            basic_path,
            params={'company_path': company_path, 'failed_items': failed_items},
            status='partial' if failed_items else 'ok',
            message=f'success; failed_items={len(failed_items)}',
        )
        return out

    def sync_products(
        self,
        symbols: list[str],
        start_date: str | None = None,
        end_date: str | None = None,
        period: str | None = None,
        use_vip: bool = False,
    ) -> dict[str, Any]:
        product_nodes: list[pd.DataFrame] = []
        edge_count = 0
        source_rows = 0
        dimension_totals: dict[str, int] = {}
        failed_items: list[dict[str, Any]] = []
        raw_paths: list[str] = []
        normalized_symbols = [_normalize_symbol(s) for s in symbols]

        vip_raw_all = pd.DataFrame()
        if use_vip and period:
            try:
                vip_raw_all = _safe_df(self.adapter.fetch_fina_mainbz_vip(period=period))
                raw_paths.append(save_raw_table(self.paths, 'fina_mainbz_vip', vip_raw_all, key=period))
                if not normalized_symbols and not vip_raw_all.empty and 'ts_code' in vip_raw_all.columns:
                    normalized_symbols = sorted(vip_raw_all['ts_code'].astype(str).str.split('.').str[0].str.zfill(6).dropna().unique().tolist())
            except Exception as exc:
                failed_items.append(_error_item(f'fina_mainbz_vip:{period}', exc))
                vip_raw_all = pd.DataFrame()

        for symbol in normalized_symbols:
            try:
                if use_vip and period:
                    raw = vip_raw_all.copy()
                    if not raw.empty and 'ts_code' in raw.columns:
                        raw = raw[raw['ts_code'].astype(str).str.split('.').str[0].str.zfill(6) == symbol]
                    else:
                        raw = pd.DataFrame()
                else:
                    raw = _safe_df(self.adapter.fetch_fina_mainbz(symbol, start_date=start_date, end_date=end_date))
                raw_path = save_raw_table(self.paths, 'fina_mainbz', raw, key=symbol)
                raw_paths.append(raw_path)
                source_rows += int(len(raw))
            except Exception as exc:
                failed_items.append(_error_item(f'fina_mainbz:{symbol}', exc))
                self.repo.replace_company_product_edges(symbol, pd.DataFrame())
                continue

            if raw.empty:
                self.repo.replace_company_product_edges(symbol, pd.DataFrame())
                continue

            out = raw.copy()
            if 'ts_code' in out.columns:
                out['symbol'] = out['ts_code'].astype(str).str.split('.').str[0].str.zfill(6)
            else:
                out['symbol'] = symbol
            out['end_date'] = pd.to_datetime(out.get('end_date'), errors='coerce')
            out['product_name'] = _series_or_default(out, 'bz_item', '').map(_clean_mainbz_item)
            out = out[out['product_name'] != '']
            if out.empty:
                self.repo.replace_company_product_edges(symbol, pd.DataFrame())
                continue

            out['dimension_type'] = out['product_name'].map(_classify_mainbz_dimension)
            out['product_key'] = out['product_name'].str.lower().str.strip()
            dim_counts = _mainbz_dimension_counts(out['dimension_type'])
            for key, count in dim_counts.items():
                dimension_totals[key] = dimension_totals.get(key, 0) + count

            node_source = out[out['dimension_type'].isin(['product', 'segment'])]
            if not node_source.empty:
                nodes = node_source[['product_key', 'product_name', 'dimension_type']].drop_duplicates('product_key').copy()
                nodes['category'] = nodes['dimension_type'].map({'product': 'mainbz_product', 'segment': 'mainbz_segment'}).fillna('mainbz')
                nodes['updated_at'] = _now()
                product_nodes.append(nodes[['product_key', 'product_name', 'category', 'updated_at']])

            edges = pd.DataFrame({
                'edge_id': [_edge_id(r.symbol, r.product_key, r.dimension_type, r.end_date) for r in out.itertuples()],
                'symbol': out['symbol'],
                'product_key': out['product_key'],
                'product_name': out['product_name'],
                'dimension_type': out['dimension_type'],
                'end_date': out['end_date'],
                'bz_item': _series_or_default(out, 'bz_item'),
                'bz_sales': pd.to_numeric(_series_or_default(out, 'bz_sales'), errors='coerce'),
                'bz_profit': pd.to_numeric(_series_or_default(out, 'bz_profit'), errors='coerce'),
                'bz_cost': pd.to_numeric(_series_or_default(out, 'bz_cost'), errors='coerce'),
                'curr_type': _series_or_default(out, 'curr_type'),
                'update_flag': _series_or_default(out, 'update_flag'),
                'updated_at': _now(),
            }).drop_duplicates('edge_id')
            edge_count += len(edges)
            self.repo.replace_company_product_edges(symbol, edges)

        product_node_count = 0
        if product_nodes:
            nodes_df = pd.concat(product_nodes, ignore_index=True).drop_duplicates('product_key')
            product_node_count = int(len(nodes_df))
            self.repo.upsert_product_nodes(nodes_df)

        status = 'partial' if failed_items and edge_count else ('failed' if failed_items else 'ok')
        self._insert_manifest(
            'products',
            edge_count,
            ';'.join(raw_paths[:20]),
            params={
                'symbols': normalized_symbols,
                'start_date': start_date,
                'end_date': end_date,
                'period': period,
                'use_vip': use_vip,
                'dimension_counts': dimension_totals,
                'failed_items': failed_items,
                'raw_path_count': len(raw_paths),
            },
            status=status,
            message=f'product_edges={edge_count}; dimension_counts={dimension_totals}; failed_items={len(failed_items)}',
        )
        return {
            'symbols': len(normalized_symbols),
            'product_nodes': product_node_count,
            'product_edges': int(edge_count),
            'dimension_counts': dimension_totals,
            'source_rows': int(source_rows),
            'failed': len(failed_items),
            'failed_items': failed_items,
        }

    def sync_industries(self, src: str = 'SW2021', symbols: list[str] | None = None, is_new: str | None = 'Y') -> dict[str, Any]:
        failed_items: list[dict[str, Any]] = []
        try:
            classify = _safe_df(self.adapter.fetch_index_classify(src=src))
        except Exception as exc:
            failed_items.append(_error_item(f'index_classify:{src}', exc))
            classify = pd.DataFrame()
        classify_path = save_raw_table(self.paths, 'index_classify', classify, key=src)

        if classify.empty:
            self._insert_manifest(
                'industries',
                0,
                classify_path,
                params={'src': src, 'symbols': symbols, 'is_new': is_new, 'failed_items': failed_items},
                status='failed' if failed_items else 'empty',
                message='index_classify empty',
            )
            return {'status': 'failed' if failed_items else 'success', 'write_mode': 'preserve', 'industry_nodes': 0, 'hierarchy_edges': 0, 'industry_edges': 0, 'source_rows': 0, 'failed': len(failed_items), 'failed_items': failed_items}

        classify = classify.copy()
        if 'index_code' not in classify.columns:
            raise ValueError('index_classify result missing required column: index_code')
        classify['updated_at'] = _now()
        classify['industry_code'] = classify['index_code'].astype(str)
        classify['industry_name'] = _series_or_default(classify, 'industry_name', '').astype(str)
        classify['level'] = _series_or_default(classify, 'level', '').astype(str)
        classify['parent_code'] = _series_or_default(classify, 'parent_code')
        classify['src'] = src
        self.repo.upsert_industry_nodes(classify[['industry_code', 'industry_name', 'level', 'parent_code', 'src', 'updated_at']].drop_duplicates('industry_code'))

        hier = classify[classify['parent_code'].notna()].copy()
        hier_df = pd.DataFrame({
            'edge_id': [_edge_id(r.parent_code, r.industry_code, src) for r in hier.itertuples()],
            'parent_code': hier['parent_code'],
            'child_code': hier['industry_code'],
            'src': src,
            'updated_at': _now(),
        }) if not hier.empty else pd.DataFrame(columns=['edge_id', 'parent_code', 'child_code', 'src', 'updated_at'])
        self.repo.replace_industry_hierarchy_edges(hier_df)

        normalized_symbols = [_normalize_symbol(s) for s in symbols] if symbols else None
        member_frames: list[pd.DataFrame] = []
        if normalized_symbols:
            for sym in normalized_symbols:
                try:
                    df = _safe_df(self.adapter.fetch_index_member_all(ts_code=sym, is_new=is_new))
                except Exception as exc:
                    failed_items.append(_error_item(f'index_member_all:ts_code:{sym}', exc))
                    continue
                if not df.empty:
                    member_frames.append(df)
        else:
            for code in classify['industry_code'].dropna().astype(str).tolist():
                try:
                    df = _safe_df(self.adapter.fetch_index_member_all(index_code=code, is_new=is_new))
                except Exception as exc:
                    failed_items.append(_error_item(f'index_member_all:index_code:{code}', exc))
                    continue
                if not df.empty:
                    member_frames.append(df)

        members = pd.concat(member_frames, ignore_index=True) if member_frames else pd.DataFrame()
        member_path = save_raw_table(self.paths, 'index_member_all', members, key=src)
        if members.empty:
            self.repo.replace_company_industry_edges(normalized_symbols, pd.DataFrame())
            self._insert_manifest(
                'industries',
                0,
                member_path,
                params={'classify_path': classify_path, 'src': src, 'symbols': normalized_symbols, 'is_new': is_new, 'failed_items': failed_items},
                status='partial' if failed_items else 'empty',
                message=f'industry members empty; failed_items={len(failed_items)}',
            )
            return {'status': 'failed' if failed_items else 'success', 'write_mode': 'preserve', 'industry_nodes': int(len(classify)), 'hierarchy_edges': int(len(hier_df)), 'industry_edges': 0, 'source_rows': 0, 'failed': len(failed_items), 'failed_items': failed_items}

        members = _prepare_index_member_all_edges(members, classify)
        members['in_date'] = pd.to_datetime(members.get('in_date'), errors='coerce')
        members['out_date'] = pd.to_datetime(members.get('out_date'), errors='coerce')
        edges = pd.DataFrame({
            'edge_id': [_edge_id(r.symbol, r.industry_code, r.in_date, r.out_date) for r in members.itertuples()],
            'symbol': members['symbol'],
            'industry_code': members['industry_code'],
            'industry_name': members['industry_name'],
            'in_date': members['in_date'],
            'out_date': members['out_date'],
            'is_new': _series_or_default(members, 'is_new'),
            'updated_at': _now(),
        }).drop_duplicates('edge_id')
        # A missing industry partition may contain relations for the same
        # stocks returned by a successful partition. Only merge until every
        # requested partition has completed; partial data is not a snapshot.
        if failed_items:
            self.repo.upsert_company_industry_edges(edges)
        else:
            self.repo.replace_company_industry_edges(normalized_symbols, edges)

        status = 'partial' if failed_items and len(edges) else ('failed' if failed_items else 'ok')
        self._insert_manifest(
            'industries',
            len(edges),
            member_path,
            params={'classify_path': classify_path, 'src': src, 'symbols': normalized_symbols, 'is_new': is_new, 'failed_items': failed_items},
            status=status,
            message=f'industry_edges={len(edges)}; failed_items={len(failed_items)}',
        )
        return {
            'status': 'partial' if failed_items else 'success',
            'write_mode': 'merge' if failed_items else 'replace',
            'industry_nodes': int(len(classify)),
            'hierarchy_edges': int(len(hier_df)),
            'industry_edges': int(len(edges)),
            'source_rows': int(len(members)),
            'failed': len(failed_items),
            'failed_items': failed_items,
        }

    def sync_themes(self, provider: str = 'ths', symbols: list[str] | None = None) -> dict[str, Any]:
        provider = provider.lower()
        failed_items: list[dict[str, Any]] = []
        if provider == 'ths':
            try:
                idx = _safe_df(self.adapter.fetch_ths_index())
            except Exception as exc:
                failed_items.append(_error_item('ths_index:all', exc))
                idx = pd.DataFrame()
            table_prefix = 'ths'
            member_fetch = self.adapter.fetch_ths_member
            theme_symbol_col = 'ts_code'
            member_symbol_col = 'code'
        elif provider == 'dc':
            try:
                idx = _safe_df(self.adapter.fetch_dc_index())
            except Exception as exc:
                failed_items.append(_error_item('dc_index:all', exc))
                idx = pd.DataFrame()
            table_prefix = 'dc'
            member_fetch = self.adapter.fetch_dc_member
            theme_symbol_col = 'ts_code'
            member_symbol_col = 'con_code'
        else:
            raise ValueError('provider must be ths or dc')

        idx_path = save_raw_table(self.paths, f'{table_prefix}_index', idx, key='all')
        if idx.empty:
            self._insert_manifest(
                'themes',
                0,
                idx_path,
                params={'provider': provider, 'symbols': symbols, 'failed_items': failed_items},
                status='failed' if failed_items else 'empty',
                message=f'{provider} index empty',
            )
            return {'status': 'failed' if failed_items else 'success', 'write_mode': 'preserve', 'theme_nodes': 0, 'theme_edges': 0, 'source_rows': 0, 'failed': len(failed_items), 'failed_items': failed_items}
        if theme_symbol_col not in idx.columns:
            raise ValueError(f'{provider}_index result missing required column: {theme_symbol_col}')
        if 'name' not in idx.columns:
            raise ValueError(f'{provider}_index result missing required column: name')

        idx = idx.copy()
        idx['theme_code'] = idx[theme_symbol_col].astype(str)
        idx['theme_name'] = idx['name'].astype(str)
        idx['theme_type'] = [_classify_theme_type(name, code, provider) for name, code in zip(idx['theme_name'], idx['theme_code'])]
        idx['src'] = provider
        idx['updated_at'] = _now()
        self.repo.upsert_theme_nodes(idx[['theme_code', 'theme_name', 'theme_type', 'src', 'updated_at']].drop_duplicates('theme_code'))

        normalized_symbols = [_normalize_symbol(s) for s in symbols] if symbols else None
        member_frames: list[pd.DataFrame] = []
        if normalized_symbols:
            for sym in normalized_symbols:
                try:
                    df = _safe_df(member_fetch(con_code=sym))
                except Exception as exc:
                    failed_items.append(_error_item(f'{provider}_member:con_code:{sym}', exc))
                    continue
                if not df.empty:
                    member_frames.append(df)
        else:
            for code in idx['theme_code'].dropna().astype(str).tolist():
                try:
                    df = _safe_df(member_fetch(ts_code=code))
                except Exception as exc:
                    failed_items.append(_error_item(f'{provider}_member:ts_code:{code}', exc))
                    continue
                if not df.empty:
                    member_frames.append(df)

        members = pd.concat(member_frames, ignore_index=True) if member_frames else pd.DataFrame()
        member_path = save_raw_table(self.paths, f'{table_prefix}_member', members, key='all' if not normalized_symbols else '_'.join(normalized_symbols[:10]))
        if members.empty:
            self.repo.replace_company_theme_edges(normalized_symbols, provider, pd.DataFrame())
            self._insert_manifest(
                'themes',
                0,
                member_path,
                params={'idx_path': idx_path, 'provider': provider, 'symbols': normalized_symbols, 'failed_items': failed_items},
                status='partial' if failed_items else 'empty',
                message=f'{provider} members empty; failed_items={len(failed_items)}',
            )
            return {'status': 'failed' if failed_items else 'success', 'write_mode': 'preserve', 'theme_nodes': int(len(idx)), 'theme_edges': 0, 'source_rows': 0, 'failed': len(failed_items), 'failed_items': failed_items}

        members = members.copy()
        if member_symbol_col not in members.columns:
            # Some Tushare payloads have con_code where older ths_member examples use code.
            fallback_cols = [c for c in ['con_code', 'code'] if c in members.columns]
            if not fallback_cols:
                raise ValueError(f'{provider}_member result missing stock symbol column: expected {member_symbol_col}/con_code/code')
            member_symbol_col = fallback_cols[0]
        if 'ts_code' not in members.columns:
            raise ValueError(f'{provider}_member result missing required column: ts_code')

        if member_symbol_col == 'code':
            members['symbol'] = members[member_symbol_col].astype(str).str.split('.').str[0].str.zfill(6)
        else:
            members['symbol'] = members[member_symbol_col].astype(str).str.split('.').str[0].str.zfill(6)
        members['theme_code'] = members['ts_code'].astype(str)
        members = members.merge(idx[['theme_code', 'theme_name', 'theme_type']].drop_duplicates(), on='theme_code', how='left')
        members['theme_type'] = members['theme_type'].fillna('concept')
        members['in_date'] = pd.to_datetime(members.get('in_date'), errors='coerce')
        members['out_date'] = pd.to_datetime(members.get('out_date'), errors='coerce')
        edges = pd.DataFrame({
            'edge_id': [_edge_id(r.symbol, r.theme_code, provider, r.in_date, r.out_date) for r in members.itertuples()],
            'symbol': members['symbol'],
            'theme_code': members['theme_code'],
            'theme_name': members['theme_name'],
            'theme_type': members['theme_type'],
            'in_date': members['in_date'],
            'out_date': members['out_date'],
            'is_new': _series_or_default(members, 'is_new'),
            'src': provider,
            'updated_at': _now(),
        }).drop_duplicates('edge_id')
        # Membership requests overlap stocks across theme partitions. A
        # successful partition cannot authorize removal of a failed one's
        # relations, so partial refreshes use merge-only persistence.
        if failed_items:
            self.repo.upsert_company_theme_edges(edges)
        else:
            self.repo.replace_company_theme_edges(normalized_symbols, provider, edges)

        status = 'partial' if failed_items and len(edges) else ('failed' if failed_items else 'ok')
        self._insert_manifest(
            'themes',
            len(edges),
            member_path,
            params={'idx_path': idx_path, 'provider': provider, 'symbols': normalized_symbols, 'failed_items': failed_items},
            status=status,
            message=f'{provider} theme_edges={len(edges)}; failed_items={len(failed_items)}',
        )
        return {
            'status': 'partial' if failed_items else 'success',
            'write_mode': 'merge' if failed_items else 'replace',
            'theme_nodes': int(len(idx)),
            'theme_edges': int(len(edges)),
            'source_rows': int(len(members)),
            'theme_type_counts': _theme_type_counts(edges['theme_type']) if 'theme_type' in edges.columns else {},
            'failed': len(failed_items),
            'failed_items': failed_items,
        }

    def sync_announcements(
        self,
        symbols: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        ann_date: str | None = None,
        provider: str = 'cninfo',
        download_pdf: bool = False,
        overwrite_pdf: bool = False,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> pd.DataFrame:
        """Sync announcement index into company_doc_manifest.

        provider='cninfo' is the default free channel. provider='tushare'
        keeps the previous paid anns_d channel for users who have independent
        Tushare announcement permission.
        """
        provider = (provider or 'cninfo').lower()
        failed_items: list[dict[str, Any]] = []
        normalized_symbols = [_normalize_symbol(s) for s in symbols] if symbols else None

        try:
            if provider == 'cninfo':
                raw = _safe_df(self.cninfo_adapter.fetch_announcements(
                    symbols=normalized_symbols,
                    start_date=start_date,
                    end_date=end_date,
                    ann_date=ann_date,
                    progress_callback=progress_callback,
                ))
                source_type = 'cninfo'
                raw_table = 'cninfo_anns'
            elif provider in {'tushare', 'anns_d'}:
                raw = _safe_df(self.adapter.fetch_anns_d(
                    symbols=normalized_symbols,
                    start_date=start_date,
                    end_date=end_date,
                    ann_date=ann_date,
                ))
                source_type = 'tushare_anns_d'
                raw_table = 'anns_d'
            else:
                raise ValueError('announcement provider must be cninfo or tushare')
        except Exception as exc:
            failed_items.append(_error_item(f'announcements:{provider}', exc))
            raw = pd.DataFrame()
            source_type = provider
            raw_table = f'{provider}_anns'

        symbol_key = 'all'
        if normalized_symbols:
            symbol_key = normalized_symbols[0] if len(normalized_symbols) == 1 else f'multi_{len(normalized_symbols)}'
        date_key = ann_date or (f'{start_date}_{end_date}' if start_date or end_date else 'all')
        raw_path = save_raw_table(self.paths, raw_table, raw, key=f'{symbol_key}_{date_key}') if not raw.empty else ''
        if raw.empty:
            hint = ''
            if provider in {'tushare', 'anns_d'} and not failed_items:
                hint = '; Tushare anns_d may require independent announcement permission'
            message = failed_items[0]['error'] if failed_items else f'范围内没有公告：{provider}{hint}'
            raw.attrs['collection_outcome'] = {
                'status': 'failed' if failed_items else 'empty', 'message': message,
                'rows': 0, 'pdf_status_counts': {},
            }
            self._insert_manifest(
                'announcements',
                0,
                raw_path,
                params={
                    'provider': provider,
                    'symbols': normalized_symbols,
                    'start_date': start_date,
                    'end_date': end_date,
                    'ann_date': ann_date,
                    'failed_items': failed_items,
                },
                status='failed' if failed_items else 'empty',
                message=message,
            )
            return raw

        rows = []
        for _, r in raw.iterrows():
            payload = r.to_dict()
            symbol = payload.get('symbol') or _symbol_from_ts_code(payload.get('ts_code'))
            symbol = _normalize_symbol(symbol) if symbol else None
            payload['symbol'] = symbol
            payload['source_type'] = payload.get('source_type') or source_type
            raw_doc_path, md_path = write_announcement_doc(self.paths, payload)
            title = str(payload.get('title') or payload.get('announcementTitle') or '')
            url = str(payload.get('url') or '')
            ann_dt = pd.to_datetime(payload.get('ann_date') or payload.get('rec_time') or payload.get('announcementTime'), errors='coerce')
            doc_id = Path(raw_doc_path).stem
            pdf_info = {'pdf_path': '', 'pdf_status': 'not_requested', 'pdf_size': 0, 'pdf_error': ''}
            if not download_pdf:
                # An index refresh must not erase the reference to an already
                # downloaded local PDF or pretend a missing file still exists.
                with database_lock(self.paths.duckdb_path):
                    existing = self.repo.conn.execute(
                        'SELECT pdf_path,pdf_status,pdf_size FROM company_doc_manifest WHERE doc_id=?', [doc_id],
                    ).fetchone()
                if existing and existing[0]:
                    pdf_path = Path(existing[0])
                    exists = pdf_path.is_file()
                    pdf_info = {'pdf_path': str(pdf_path), 'pdf_status': existing[1] if exists else 'missing_file',
                                'pdf_size': pdf_path.stat().st_size if exists else 0, 'pdf_error': ''}
            if download_pdf:
                if progress_callback:
                    try:
                        progress_callback({'stage': 'download_pdf', 'provider': provider, 'symbol': symbol, 'doc_id': doc_id, 'title': title})
                    except Exception:
                        pass
                pdf_info = download_announcement_pdf(self.paths, payload, doc_id=doc_id, overwrite=overwrite_pdf)
            rows.append({
                'doc_id': doc_id,
                'symbol': symbol,
                'ann_date': ann_dt,
                'title': title,
                'url': url,
                'raw_path': raw_doc_path,
                'normalized_path': md_path,
                'source_type': payload.get('source_type') or source_type,
                'content_hash': hashlib.sha1(f'{source_type}|{symbol}|{title}|{url}'.encode('utf-8')).hexdigest()[:24],
                'pdf_path': pdf_info.get('pdf_path', ''),
                'pdf_status': pdf_info.get('pdf_status', 'not_requested'),
                'pdf_size': int(pdf_info.get('pdf_size') or 0),
                'updated_at': _now(),
            })
        df = pd.DataFrame(rows)
        self.repo.upsert_doc_manifests(df)
        pdf_counts = df['pdf_status'].value_counts(dropna=False).to_dict() if 'pdf_status' in df.columns else {}
        pdf_failed = sum(int(n) for status, n in pdf_counts.items()
                         if download_pdf and status not in {'exists', 'downloaded'})
        message = (f'公告索引入库 {len(df)} 条，{pdf_failed} 份 PDF 未下载成功'
                   if pdf_failed else f'公告索引入库 {len(df)} 条')
        df.attrs['collection_outcome'] = {'status': 'partial' if pdf_failed else 'success', 'message': message,
                                          'rows': len(df), 'pdf_status_counts': pdf_counts}
        self._insert_manifest(
            'announcements',
            len(df),
            raw_path,
            params={
                'provider': provider,
                'symbols': normalized_symbols,
                'start_date': start_date,
                'end_date': end_date,
                'ann_date': ann_date,
                'download_pdf': download_pdf,
                'overwrite_pdf': overwrite_pdf,
                'pdf_status_counts': pdf_counts,
            },
            status='partial' if pdf_failed else 'ok',
            message=message,
        )
        return df

    def get_company_profile(self, symbol: str) -> dict[str, Any]:
        return self.repo.get_company_profile(symbol)

    def find_companies_by_theme(self, theme_code: str | None = None, theme_name: str | None = None, theme_type: str | None = None, limit: int = 100) -> pd.DataFrame:
        return self.repo.find_companies_by_theme(theme_code=theme_code, theme_name=theme_name, theme_type=theme_type, limit=limit)

    def export_schema(self) -> None:
        self.repo.export_catalog(self.paths.schema_dir)
