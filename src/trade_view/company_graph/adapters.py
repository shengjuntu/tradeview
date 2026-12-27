from __future__ import annotations

from typing import Any, Callable, Protocol

import pandas as pd
from trade_view.common.symbols import normalize_ts_code


class CompanyGraphDataAdapter(Protocol):
    def fetch_stock_basic(self) -> pd.DataFrame: ...
    def fetch_stock_company(self, exchange: str) -> pd.DataFrame: ...
    def fetch_fina_mainbz(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_fina_mainbz_vip(self, period: str) -> pd.DataFrame: ...
    def fetch_index_classify(self, src: str = 'SW2021') -> pd.DataFrame: ...
    def fetch_index_member_all(self, ts_code: str | None = None, index_code: str | None = None, is_new: str | None = None) -> pd.DataFrame: ...
    def fetch_ths_index(self) -> pd.DataFrame: ...
    def fetch_ths_member(self, ts_code: str | None = None, con_code: str | None = None) -> pd.DataFrame: ...
    def fetch_dc_index(self) -> pd.DataFrame: ...
    def fetch_dc_member(self, ts_code: str | None = None, con_code: str | None = None) -> pd.DataFrame: ...
    def fetch_anns_d(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None, ann_date: str | None = None) -> pd.DataFrame: ...


class CninfoAnnouncementAdapter:
    """Free announcement-index adapter for cninfo.com.cn.

    The adapter queries the public announcement search endpoint used by the
    CNINFO web UI and normalizes results into the same columns used by the
    company graph document manifest. It syncs announcement metadata and PDF
    URLs only; downloading PDFs and parsing text should be a separate opt-in
    workflow.
    """

    QUERY_URL = 'https://www.cninfo.com.cn/new/hisAnnouncement/query'
    STATIC_BASE = 'https://static.cninfo.com.cn/'
    STOCK_JSON_URLS = (
        'https://www.cninfo.com.cn/new/data/szse_stock.json',
        'https://www.cninfo.com.cn/new/data/sse_stock.json',
        'https://www.cninfo.com.cn/new/data/bj_stock.json',
    )

    def __init__(self, timeout: float = 15.0, request_interval: float = 0.6, max_pages: int = 200) -> None:
        import requests

        self.timeout = timeout
        self.request_interval = request_interval
        self.max_pages = max_pages
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122 Safari/537.36',
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'Origin': 'https://www.cninfo.com.cn',
            'Referer': 'https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search',
            'X-Requested-With': 'XMLHttpRequest',
        })
        self._stock_meta: dict[str, dict[str, Any]] | None = None

    def fetch_announcements(
        self,
        symbols: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        ann_date: str | None = None,
        page_size: int = 30,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> pd.DataFrame:
        symbols = [self._normalize_symbol(s) for s in (symbols or []) if str(s).strip()]
        if ann_date:
            start_date = end_date = ann_date
        se_date = self._format_se_date(start_date, end_date)
        frames: list[pd.DataFrame] = []
        if symbols:
            for symbol in symbols:
                frames.append(self._fetch_one_symbol(symbol, se_date=se_date, page_size=page_size, progress_callback=progress_callback))
        else:
            frames.append(self._fetch_pages(stock='', searchkey='', se_date=se_date, page_size=page_size, symbol_hint=None, progress_callback=progress_callback))
        frames = [f for f in frames if isinstance(f, pd.DataFrame) and not f.empty]
        if not frames:
            return pd.DataFrame()
        out = pd.concat(frames, ignore_index=True).drop_duplicates(subset=['doc_key']).reset_index(drop=True)
        return out.drop(columns=['doc_key'], errors='ignore')

    def _fetch_one_symbol(self, symbol: str, se_date: str, page_size: int, progress_callback: Callable[[dict[str, Any]], None] | None = None) -> pd.DataFrame:
        meta = self._get_stock_meta().get(symbol, {})
        org_id = str(meta.get('orgId') or meta.get('org_id') or '').strip()
        stock = f'{symbol},{org_id}' if org_id else symbol
        name = str(meta.get('zwjc') or meta.get('secName') or meta.get('name') or '')
        df = self._fetch_pages(stock=stock, searchkey='', se_date=se_date, page_size=page_size, symbol_hint=symbol, progress_callback=progress_callback)
        if df.empty and not org_id:
            df = self._fetch_pages(stock='', searchkey=symbol, se_date=se_date, page_size=page_size, symbol_hint=symbol, progress_callback=progress_callback)
        if not df.empty and name and 'name' in df.columns:
            df['name'] = df['name'].replace('', pd.NA).fillna(name)
        return df

    def _fetch_pages(self, stock: str, searchkey: str, se_date: str, page_size: int, symbol_hint: str | None, progress_callback: Callable[[dict[str, Any]], None] | None = None) -> pd.DataFrame:
        import time

        rows: list[dict[str, Any]] = []
        for page in range(1, self.max_pages + 1):
            payload = {
                'pageNum': str(page),
                'pageSize': str(page_size),
                'tabName': 'fulltext',
                'column': 'szse',
                'stock': stock,
                'searchkey': searchkey,
                'secid': '',
                'plate': '',
                'category': '',
                'trade': '',
                'seDate': se_date,
                'sortName': '',
                'sortType': '',
                'isHLtitle': 'true',
            }
            resp = self.session.post(self.QUERY_URL, data=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or 'announcements' not in data:
                raise ValueError('巨潮返回了无法识别的公告页')
            anns = data['announcements'] or []
            if not isinstance(anns, list):
                raise ValueError('巨潮公告列表格式异常')
            for item in anns:
                row = self._normalize_item(item, symbol_hint=symbol_hint if stock else None)
                if row and (not symbol_hint or row['symbol'] == symbol_hint):
                    first, last = se_date.split('~')
                    day = row['ann_date']
                    if pd.isna(day) or not (first <= day.strftime('%Y-%m-%d') <= last):
                        raise ValueError('巨潮公告日期缺失或超出请求范围')
                    rows.append(row)
            if progress_callback:
                try:
                    progress_callback({
                        'stage': 'query',
                        'provider': 'cninfo',
                        'symbol': symbol_hint or searchkey or stock or 'all',
                        'page': page,
                        'page_rows': len(anns),
                        'total_rows': len(rows),
                        'has_more': bool(data.get('hasMore')),
                    })
                except Exception:
                    pass
            if not data.get('hasMore'):
                break
            if not anns or page >= self.max_pages:
                raise ValueError('巨潮仍有后续公告页，本次范围未采完，请缩短日期范围')
            if self.request_interval > 0:
                time.sleep(self.request_interval)
        return pd.DataFrame(rows) if rows else pd.DataFrame()

    def _normalize_item(self, item: dict[str, Any], symbol_hint: str | None = None) -> dict[str, Any] | None:
        sec_code = str(item.get('secCode') or item.get('code') or symbol_hint or '').strip()
        symbol = self._normalize_symbol(sec_code) if sec_code else (self._normalize_symbol(symbol_hint) if symbol_hint else '')
        if not symbol:
            return None
        title = self._strip_tags(str(item.get('announcementTitle') or item.get('title') or '')).strip()
        adjunct_url = str(item.get('adjunctUrl') or item.get('url') or '').strip()
        url = adjunct_url
        if adjunct_url and not adjunct_url.startswith(('http://', 'https://')):
            url = self.STATIC_BASE + adjunct_url.lstrip('/')
        ann_date = self._parse_announcement_time(item.get('announcementTime') or item.get('annDate') or item.get('ann_date'))
        ts_code = self._to_ts_code(symbol)
        doc_key = '|'.join([symbol, str(ann_date), title, url])
        return {
            'ts_code': ts_code,
            'symbol': symbol,
            'name': str(item.get('secName') or item.get('sec_name') or ''),
            'ann_date': ann_date,
            'title': title,
            'url': url,
            'adjunct_url': adjunct_url,
            'adjunct_size': item.get('adjunctSize'),
            'announcement_id': item.get('announcementId') or item.get('id'),
            'announcement_type': item.get('announcementTypeName') or item.get('announcementType'),
            'category': item.get('category'),
            'source_type': 'cninfo',
            'doc_key': doc_key,
        }

    def _get_stock_meta(self) -> dict[str, dict[str, Any]]:
        if self._stock_meta is not None:
            return self._stock_meta
        meta: dict[str, dict[str, Any]] = {}
        for url in self.STOCK_JSON_URLS:
            try:
                resp = self.session.get(url, timeout=self.timeout)
                if resp.status_code != 200:
                    continue
                data = resp.json()
            except Exception:
                continue
            items = data.get('stockList') if isinstance(data, dict) else data
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = str(item.get('code') or item.get('secCode') or '').strip()
                if code:
                    meta[self._normalize_symbol(code)] = item
        self._stock_meta = meta
        return meta

    @staticmethod
    def _format_se_date(start_date: str | None, end_date: str | None) -> str:
        def fmt(x: str | None) -> str:
            if not x:
                return ''
            s = str(x).strip()
            if len(s) == 8 and s.isdigit():
                return f'{s[:4]}-{s[4:6]}-{s[6:8]}'
            return s
        start = fmt(start_date) or '1990-01-01'
        end = fmt(end_date) or pd.Timestamp.today().strftime('%Y-%m-%d')
        return f'{start}~{end}'

    @staticmethod
    def _parse_announcement_time(value: Any) -> pd.Timestamp | pd.NaT:
        if value is None or value == '':
            return pd.NaT
        try:
            if isinstance(value, (int, float)) or str(value).isdigit():
                number = int(value)
                if len(str(number)) == 8:
                    return pd.to_datetime(str(number), format='%Y%m%d', errors='coerce')
                return pd.to_datetime(number, unit='ms', utc=True, errors='coerce').tz_convert('Asia/Shanghai').tz_localize(None)
        except Exception:
            pass
        return pd.to_datetime(value, errors='coerce')

    @staticmethod
    def _strip_tags(text: str) -> str:
        import re
        return re.sub(r'<[^>]+>', '', text or '').replace('&nbsp;', ' ')

    @staticmethod
    def _normalize_symbol(symbol: Any) -> str:
        text = str(symbol or '').strip().split('.')[0]
        digits = ''.join(ch for ch in text if ch.isdigit())
        return digits[-6:].zfill(6) if digits else ''

    @staticmethod
    def _to_ts_code(symbol: str) -> str:
        return normalize_ts_code(symbol)

class TushareCompanyGraphAdapter:
    def __init__(self, token: str | None = None) -> None:
        import os
        import tushare as ts
        token = token or os.environ.get('TUSHARE_TOKEN')
        if not token:
            raise ValueError('Tushare token is required. Set TUSHARE_TOKEN or pass token.')
        self.pro = ts.pro_api(token)

    def fetch_stock_basic(self) -> pd.DataFrame:
        return self.pro.stock_basic(exchange='', list_status='L', fields='ts_code,symbol,name,area,industry,market,exchange,list_date,act_name,act_ent_type')

    def fetch_stock_company(self, exchange: str) -> pd.DataFrame:
        return self.pro.stock_company(exchange=exchange)

    def fetch_fina_mainbz(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self.pro.fina_mainbz(ts_code=self._to_ts_code(symbol), start_date=start_date, end_date=end_date)

    def fetch_fina_mainbz_vip(self, period: str) -> pd.DataFrame:
        return self.pro.fina_mainbz_vip(period=period)

    def fetch_index_classify(self, src: str = 'SW2021') -> pd.DataFrame:
        return self.pro.index_classify(src=src)

    def fetch_index_member_all(self, ts_code: str | None = None, index_code: str | None = None, is_new: str | None = None) -> pd.DataFrame:
        kwargs = {}
        if ts_code:
            kwargs['ts_code'] = self._to_ts_code(ts_code)
        if index_code:
            kwargs['index_code'] = index_code
        if is_new is not None:
            kwargs['is_new'] = is_new
        return self.pro.index_member_all(**kwargs)

    def fetch_ths_index(self) -> pd.DataFrame:
        return self.pro.ths_index()

    def fetch_ths_member(self, ts_code: str | None = None, con_code: str | None = None) -> pd.DataFrame:
        kwargs = {}
        if ts_code:
            kwargs['ts_code'] = ts_code
        if con_code:
            kwargs['con_code'] = self._to_ts_code(con_code)
        return self.pro.ths_member(**kwargs)

    def fetch_dc_index(self) -> pd.DataFrame:
        return self.pro.dc_index()

    def fetch_dc_member(self, ts_code: str | None = None, con_code: str | None = None) -> pd.DataFrame:
        kwargs = {}
        if ts_code:
            kwargs['ts_code'] = ts_code
        if con_code:
            kwargs['con_code'] = self._to_ts_code(con_code)
        return self.pro.dc_member(**kwargs)

    def fetch_anns_d(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None, ann_date: str | None = None) -> pd.DataFrame:
        """Use a stock-scoped request when symbols are supplied."""
        symbol_codes = [self._to_ts_code(s) for s in (symbols or []) if str(s).strip()]
        symbol_set = set(symbol_codes)
        if symbol_codes:
            frames = [self._anns_d_once(ts_code=code, start_date=start_date, end_date=end_date, ann_date=ann_date)
                      for code in symbol_codes]
            return pd.concat(frames, ignore_index=True).drop_duplicates().reset_index(drop=True)

        if ann_date:
            df = self._anns_d_once(ann_date=ann_date)
            return self._filter_anns_symbols(df, symbol_set)

        if start_date and end_date:
            frames = []
            for day in self._iter_yyyymmdd(start_date, end_date):
                df = self._anns_d_once(ann_date=day)
                df = self._filter_anns_symbols(df, symbol_set)
                if df is not None and not df.empty:
                    frames.append(df)
            if frames:
                return pd.concat(frames, ignore_index=True).drop_duplicates().reset_index(drop=True)
            return pd.DataFrame()

        df = self._anns_d_once(start_date=start_date, end_date=end_date)
        return self._filter_anns_symbols(df, symbol_set)

    def _anns_d_once(self, **kwargs: Any) -> pd.DataFrame:
        kwargs = {k: v for k, v in kwargs.items() if v not in (None, '')}
        frame = self.pro.anns_d(**kwargs)
        if not isinstance(frame, pd.DataFrame):
            raise ValueError('Tushare 公告响应格式异常')
        if len(frame) >= 2000:
            raise ValueError('Tushare 公告达到单次 2000 条限制，请缩短范围重试')
        if not frame.empty:
            if 'ann_date' not in frame or 'ts_code' not in frame:
                raise ValueError('Tushare 公告缺少日期或股票代码')
            if kwargs.get('ts_code') and not frame['ts_code'].eq(kwargs['ts_code']).all():
                raise ValueError('Tushare 公告包含请求范围以外的股票')
            dates = frame['ann_date'].astype(str)
            first = kwargs.get('ann_date') or kwargs.get('start_date')
            last = kwargs.get('ann_date') or kwargs.get('end_date')
            if (first and (dates < str(first).replace('-', '')).any()) or (last and (dates > str(last).replace('-', '')).any()):
                raise ValueError('Tushare 公告包含请求范围以外的日期')
        return frame

    @staticmethod
    def _filter_anns_symbols(df: pd.DataFrame | None, symbol_set: set[str]) -> pd.DataFrame:
        if df is None:
            return pd.DataFrame()
        if df.empty or not symbol_set:
            return df if isinstance(df, pd.DataFrame) else pd.DataFrame()
        if 'ts_code' not in df.columns:
            return pd.DataFrame()
        return df[df['ts_code'].astype(str).isin(symbol_set)].copy()

    @staticmethod
    def _iter_yyyymmdd(start_date: str, end_date: str):
        start = pd.to_datetime(str(start_date), format='%Y%m%d', errors='coerce')
        end = pd.to_datetime(str(end_date), format='%Y%m%d', errors='coerce')
        if pd.isna(start) or pd.isna(end):
            return
        if start > end:
            start, end = end, start
        for day in pd.date_range(start, end, freq='D'):
            yield day.strftime('%Y%m%d')

    @staticmethod
    def _to_ts_code(symbol: str) -> str:
        return normalize_ts_code(symbol)
