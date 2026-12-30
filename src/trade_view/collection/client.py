from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime
from typing import Any

import pandas as pd

from .catalog import get_dataset
from trade_view.common.symbols import normalize_ts_code


class CollectionError(RuntimeError):
    """A sanitized upstream error safe to put in a manifest or API response."""


def normalize_date(value: Any) -> str:
    text = str(value).strip()
    fmt = '%Y-%m-%d' if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text) else '%Y%m%d'
    if not re.fullmatch(r'\d{8}|\d{4}-\d{2}-\d{2}', text):
        raise ValueError('Dates must be YYYYMMDD or YYYY-MM-DD')
    try:
        return datetime.strptime(text, fmt).strftime('%Y%m%d')
    except ValueError:
        raise ValueError('Invalid calendar date') from None


def normalize_code(value: Any) -> str:
    text = str(value).strip().upper()
    if not re.fullmatch(r'\d{6}(\.(SH|SZ|BJ))?', text):
        raise ValueError('ts_code must be a six-digit A-share code, optionally suffixed .SH/.SZ/.BJ')
    return normalize_ts_code(text)


def validate_params(dataset: str, params: dict[str, Any]) -> dict[str, str]:
    spec = get_dataset(dataset)
    unknown = set(params) - set(spec.params)
    if unknown:
        raise ValueError('Unsupported parameters: ' + ', '.join(sorted(unknown)))
    result = {}
    for key, value in params.items():
        if value is None or value == '':
            continue
        if not isinstance(value, (str, int)):
            raise ValueError(f'{key} must be a string')
        if key in {'trade_date', 'start_date', 'end_date'}:
            result[key] = normalize_date(value)
        elif key == 'ts_code':
            # Bounded single-symbol partitions avoid silently truncated multi-code ranges.
            result[key] = str(value).upper() if dataset == 'limit_cpt_list' and re.fullmatch(r'\d{6}\.TI', str(value).upper()) else normalize_code(value)
        elif key == 'exchange':
            result[key] = str(value).upper()
            if result[key] not in {'SSE', 'SZSE', 'BSE'}:
                raise ValueError('exchange must be SSE, SZSE or BSE')
        elif key == 'list_status':
            result[key] = str(value).upper()
            if result[key] not in {'L', 'D', 'P', 'G', 'UN'}:
                raise ValueError('list_status must be L, D, P, G or UN')
        elif key == 'is_open':
            if str(value) not in {'0', '1'}:
                raise ValueError('is_open must be 0 or 1')
            result[key] = str(value)
        elif key == 'limit_type':
            allowed = {'U', 'D', 'Z'} if dataset == 'limit_list_d' else {'涨停池', '连板池', '连扳池', '炸板池', '跌停池', '冲刺涨停'}
            if str(value) not in allowed:
                raise ValueError('Unsupported limit_type')
            result[key] = '连扳池' if str(value) == '连板池' else str(value)
        elif key == 'market':
            if str(value).upper() not in {'HS', 'GEM', 'STAR'}:
                raise ValueError('market must be HS, GEM or STAR')
            result[key] = str(value).upper()
    if 'trade_date' in result and ('start_date' in result or 'end_date' in result):
        raise ValueError('trade_date cannot be combined with a date range')
    if ('start_date' in result) != ('end_date' in result):
        raise ValueError('start_date and end_date must be supplied together')
    if result.get('start_date', '') > result.get('end_date', '99999999'):
        raise ValueError('end_date must not precede start_date')
    if dataset == 'trade_cal' and not result.get('start_date'):
        raise ValueError('trade_cal requires start_date and end_date')
    if dataset not in {'stock_basic', 'trade_cal'} and not (result.get('trade_date') or result.get('start_date')):
        raise ValueError('A trade_date or bounded start_date/end_date is required')
    return result


