from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol
import os

import pandas as pd
from trade_view.common.symbols import normalize_ts_code


def _to_ts_code(symbol: str) -> str:
    return normalize_ts_code(symbol)


# Only limits explicitly stated by official endpoint documentation are listed.
# Missing entries do not imply unlimited or complete history (see docs).
OFFICIAL_ROW_LIMITS = {
    'fina_indicator': 100,
    'forecast': 3500,
    'dividend': 2000,
    'disclosure_date': 6000,
}
RANGE_DATE_FIELDS = {
    'income': 'ann_date', 'balancesheet': 'ann_date', 'cashflow': 'ann_date',
    'fina_indicator': 'end_date', 'forecast': 'ann_date', 'express': 'ann_date',
    'fina_audit': 'ann_date',
}
LOCAL_DATE_FIELDS = {'dividend': 'ann_date', 'disclosure_date': 'pre_date'}


class IncompleteFinancialResponse(RuntimeError):
    """A bounded API response cannot safely be treated as complete history."""


def _date_range(start_date: str | None, end_date: str | None) -> tuple[str | None, str | None]:
    def normalize(value):
        if value is None or value == '':
            return None
        if not isinstance(value, str):
            raise ValueError('financial dates must be YYYYMMDD or YYYY-MM-DD strings')
        text = value.strip()
        if len(text) == 8 and text.isdigit():
            parsed = pd.to_datetime(text, format='%Y%m%d', errors='raise')
        elif len(text) == 10 and text[4] == '-' and text[7] == '-':
            parsed = pd.to_datetime(text, format='%Y-%m-%d', errors='raise')
        else:
            raise ValueError('financial dates must be YYYYMMDD or YYYY-MM-DD strings')
        return parsed.strftime('%Y%m%d')
    start, end = normalize(start_date), normalize(end_date)
    if start and end and start > end:
        raise ValueError('financial start_date must not be later than end_date')
    return start, end


def _checked_response(api_name: str, result, ts_code: str) -> pd.DataFrame:
    if not isinstance(result, pd.DataFrame):
        raise TypeError(f'{api_name} returned a non-DataFrame response')
    cap = OFFICIAL_ROW_LIMITS.get(api_name)
    # Test before local filtering/deduplication: these could hide truncation.
    if cap is not None and len(result) >= cap:
        raise IncompleteFinancialResponse(
            f'{api_name} reached its documented {cap}-row limit; response was not saved. '
            'Use a narrower supported date/period scope; no undocumented offset pagination is assumed.'
        )
    if 'ts_code' in result and not result['ts_code'].dropna().empty:
        codes = {normalize_ts_code(str(value)) for value in result['ts_code'].dropna()}
        if codes != {ts_code}:
            raise ValueError(f'{api_name} returned a different stock identifier')
    return result.copy()


class FinancialDataAdapter(Protocol):
    def fetch_income(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_balancesheet(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_cashflow(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_indicator(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_forecast(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_express(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_dividend(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_fina_audit(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...
    def fetch_disclosure_date(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame: ...


@dataclass
class TushareFinancialDataAdapter:
    token: Optional[str] = None

    def __post_init__(self) -> None:
        try:
            import tushare as ts
        except Exception as exc:  # pragma: no cover
            raise RuntimeError('tushare is required for TushareFinancialDataAdapter') from exc
        self.ts = ts
        token = self.token or os.environ.get('TUSHARE_TOKEN')
        if not token:
            raise ValueError('TUSHARE_TOKEN is required for fundamentals sync')
        self.pro = ts.pro_api(token)

    def _call_optional_dates(self, func_name: str, symbol: str, start_date: str | None, end_date: str | None, date_field: str = 'ann_date') -> pd.DataFrame:
        """Use only documented upstream params, then filter the explicit local date field.

        dividend has exact-date parameters, not a start/end range;
        disclosure_date.end_date is a fiscal period, not a range endpoint.
        Neither can safely receive these adapter range arguments upstream.
        """
        if func_name not in LOCAL_DATE_FIELDS or date_field != LOCAL_DATE_FIELDS[func_name]:
            raise ValueError('unsupported financial local date contract')
        start, end = _date_range(start_date, end_date)
        ts_code = _to_ts_code(symbol)
        out = _checked_response(func_name, getattr(self.pro, func_name)(ts_code=ts_code), ts_code)
        if out.empty or not (start or end):
            return out
        if date_field not in out:
            raise ValueError(f'{func_name} response lacks the requested {date_field} filter field')
        dt = pd.to_datetime(out[date_field].astype(str), errors='coerce')
        if dt.isna().any():
            raise ValueError(f'{func_name} has missing or invalid {date_field}; requested scope cannot be verified')
        mask = pd.Series(True, index=out.index)
        if start:
            mask &= dt >= pd.to_datetime(start, format='%Y%m%d')
        if end:
            mask &= dt <= pd.to_datetime(end, format='%Y%m%d')
        return out.loc[mask].copy()

    def _call(self, func_name: str, symbol: str, start_date: str | None, end_date: str | None) -> pd.DataFrame:
        if func_name not in RANGE_DATE_FIELDS:
            raise ValueError('unsupported financial range API')
        start, end = _date_range(start_date, end_date)
        ts_code = _to_ts_code(symbol)
        kwargs = {'ts_code': ts_code}
        if start:
            kwargs['start_date'] = start
        if end:
            kwargs['end_date'] = end
        return _checked_response(func_name, getattr(self.pro, func_name)(**kwargs), ts_code)

    def fetch_income(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call('income', symbol, start_date, end_date)

    def fetch_balancesheet(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call('balancesheet', symbol, start_date, end_date)

    def fetch_cashflow(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call('cashflow', symbol, start_date, end_date)

    def fetch_indicator(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call('fina_indicator', symbol, start_date, end_date)

    def fetch_forecast(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call('forecast', symbol, start_date, end_date)

    def fetch_express(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call('express', symbol, start_date, end_date)

    def fetch_dividend(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call_optional_dates('dividend', symbol, start_date, end_date, date_field='ann_date')

    def fetch_fina_audit(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call('fina_audit', symbol, start_date, end_date)

    def fetch_disclosure_date(self, symbol: str, start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        return self._call_optional_dates('disclosure_date', symbol, start_date, end_date, date_field='pre_date')