class TushareClient:
    def __init__(self, settings: dict[str, Any] | None = None, client: Any = None):
        self.settings = settings or {}
        self._client = client
        self._injected = client
        self._local = threading.local()
        self._token = os.environ.get(str(self.settings.get('token_env', 'TUSHARE_TOKEN')), '')
        self._lock = threading.Lock()
        self._last_request = 0.0
        self.interval = max(0.0, float(self.settings.get('request_interval', 0.3)))
        self.retries = min(5, max(0, int(self.settings.get('retries', 2))))
        self.backoff = max(0.0, float(self.settings.get('backoff_seconds', 1.0)))

    @property
    def configured(self) -> bool:
        return self._client is not None or bool(self._token)

    def sanitize(self, value: Any) -> str:
        text = str(value)
        if self._token:
            text = text.replace(self._token, '[REDACTED]')
        text = re.sub(r'(?i)(token|api[_-]?key|authorization)\s*[:=]\s*[^\s,;\}"\']+', r'\1=[REDACTED]', text)
        return text[:1000]

    def _sdk(self, quarterly=False, realtime=False):
        if self._injected is not None:
            return self._injected
        slot = 'rt_sdk' if realtime else 'quarterly_sdk'
        client = getattr(self._local, slot, None) if quarterly or realtime else self._client
        if client is None:
            if not self._token:
                raise CollectionError('Tushare token is not configured; set the configured token environment variable on the server')
            try:
                import tushare as ts
            except ImportError:
                raise CollectionError('Install the server tushare extra before collecting live data') from None
            timeout = float(self.settings.get('timeout', 30))
            if quarterly:
                timeout = max(1., min(120., float(self.settings.get('quarterly_timeout', timeout))))
            if realtime:
                timeout = max(1., min(timeout, 8.))
            client = ts.pro_api(self._token, timeout=timeout)
            if quarterly or realtime:
                setattr(self._local, slot, client)
            else:
                self._client = client
        return client

    @staticmethod
    def access_error(message: str) -> bool:
        """True if another immediate attempt cannot fix credentials or a day quota."""
        lower = message.lower()
        if re.search(r'(每天|每日|单日|当日|今日)(最多|上限|限额|配额|额度|访问次数|请求次数|调用次数)'
                     r'|daily (?:request )?(?:quota|limit)|(?:requests?|calls?) per day', lower):
            return True
        if any(marker in lower for marker in ('没有访问', '无权访问', '无权限', '权限不足', '积分不足',
                                               'permission denied', 'invalid token', 'unauthorized')):
            return True
        if re.search(r'每分钟|频率过高|频次超限|rate[ -]limit|too many requests|per.minute|\b429\b', lower):
            # A throttling notice can finish with a generic link to permission docs.
            return False
        return any(marker in lower for marker in
                   ('权限', '积分', 'token', 'permission', 'not configured', 'install the server'))

    def _retry_delay(self, message: str, attempt: int) -> float:
        if self.backoff <= 0:
            return 0.
        if re.search(r'每分钟|per.minute', message.lower()):
            return 60.
        return min(60., self.backoff * (2 ** attempt))

    def query(self, api_name: str, **params: Any) -> pd.DataFrame:
        get_dataset(api_name)  # Only registered endpoints may be invoked.
        return self._request(api_name, params)

    def quarterly(self, table: str, **params: Any) -> pd.DataFrame:
        if table not in {'income', 'balancesheet', 'cashflow', 'fina_indicator'}:
            raise ValueError('Unsupported quarterly table')
        endpoint = table if params.get('ts_code') else table + '_vip'
        return self._request(endpoint, params, quarterly=True)

    def realtime(self) -> pd.DataFrame:
        """A fixed, read-only snapshot. Never run through the daily writer."""
        return self._request('rt_k', {
            'ts_code': '3*.SZ,6*.SH,0*.SZ,9*.BJ',
            'fields': 'ts_code,name,pre_close,open,high,low,close,vol,amount,trade_time',
        })

    def _request(self, api_name: str, params: dict, *, quarterly: bool = False) -> pd.DataFrame:
        realtime = api_name == 'rt_k'
        retries = 0 if realtime else self.retries
        for attempt in range(retries + 1):
            try:
                with self._lock:
                    wait = self.interval - (time.monotonic() - self._last_request)
                    if wait > 0:
                        time.sleep(wait)
                    self._last_request = time.monotonic()
                    if realtime:
                        sdk = self._sdk(realtime=True)
                    else:
                        sdk = self._sdk(quarterly=True) if quarterly else self._sdk()
                # Share the API account's start-rate limit. A slow statement page
                # cannot hold the daily feed's network lock or reuse its SDK session.
                if hasattr(sdk, 'query'):
                    value = sdk.query(api_name, **params)
                else:
                    value = getattr(sdk, api_name)(**params)
                if not isinstance(value, pd.DataFrame):
                    raise CollectionError('Upstream returned a non-tabular response')
                return value
            except Exception as exc:
                message = self.sanitize(exc)
                fatal = self.access_error(message)
                if fatal or attempt == retries:
                    raise CollectionError(message) from None
                time.sleep(self._retry_delay(message, attempt))
        raise CollectionError('Request failed')
