from __future__ import annotations

import json
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

import pandas as pd

from trade_view.fundamentals.adapters import FinancialDataAdapter, TushareFinancialDataAdapter
from trade_view.fundamentals.db import FundamentalsRepository
from trade_view.fundamentals.storage import LocalFundamentalsStore, normalize_financial_df

SYNCABLE_TABLES = {
    'income': 'fetch_income',
    'balancesheet': 'fetch_balancesheet',
    'cashflow': 'fetch_cashflow',
    'indicator': 'fetch_indicator',
    'forecast': 'fetch_forecast',
    'express': 'fetch_express',
    'dividend': 'fetch_dividend',
    'fina_audit': 'fetch_fina_audit',
    'disclosure_date': 'fetch_disclosure_date',
}

SNAPSHOT_COLUMNS = [
    'symbol', 'trade_date', 'end_date', 'ann_date',
    'revenue', 'revenue_yoy', 'netprofit', 'netprofit_yoy',
    'deducted_netprofit', 'deducted_netprofit_yoy',
    'ocf', 'ocf_to_profit_ratio', 'gross_margin', 'roe', 'roe_dt',
    'debt_to_assets', 'current_ratio', 'quick_ratio',
    'total_assets', 'total_liab', 'inventory', 'inventory_yoy', 'accounts_receiv', 'accounts_receiv_yoy',
    'single_quarter_revenue', 'single_quarter_revenue_yoy', 'single_quarter_netprofit', 'single_quarter_netprofit_yoy',
    'cashflow_quality_score',
    'forecast_end_date', 'forecast_ann_date', 'forecast_type',
    'forecast_netprofit_min', 'forecast_netprofit_max',
    'forecast_change_min', 'forecast_change_max', 'forecast_unit',
    'express_end_date', 'express_ann_date', 'express_revenue', 'express_netprofit',
    'latest_div_proc', 'latest_cash_div_tax', 'latest_cash_div_tax_after',
    'latest_record_date', 'latest_ex_date', 'latest_pay_date', 'dividend_years',
    'audit_result', 'audit_agency', 'audit_fees', 'audit_sign', 'audit_risk_flag', 'audit_risk_score',
    'next_report_end_date', 'next_report_pre_date', 'next_report_actual_date',
    'days_to_disclosure', 'disclosure_changed_flag',
    'quality_score', 'growth_score', 'value_score', 'financial_risk_score', 
    'summary_short', 'summary_long',
    'tags_json', 'warning_flags_json', 'strengths_json', 'risks_json', 'watch_points_json',
    'snapshot_version',
]


@dataclass
class FundamentalsPaths:
    data_dir: Path

    @property
    def root_dir(self) -> Path:
        return self.data_dir / 'fundamentals'

    @property
    def duckdb_path(self) -> Path:
        return self.root_dir / 'fundamentals.duckdb'

    @property
    def schema_dir(self) -> Path:
        return self.root_dir / 'workspace' / 'schema'

    def ensure(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.schema_dir.mkdir(parents=True, exist_ok=True)


def _pick_first(record: dict[str, Any], candidates: list[str]) -> float | None:
    for col in candidates:
        if col in record and pd.notna(record[col]):
            try:
                return float(record[col])
            except Exception:
                continue
    return None


def _available_financial_df(df: pd.DataFrame, as_of_date: str | None = None) -> pd.DataFrame:
    """Retain only records publicly available by the requested cutoff.

    A report-period end is never evidence of publication. Missing publication
    dates are excluded from point-in-time computations rather than guessed.
    For revised records, the later known announcement date is conservative.
    """
    if df is None or df.empty:
        return pd.DataFrame() if df is None else df.copy()
    out = df.copy()
    for col in ('ann_date', 'f_ann_date', 'end_date'):
        if col in out.columns:
            out[col] = pd.to_datetime(out[col].astype(str), errors='coerce')
    if as_of_date:
        dates = [out[col] for col in ('ann_date', 'f_ann_date') if col in out.columns]
        if not dates:
            return out.iloc[0:0]
        available = pd.concat(dates, axis=1).max(axis=1)
        out = out[available.notna() & (available <= pd.to_datetime(as_of_date))]
    return out


def _latest_record(df: pd.DataFrame, as_of_date: str | None = None) -> dict[str, Any]:
    out = _available_financial_df(df, as_of_date)
    if out.empty:
        return {}
    sort_cols = [c for c in ('end_date', 'ann_date', 'f_ann_date') if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols)
    return out.tail(1).iloc[0].to_dict()


def _next_disclosure_record(df: pd.DataFrame, as_of_date: str | None = None) -> dict[str, Any]:
    """Pick the nearest future disclosure plan, falling back to the latest known plan."""
    if df is None or df.empty:
        return {}
    out = df.copy()
    for col in ('pre_date', 'actual_date', 'ann_date', 'end_date'):
        if col in out.columns:
            out[col] = pd.to_datetime(out[col], errors='coerce')
    ref = pd.to_datetime(as_of_date, errors='coerce') if as_of_date else pd.Timestamp.now().tz_localize(None)
    if pd.isna(ref):
        ref = pd.Timestamp.now().tz_localize(None)
    if 'pre_date' in out.columns:
        future = out[out['pre_date'].notna() & (out['pre_date'] >= ref)].sort_values('pre_date')
        if not future.empty:
            return future.iloc[0].to_dict()
    sort_cols = [c for c in ('pre_date', 'actual_date', 'ann_date', 'end_date') if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols)
    return out.tail(1).iloc[0].to_dict() if not out.empty else {}


def _prepare_financial_df(df: pd.DataFrame) -> pd.DataFrame:
    out = (df.copy() if df is not None else pd.DataFrame())
    if out.empty:
        return out
    for col in ('ann_date', 'f_ann_date', 'end_date'):
        if col in out.columns:
            out[col] = pd.to_datetime(out[col], errors='coerce')
    sort_cols = [c for c in ('end_date', 'ann_date', 'f_ann_date') if c in out.columns]
    if sort_cols:
        out = out.sort_values(sort_cols)
    return out


def _find_by_end_date(df: pd.DataFrame, dt: pd.Timestamp | None) -> dict[str, Any]:
    if df is None or df.empty or dt is None or pd.isna(dt) or 'end_date' not in df.columns:
        return {}
    out = _prepare_financial_df(df)
    match = out[out['end_date'] == pd.Timestamp(dt)]
    if match.empty:
        return {}
    return match.tail(1).iloc[0].to_dict()


def _prev_same_period(df: pd.DataFrame, ref_end_date: Any) -> dict[str, Any]:
    if ref_end_date is None or pd.isna(ref_end_date):
        return {}
    ref = pd.to_datetime(ref_end_date, errors='coerce')
    if pd.isna(ref):
        return {}
    try:
        target = ref - pd.DateOffset(years=1)
    except Exception:
        return {}
    return _find_by_end_date(df, target)


def _prev_quarter_record(df: pd.DataFrame, ref_end_date: Any) -> dict[str, Any]:
    if ref_end_date is None or pd.isna(ref_end_date):
        return {}
    ref = pd.to_datetime(ref_end_date, errors='coerce')
    if pd.isna(ref):
        return {}
    month = int(ref.month)
    if month <= 3:
        return {}
    quarter_months = [3, 6, 9, 12]
    try:
        idx = quarter_months.index(month)
    except ValueError:
        return {}
    if idx <= 0:
        return {}
    prev_month = quarter_months[idx-1]
    year = int(ref.year)
    day_map = {3: 31, 6: 30, 9: 30, 12: 31}
    prev_dt = pd.Timestamp(year=year, month=prev_month, day=day_map[prev_month])
    return _find_by_end_date(df, prev_dt)


def _single_quarter_from_cumulative(current: float | None, prev_quarter: float | None, end_date: Any) -> float | None:
    if current is None:
        return None
    end_dt = pd.to_datetime(end_date, errors='coerce')
    if pd.isna(end_dt):
        return current
    if int(end_dt.month) <= 3:
        return current
    if prev_quarter is None:
        return None
    return current - prev_quarter


def _safe_yoy(current: float | None, prev: float | None) -> float | None:
    if current is None or prev in (None, 0):
        return None
    return (current - prev) / abs(prev) * 100.0


def _first_valid(*values: Any) -> Any:
    for value in values:
        if value is not None and pd.notna(value):
            return value
    return None


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except Exception:
        return False


def _safe_float(value: Any) -> float | None:
    if _is_missing(value):
        return None
    try:
        return float(value)
    except Exception:
        return None


def _date_or_none(value: Any):
    if _is_missing(value):
        return None
    dt = pd.to_datetime(value, errors='coerce')
    if pd.isna(dt):
        return None
    return dt.date()


def _json_list(values: list[str]) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return json.dumps(out, ensure_ascii=False)


class FundamentalsEngine:
    def __init__(self, data_dir: str | Path, adapter: FinancialDataAdapter | None = None, token: str | None = None) -> None:
        self.paths = FundamentalsPaths(Path(data_dir))
        self.paths.ensure()
        self.store = LocalFundamentalsStore(self.paths.root_dir)
        self.repo = FundamentalsRepository(self.paths.duckdb_path)
        self._adapter = adapter
        self._token = token or os.environ.get('TUSHARE_TOKEN')

    @property
    def adapter(self) -> FinancialDataAdapter:
        if self._adapter is None:
            self._adapter = TushareFinancialDataAdapter(token=self._token)
        return self._adapter

    def sync_table(self, table_name: str, symbols: list[str], start_date: str | None = None, end_date: str | None = None) -> pd.DataFrame:
        if table_name not in SYNCABLE_TABLES:
            raise ValueError(f'unsupported table: {table_name}')
        method = getattr(self.adapter, SYNCABLE_TABLES[table_name])
        manifest_rows = []
        for symbol in [str(s).zfill(6) for s in symbols]:
            raw = method(symbol, start_date=start_date, end_date=end_date)
            norm = normalize_financial_df(raw, symbol=symbol, table_name=table_name)
            path = self.store.merge_table(table_name, symbol, norm if not norm.empty else pd.DataFrame())
            manifest_rows.append({
                'table_name': table_name,
                'symbol': symbol,
                'rows': int(len(norm)),
                'source_path': str(path),
                'synced_at': pd.Timestamp.now().tz_localize(None),
            })
        manifest = pd.DataFrame(manifest_rows, columns=['table_name', 'symbol', 'rows', 'source_path', 'synced_at'])
        self.repo.upsert_manifest(manifest)
        return manifest

    def sync_all(self, symbols: list[str], start_date: str | None = None, end_date: str | None = None) -> dict[str, pd.DataFrame]:
        return {table_name: self.sync_table(table_name, symbols, start_date=start_date, end_date=end_date) for table_name in SYNCABLE_TABLES}

    @staticmethod
    def _score_quality(gross_margin: float | None, roe: float | None, ocf_to_profit_ratio: float | None) -> float:
        score = 0.0
        if gross_margin is not None:
            score += min(max(gross_margin / 50.0, 0.0), 1.0) * 0.35
        if roe is not None:
            score += min(max(roe / 20.0, 0.0), 1.0) * 0.35
        if ocf_to_profit_ratio is not None:
            score += min(max(ocf_to_profit_ratio, 0.0), 1.5) / 1.5 * 0.30
        return round(float(score), 4)

    @staticmethod
    def _score_cashflow_quality(ocf_to_profit_ratio: float | None, ocf: float | None) -> float:
        score = 0.0
        if ocf_to_profit_ratio is not None:
            score += min(max(ocf_to_profit_ratio, 0.0), 1.5) / 1.5 * 0.8
        if ocf is not None and ocf > 0:
            score += 0.2
        return round(float(min(max(score, 0.0), 1.0)), 4)

    @staticmethod
    def _score_growth(revenue_yoy: float | None, netprofit_yoy: float | None, deducted_netprofit_yoy: float | None) -> float:
        def norm(v: float | None, base: float = 50.0) -> float:
            if v is None:
                return 0.0
            return min(max(v / base, -1.0), 1.0)
        score = 0.35 * norm(revenue_yoy) + 0.40 * norm(netprofit_yoy) + 0.25 * norm(deducted_netprofit_yoy)
        return round(float((score + 1.0) / 2.0), 4)

    @staticmethod
    def _score_value(roe: float | None, gross_margin: float | None, debt_to_assets: float | None) -> float:
        score = 0.0
        if roe is not None:
            score += min(max(roe / 20.0, 0.0), 1.0) * 0.5
        if gross_margin is not None:
            score += min(max(gross_margin / 40.0, 0.0), 1.0) * 0.3
        if debt_to_assets is not None:
            score += min(max((100.0 - debt_to_assets) / 100.0, 0.0), 1.0) * 0.2
        return round(float(score), 4)

    @staticmethod
    def _score_risk(debt_to_assets: float | None, current_ratio: float | None, quick_ratio: float | None, ocf: float | None) -> float:
        score = 0.0
        if debt_to_assets is not None:
            score += min(max(debt_to_assets / 100.0, 0.0), 1.0) * 0.45
        if current_ratio is not None:
            score += min(max((2.0 - current_ratio) / 2.0, 0.0), 1.0) * 0.25
        if quick_ratio is not None:
            score += min(max((1.5 - quick_ratio) / 1.5, 0.0), 1.0) * 0.15
        if ocf is not None and ocf < 0:
            score += 0.15
        return round(float(min(max(score, 0.0), 1.0)), 4)

    @staticmethod
    def _fmt_pct(v: float | None) -> str:
        value = _safe_float(v)
        return 'NA' if value is None else f'{value:.2f}%'

    @staticmethod
    def _fmt_ratio(v: float | None) -> str:
        value = _safe_float(v)
        return 'NA' if value is None else f'{value:.2f}'

    @staticmethod
    def _fmt_score(v: float | None) -> str:
        value = _safe_float(v)
        return 'NA' if value is None else f'{value:.2f}'

    @staticmethod
    def _fmt_money_yuan(v: float | None) -> str:
        value = _safe_float(v)
        if value is None:
            return 'NA'
        av = abs(value)
        if av >= 1e8:
            return f'{value / 1e8:.2f} 亿元'
        if av >= 1e4:
            return f'{value / 1e4:.2f} 万元'
        return f'{value:.2f} 元'

    @staticmethod
    def _fmt_money_wanyuan(v: float | None) -> str:
        # Tushare 业绩预告 net_profit_min/max 常见口径是“万元”。这里不改 raw 值，只在解释层换算显示。
        value = _safe_float(v)
        if value is None:
            return 'NA'
        if abs(value) >= 10000:
            return f'{value / 10000:.2f} 亿元'
        return f'{value:.2f} 万元'

    @staticmethod
    def _clean_cn_item(value: Any) -> str:
        text = str(value or '').strip()
        return text.rstrip('。；;，, ')

    @classmethod
    def _join_cn_items(cls, items: list[str] | None, limit: int = 3, empty: str = '') -> str:
        cleaned = [cls._clean_cn_item(x) for x in (items or []) if cls._clean_cn_item(x)]
        if not cleaned:
            return empty
        return '；'.join(cleaned[:limit]) + '。'

    @staticmethod
    def _fmt_date(value: Any) -> str:
        if _is_missing(value):
            return 'NA'
        dt = pd.to_datetime(value, errors='coerce')
        if pd.isna(dt):
            return str(value)
        return dt.strftime('%Y-%m-%d')

    @classmethod
    def _fmt_period(cls, value: Any) -> str:
        if _is_missing(value):
            return 'NA'
        dt = pd.to_datetime(value, errors='coerce')
        if pd.isna(dt):
            return str(value)
        month = int(dt.month)
        if month == 3:
            return f'{dt.year}Q1'
        if month == 6:
            return f'{dt.year}H1'
        if month == 9:
            return f'{dt.year}Q3'
        if month == 12:
            return f'{dt.year}FY'
        return dt.strftime('%Y-%m-%d')

    @staticmethod
    def _same_period(a: Any, b: Any) -> bool:
        if _is_missing(a) or _is_missing(b):
            return False
        da = pd.to_datetime(a, errors='coerce')
        db = pd.to_datetime(b, errors='coerce')
        if pd.isna(da) or pd.isna(db):
            return False
        return da.date() == db.date()

    @classmethod
    def _format_forecast_line(cls, snap: dict[str, Any]) -> str:
        forecast_min = snap.get('forecast_netprofit_min')
        forecast_max = snap.get('forecast_netprofit_max')
        if _is_missing(forecast_min) and _is_missing(forecast_max):
            return ''
        left = cls._fmt_money_wanyuan(forecast_min)
        right = cls._fmt_money_wanyuan(forecast_max)
        if left == 'NA':
            profit_range = right
        elif right == 'NA':
            profit_range = left
        else:
            profit_range = f'{left}–{right}'
        period = cls._fmt_period(snap.get('forecast_end_date'))
        change_min = cls._fmt_pct(snap.get('forecast_change_min'))
        change_max = cls._fmt_pct(snap.get('forecast_change_max'))
        change = ''
        if change_min != 'NA' or change_max != 'NA':
            if change_min == 'NA':
                change = f'，同比最高 {change_max}'
            elif change_max == 'NA':
                change = f'，同比最低 {change_min}'
            else:
                change = f'，同比 {change_min}–{change_max}'
        forecast_type = snap.get('forecast_type') or '业绩预告'
        ann = cls._fmt_date(snap.get('forecast_ann_date'))
        return f'业绩预告：{period} 归母净利润预计 {profit_range}{change}，类型 {forecast_type}，公告日 {ann}。'

    @classmethod
    def _format_express_line(cls, snap: dict[str, Any]) -> str:
        if not cls._same_period(snap.get('express_end_date'), snap.get('end_date')):
            return ''
        revenue = cls._fmt_money_yuan(snap.get('express_revenue'))
        netprofit = cls._fmt_money_yuan(snap.get('express_netprofit'))
        period = cls._fmt_period(snap.get('express_end_date'))
        ann = cls._fmt_date(snap.get('express_ann_date'))
        return f'业绩快报：{period} 快报收入 {revenue}，净利润 {netprofit}，公告日 {ann}。'

    @classmethod
    def _snapshot_brief(cls, snap: dict[str, Any]) -> dict[str, Any]:
        return {
            'symbol': snap.get('symbol'),
            'period': cls._fmt_period(snap.get('end_date')),
            'trade_date': cls._fmt_date(snap.get('trade_date')),
            'ann_date': cls._fmt_date(snap.get('ann_date')),
            'summary': snap.get('summary_short'),
            'tags': snap.get('tags', []),
            'strengths': (snap.get('strengths') or [])[:3],
            'risks': (snap.get('risks') or [])[:3],
            'watch_points': (snap.get('watch_points') or [])[:3],
            'warning_flags': snap.get('warning_flags', []),
            'scores': {
                'growth_score': snap.get('growth_score'),
                'quality_score': snap.get('quality_score'),
                'cashflow_quality_score': snap.get('cashflow_quality_score'),
                'value_score': snap.get('value_score'),
                'financial_risk_score': snap.get('financial_risk_score'),
                'financial_safety_score': None if _safe_float(snap.get('financial_risk_score')) is None else round(1.0 - float(snap.get('financial_risk_score')), 4),
            },
            'key_metrics': {
                'revenue': cls._fmt_money_yuan(snap.get('revenue')),
                'revenue_yoy': cls._fmt_pct(snap.get('revenue_yoy')),
                'netprofit': cls._fmt_money_yuan(snap.get('netprofit')),
                'netprofit_yoy': cls._fmt_pct(snap.get('netprofit_yoy')),
                'ocf': cls._fmt_money_yuan(snap.get('ocf')),
                'ocf_to_profit_ratio': cls._fmt_ratio(snap.get('ocf_to_profit_ratio')),
                'gross_margin': cls._fmt_pct(snap.get('gross_margin')),
                'roe': cls._fmt_pct(snap.get('roe')),
                'debt_to_assets': cls._fmt_pct(snap.get('debt_to_assets')),
                'quick_ratio': cls._fmt_ratio(snap.get('quick_ratio')),
                'inventory_yoy': cls._fmt_pct(snap.get('inventory_yoy')),
                'accounts_receiv_yoy': cls._fmt_pct(snap.get('accounts_receiv_yoy')),
                'latest_cash_div_tax': snap.get('latest_cash_div_tax'),
                'audit_result': snap.get('audit_result'),
                'next_report_pre_date': cls._fmt_date(snap.get('next_report_pre_date')),
                'days_to_disclosure': snap.get('days_to_disclosure'),
            },
            'dividend': {
                'latest_div_proc': snap.get('latest_div_proc'),
                'latest_cash_div_tax': snap.get('latest_cash_div_tax'),
                'latest_ex_date': cls._fmt_date(snap.get('latest_ex_date')),
                'latest_pay_date': cls._fmt_date(snap.get('latest_pay_date')),
                'dividend_years': snap.get('dividend_years'),
            },
            'audit': {
                'audit_result': snap.get('audit_result'),
                'audit_agency': snap.get('audit_agency'),
                'audit_risk_flag': snap.get('audit_risk_flag'),
                'audit_risk_score': snap.get('audit_risk_score'),
            },
            'disclosure': {
                'next_report_end_date': cls._fmt_date(snap.get('next_report_end_date')),
                'next_report_pre_date': cls._fmt_date(snap.get('next_report_pre_date')),
                'next_report_actual_date': cls._fmt_date(snap.get('next_report_actual_date')),
                'days_to_disclosure': snap.get('days_to_disclosure'),
                'disclosure_changed_flag': snap.get('disclosure_changed_flag'),
            },
            'snapshot_version': snap.get('snapshot_version'),
        }

    @staticmethod
    def _build_diagnostics(
        *,
        revenue_yoy: float | None,
        netprofit_yoy: float | None,
        single_quarter_netprofit_yoy: float | None,
        gross_margin: float | None,
        roe: float | None,
        debt_to_assets: float | None,
        current_ratio: float | None,
        quick_ratio: float | None,
        inventory_yoy: float | None,
        accounts_receiv_yoy: float | None,
        ocf_to_profit_ratio: float | None,
        growth_score: float,
        quality_score: float,
        risk_score: float,
        cashflow_quality_score: float | None,
    ) -> dict[str, list[str]]:
        tags: list[str] = []
        strengths: list[str] = []
        risks: list[str] = []
        watch_points: list[str] = []
        warning_flags: list[str] = []

        if growth_score >= 0.7:
            tags.append('成长较强')
            strengths.append(f'成长分 {growth_score:.2f}，收入/利润端处于强增长区间。')
        elif growth_score <= 0.35:
            tags.append('成长偏弱')
            risks.append(f'成长分 {growth_score:.2f} 偏低，需关注业绩持续性。')
            warning_flags.append('LOW_GROWTH_SCORE')

        if revenue_yoy is not None and revenue_yoy >= 50:
            strengths.append(f'营收同比 {revenue_yoy:.2f}%，收入扩张明显。')
        if netprofit_yoy is not None and netprofit_yoy >= 50:
            strengths.append(f'净利润同比 {netprofit_yoy:.2f}%，利润弹性较强。')
        if single_quarter_netprofit_yoy is not None and single_quarter_netprofit_yoy >= 50:
            strengths.append(f'单季净利润同比 {single_quarter_netprofit_yoy:.2f}%，最新季度利润弹性较强。')

        if quality_score >= 0.7:
            tags.append('质量较高')
            strengths.append(f'质量分 {quality_score:.2f}，盈利能力和现金流组合较好。')
        elif quality_score <= 0.35:
            tags.append('质量一般')
            risks.append(f'质量分 {quality_score:.2f} 偏低，需进一步核查盈利质量。')
            warning_flags.append('LOW_QUALITY_SCORE')

        if cashflow_quality_score is not None:
            if cashflow_quality_score >= 0.7:
                tags.append('现金流质量较好')
                strengths.append(f'现金流质量分 {cashflow_quality_score:.2f}，经营现金流对利润覆盖较好。')
            elif cashflow_quality_score <= 0.35:
                tags.append('现金流质量一般')
                risks.append(f'现金流质量分 {cashflow_quality_score:.2f} 偏低。')
                warning_flags.append('LOW_CASHFLOW_QUALITY')

        if ocf_to_profit_ratio is not None:
            if ocf_to_profit_ratio >= 1.0:
                strengths.append(f'经营现金流/利润比 {ocf_to_profit_ratio:.2f}，利润含现金量较好。')
            elif ocf_to_profit_ratio < 0.5:
                risks.append(f'经营现金流/利润比仅 {ocf_to_profit_ratio:.2f}，利润现金含量不足。')
                warning_flags.append('LOW_OCF_TO_PROFIT')

        if roe is not None and roe >= 15:
            strengths.append(f'ROE {roe:.2f}%，资本回报率较高。')
        if gross_margin is not None and gross_margin < 10:
            tags.append('低毛利')
            risks.append(f'毛利率 {gross_margin:.2f}% 偏低，高增长下需关注盈利质量。')
            warning_flags.append('LOW_GROSS_MARGIN')

        if risk_score >= 0.65:
            tags.append('财务风险偏高')
            risks.append(f'财务风险分 {risk_score:.2f} 偏高。')
            warning_flags.append('HIGH_FINANCIAL_RISK_SCORE')
        elif risk_score <= 0.35:
            tags.append('财务风险可控')

        if debt_to_assets is not None and debt_to_assets >= 70:
            tags.append('资产负债率偏高')
            risks.append(f'资产负债率 {debt_to_assets:.2f}% 偏高，杠杆压力需关注。')
            warning_flags.append('HIGH_DEBT_TO_ASSETS')
        if current_ratio is not None and current_ratio < 1:
            risks.append(f'流动比率 {current_ratio:.2f} 低于 1，短期偿债安全垫不足。')
            warning_flags.append('LOW_CURRENT_RATIO')
        if quick_ratio is not None and quick_ratio < 1:
            tags.append('速动比率偏低')
            risks.append(f'速动比率 {quick_ratio:.2f} 低于 1，扣除存货后的短期偿债能力需关注。')
            warning_flags.append('LOW_QUICK_RATIO')
        if inventory_yoy is not None and inventory_yoy >= 100:
            tags.append('存货快速上升')
            risks.append(f'存货同比 {inventory_yoy:.2f}% 快速上升，需核查是否由订单扩张、备货或滞销造成。')
            warning_flags.append('HIGH_INVENTORY_GROWTH')
        if accounts_receiv_yoy is not None and accounts_receiv_yoy >= 50:
            tags.append('应收增长较快')
            risks.append(f'应收账款同比 {accounts_receiv_yoy:.2f}% 增长较快，需关注回款质量。')
            warning_flags.append('HIGH_AR_GROWTH')

        if (netprofit_yoy is not None and netprofit_yoy >= 500) or (single_quarter_netprofit_yoy is not None and single_quarter_netprofit_yoy >= 500):
            tags.append('同比极高')
            watch_points.append('净利润同比极高，建议核查低基数、一次性收益、行业周期反转或会计口径变化。')
            warning_flags.append('EXTREME_PROFIT_YOY')
        if gross_margin is not None and gross_margin < 10 and revenue_yoy is not None and revenue_yoy >= 50:
            tags.append('低毛利高增长')
            watch_points.append('收入高增长但毛利率偏低，建议结合行业景气度、价格趋势和成本端判断增长质量。')
            warning_flags.append('LOW_MARGIN_HIGH_GROWTH')
        if inventory_yoy is not None and inventory_yoy >= 100 and revenue_yoy is not None and revenue_yoy >= 50:
            watch_points.append('存货与收入同步高增，建议继续观察后续季度存货周转和毛利率变化。')

        if not tags:
            tags.append('基本面中性')
        if not strengths:
            strengths.append('暂未识别出特别突出的正面基本面信号。')
        if not risks:
            risks.append('未触发主要财务风险阈值，但仍需结合行业、估值和订单变化验证。')
        if not watch_points:
            watch_points.append('建议结合后续财报、订单/价格变化和行业景气度继续跟踪。')

        def uniq(items: list[str]) -> list[str]:
            seen: set[str] = set()
            out: list[str] = []
            for item in items:
                if item and item not in seen:
                    seen.add(item)
                    out.append(item)
            return out

        return {
            'tags': uniq(tags),
            'strengths': uniq(strengths),
            'risks': uniq(risks),
            'watch_points': uniq(watch_points),
            'warning_flags': uniq(warning_flags),
        }

    def _build_summary_short(
        self,
        growth_score: float,
        quality_score: float,
        risk_score: float,
        revenue_yoy: float | None,
        netprofit_yoy: float | None,
        single_quarter_netprofit_yoy: float | None = None,
        risks: list[str] | None = None,
    ) -> str:
        sq = '' if single_quarter_netprofit_yoy is None or pd.isna(single_quarter_netprofit_yoy) else f'，单季净利同比 {float(single_quarter_netprofit_yoy):.2f}%'
        risk_text = ''
        if risks:
            risk_text = '；关注：' + self._join_cn_items(risks, limit=2).rstrip('。')
        return (
            f'营收同比 {self._fmt_pct(revenue_yoy)}，净利同比 {self._fmt_pct(netprofit_yoy)}{sq}；'
            f'成长分 {growth_score:.2f}，质量分 {quality_score:.2f}，财务风险分 {risk_score:.2f}（越高风险越高）{risk_text}。'
        )

    def _build_summary_long(
        self,
        *,
        revenue: float | None,
        revenue_yoy: float | None,
        netprofit: float | None,
        netprofit_yoy: float | None,
        ocf: float | None,
        gross_margin: float | None,
        roe: float | None,
        debt_to_assets: float | None,
        current_ratio: float | None,
        quick_ratio: float | None,
        total_assets: float | None = None,
        total_liab: float | None = None,
        inventory: float | None = None,
        accounts_receiv: float | None = None,
        ocf_to_profit_ratio: float | None = None,
        single_quarter_revenue: float | None = None,
        single_quarter_revenue_yoy: float | None = None,
        single_quarter_netprofit: float | None = None,
        single_quarter_netprofit_yoy: float | None = None,
        inventory_yoy: float | None = None,
        accounts_receiv_yoy: float | None = None,
        growth_score: float = 0.0,
        quality_score: float = 0.0,
        risk_score: float = 0.0,
        cashflow_quality_score: float | None = None,
        strengths: list[str] | None = None,
        risks: list[str] | None = None,
        watch_points: list[str] | None = None,
    ) -> str:
        parts = [
            f'收入 {self._fmt_money_yuan(revenue)}，收入同比 {self._fmt_pct(revenue_yoy)}；净利润 {self._fmt_money_yuan(netprofit)}，净利同比 {self._fmt_pct(netprofit_yoy)}。',
            f'单季收入 {self._fmt_money_yuan(single_quarter_revenue)}，单季收入同比 {self._fmt_pct(single_quarter_revenue_yoy)}；单季净利润 {self._fmt_money_yuan(single_quarter_netprofit)}，单季净利同比 {self._fmt_pct(single_quarter_netprofit_yoy)}。',
            f'经营现金流 {self._fmt_money_yuan(ocf)}，经营现金流/利润比 {self._fmt_ratio(ocf_to_profit_ratio)}；毛利率 {self._fmt_pct(gross_margin)}，ROE {self._fmt_pct(roe)}。',
            f'总资产 {self._fmt_money_yuan(total_assets)}，总负债 {self._fmt_money_yuan(total_liab)}，资产负债率 {self._fmt_pct(debt_to_assets)}；流动比率 {self._fmt_ratio(current_ratio)}，速动比率 {self._fmt_ratio(quick_ratio)}。',
            f'存货 {self._fmt_money_yuan(inventory)}，存货同比 {self._fmt_pct(inventory_yoy)}；应收账款 {self._fmt_money_yuan(accounts_receiv)}，应收同比 {self._fmt_pct(accounts_receiv_yoy)}。',
            f'综合看成长分 {growth_score:.2f}、质量分 {quality_score:.2f}、现金流质量分 {self._fmt_score(cashflow_quality_score)}、财务风险分 {risk_score:.2f}（越高风险越高）。',
        ]
        if strengths:
            parts.append('主要亮点：' + self._join_cn_items(strengths, limit=3))
        if risks:
            parts.append('主要风险：' + self._join_cn_items(risks, limit=3))
        if watch_points:
            parts.append('跟踪要点：' + self._join_cn_items(watch_points, limit=3))
        return ' '.join(parts)

    def build_snapshot(self, symbols: list[str] | None = None, as_of_date: str | None = None) -> pd.DataFrame:
        as_of_date = pd.to_datetime(as_of_date or pd.Timestamp.now().date()).date().isoformat()
        symbols = [str(s).zfill(6) for s in (symbols or self.store.list_symbols())]
        rows: list[dict[str, Any]] = []
        for symbol in symbols:
            income_df = _prepare_financial_df(_available_financial_df(self.store.load_table('income', symbol), as_of_date))
            bs_df = _prepare_financial_df(_available_financial_df(self.store.load_table('balancesheet', symbol), as_of_date))
            cf_df = _prepare_financial_df(_available_financial_df(self.store.load_table('cashflow', symbol), as_of_date))
            ind_df = _prepare_financial_df(_available_financial_df(self.store.load_table('indicator', symbol), as_of_date))
            fc_df = _prepare_financial_df(_available_financial_df(self.store.load_table('forecast', symbol), as_of_date))
            ex_df = _prepare_financial_df(_available_financial_df(self.store.load_table('express', symbol), as_of_date))
            div_df = _prepare_financial_df(_available_financial_df(self.store.load_table('dividend', symbol), as_of_date))
            audit_df = _prepare_financial_df(_available_financial_df(self.store.load_table('fina_audit', symbol), as_of_date))
            disc_df = _prepare_financial_df(_available_financial_df(self.store.load_table('disclosure_date', symbol), as_of_date))

            income = _latest_record(income_df, as_of_date=as_of_date)
            bs = _latest_record(bs_df, as_of_date=as_of_date)
            cf = _latest_record(cf_df, as_of_date=as_of_date)
            ind = _latest_record(ind_df, as_of_date=as_of_date)
            fc = _latest_record(fc_df, as_of_date=as_of_date)
            ex = _latest_record(ex_df, as_of_date=as_of_date)
            div = _latest_record(div_df, as_of_date=as_of_date)
            audit = _latest_record(audit_df, as_of_date=as_of_date)
            disc = _next_disclosure_record(disc_df, as_of_date=as_of_date)
            if not any([income, bs, cf, ind, fc, ex, div, audit, disc]):
                continue

            ref_end_date = _first_valid(
                income.get('end_date'),
                ind.get('end_date'),
                bs.get('end_date'),
                cf.get('end_date'),
            )
            prev_income = _prev_same_period(income_df, ref_end_date)
            prev_bs = _prev_same_period(bs_df, ref_end_date)
            prev_ind = _prev_same_period(ind_df, ref_end_date)
            prev_income_q = _prev_quarter_record(income_df, ref_end_date)
            prev_income_y_q = _prev_quarter_record(income_df, pd.to_datetime(ref_end_date, errors='coerce') - pd.DateOffset(years=1) if ref_end_date is not None and not pd.isna(ref_end_date) else None)

            revenue = _pick_first(income, ['total_revenue', 'revenue'])
            revenue_yoy = _pick_first(ind, ['tr_yoy', 'or_yoy', 'q_sales_yoy', 'sales_yoy'])
            netprofit = _pick_first(income, ['n_income_attr_p', 'n_income', 'netprofit'])
            netprofit_yoy = _pick_first(ind, ['netprofit_yoy', 'profit_yoy', 'q_netprofit_yoy'])
            deducted_netprofit = _pick_first(income, ['profit_dedt', 'n_income_attr_p'])
            deducted_netprofit_yoy = _pick_first(ind, ['dt_netprofit_yoy', 'q_dtprofit_yoy'])
            ocf = _pick_first(cf, ['n_cashflow_act', 'c_inf_fr_operate_a'])
            gross_margin = _pick_first(ind, ['grossprofit_margin', 'gross_margin'])
            roe = _pick_first(ind, ['roe'])
            roe_dt = _pick_first(ind, ['roe_dt'])
            total_assets = _pick_first(bs, ['total_assets'])
            total_liab = _pick_first(bs, ['total_liab'])
            debt_to_assets = _pick_first(ind, ['debt_to_assets'])
            if debt_to_assets is None and total_assets not in (None, 0) and total_liab is not None:
                debt_to_assets = (total_liab / total_assets) * 100.0
            current_ratio = _pick_first(ind, ['current_ratio'])
            quick_ratio = _pick_first(ind, ['quick_ratio'])
            inventory = _pick_first(bs, ['inventories'])
            accounts_receiv = _pick_first(bs, ['accounts_receiv', 'acct_rcv'])
            prev_inventory = _pick_first(prev_bs, ['inventories'])
            prev_accounts_receiv = _pick_first(prev_bs, ['accounts_receiv', 'acct_rcv'])
            inventory_yoy = _safe_yoy(inventory, prev_inventory)
            accounts_receiv_yoy = _safe_yoy(accounts_receiv, prev_accounts_receiv)
            forecast_end_date = _date_or_none(fc.get('end_date'))
            forecast_ann_date = _date_or_none(_first_valid(fc.get('ann_date'), fc.get('f_ann_date')))
            forecast_type_value = _first_valid(fc.get('type'), fc.get('forecast_type'))
            forecast_type = None if _is_missing(forecast_type_value) else str(forecast_type_value)
            forecast_netprofit_min = _pick_first(fc, ['net_profit_min'])
            forecast_netprofit_max = _pick_first(fc, ['net_profit_max'])
            forecast_change_min = _pick_first(fc, ['p_change_min'])
            forecast_change_max = _pick_first(fc, ['p_change_max'])
            forecast_unit = '万元' if forecast_netprofit_min is not None or forecast_netprofit_max is not None else None
            express_end_date = _date_or_none(ex.get('end_date'))
            express_ann_date = _date_or_none(_first_valid(ex.get('ann_date'), ex.get('f_ann_date')))
            express_revenue = _pick_first(ex, ['revenue'])
            express_netprofit = _pick_first(ex, ['n_income'])

            latest_div_proc_value = _first_valid(div.get('div_proc'), div.get('proc'), div.get('stk_div'))
            latest_div_proc = None if _is_missing(latest_div_proc_value) else str(latest_div_proc_value)
            latest_cash_div_tax = _pick_first(div, ['cash_div_tax', 'cash_div'])
            latest_cash_div_tax_after = _pick_first(div, ['cash_div_tax_after'])
            latest_record_date = _date_or_none(div.get('record_date'))
            latest_ex_date = _date_or_none(div.get('ex_date'))
            latest_pay_date = _date_or_none(_first_valid(div.get('pay_date'), div.get('div_listdate')))
            dividend_years = int(div_df['end_date'].dt.year.nunique()) if div_df is not None and not div_df.empty and 'end_date' in div_df.columns else None

            audit_result_value = _first_valid(audit.get('audit_result'), audit.get('audit_opinion'), audit.get('audit_res'))
            audit_result = None if _is_missing(audit_result_value) else str(audit_result_value)
            audit_agency_value = _first_valid(audit.get('audit_agency'), audit.get('audit_firm'), audit.get('acct_firm'))
            audit_agency = None if _is_missing(audit_agency_value) else str(audit_agency_value)
            audit_fees = _pick_first(audit, ['audit_fees', 'audit_fee'])
            audit_sign_value = _first_valid(audit.get('audit_sign'), audit.get('sign_accountant'))
            audit_sign = None if _is_missing(audit_sign_value) else str(audit_sign_value)
            audit_risk_flag = None
            audit_risk_score = 0.0 if audit_result else None
            if audit_result:
                normalized_audit = audit_result.strip()
                if any(key in normalized_audit for key in ['非标', '保留', '否定', '无法表示']):
                    audit_risk_flag = 'non_standard'
                    audit_risk_score = 1.0
                elif any(key in normalized_audit for key in ['强调', '带强调']):
                    audit_risk_flag = 'emphasis'
                    audit_risk_score = 0.6
                elif '标准' in normalized_audit or '无保留' in normalized_audit:
                    audit_risk_flag = 'standard'
                    audit_risk_score = 0.0
                else:
                    audit_risk_flag = 'unknown'
                    audit_risk_score = 0.3

            next_report_end_date = _date_or_none(disc.get('end_date'))
            next_report_pre_date = _date_or_none(disc.get('pre_date'))
            next_report_actual_date = _date_or_none(disc.get('actual_date'))
            disclosure_changed_flag = False
            if disc:
                pre_dt = pd.to_datetime(disc.get('pre_date'), errors='coerce') if not _is_missing(disc.get('pre_date')) else None
                act_dt = pd.to_datetime(disc.get('actual_date'), errors='coerce') if not _is_missing(disc.get('actual_date')) else None
                if pre_dt is not None and act_dt is not None and not pd.isna(pre_dt) and not pd.isna(act_dt):
                    disclosure_changed_flag = pre_dt.date() != act_dt.date()
            days_to_disclosure = None
            if next_report_pre_date:
                base_dt = pd.to_datetime(as_of_date, errors='coerce') if as_of_date else pd.Timestamp.now().tz_localize(None)
                if not pd.isna(base_dt):
                    days_to_disclosure = int((pd.Timestamp(next_report_pre_date) - base_dt.normalize()).days)

            ocf_to_profit_ratio = None
            if ocf is not None and netprofit not in (None, 0):
                ocf_to_profit_ratio = ocf / netprofit

            prev_revenue = _pick_first(prev_income, ['total_revenue', 'revenue'])
            prev_netprofit = _pick_first(prev_income, ['n_income_attr_p', 'n_income', 'netprofit'])
            current_prev_q_revenue = _pick_first(prev_income_q, ['total_revenue', 'revenue'])
            current_prev_q_netprofit = _pick_first(prev_income_q, ['n_income_attr_p', 'n_income', 'netprofit'])
            prev_year_prev_q_revenue = _pick_first(prev_income_y_q, ['total_revenue', 'revenue'])
            prev_year_prev_q_netprofit = _pick_first(prev_income_y_q, ['n_income_attr_p', 'n_income', 'netprofit'])

            single_quarter_revenue = _single_quarter_from_cumulative(revenue, current_prev_q_revenue, ref_end_date)
            prev_year_single_quarter_revenue = _single_quarter_from_cumulative(prev_revenue, prev_year_prev_q_revenue, pd.to_datetime(ref_end_date, errors='coerce') - pd.DateOffset(years=1) if ref_end_date is not None and not pd.isna(ref_end_date) else None)
            single_quarter_revenue_yoy = _safe_yoy(single_quarter_revenue, prev_year_single_quarter_revenue)

            single_quarter_netprofit = _single_quarter_from_cumulative(netprofit, current_prev_q_netprofit, ref_end_date)
            prev_year_single_quarter_netprofit = _single_quarter_from_cumulative(prev_netprofit, prev_year_prev_q_netprofit, pd.to_datetime(ref_end_date, errors='coerce') - pd.DateOffset(years=1) if ref_end_date is not None and not pd.isna(ref_end_date) else None)
            single_quarter_netprofit_yoy = _safe_yoy(single_quarter_netprofit, prev_year_single_quarter_netprofit)

            quality_score = self._score_quality(gross_margin, roe, ocf_to_profit_ratio)
            growth_score = self._score_growth(revenue_yoy, netprofit_yoy, deducted_netprofit_yoy)
            value_score = self._score_value(roe, gross_margin, debt_to_assets)
            risk_score = self._score_risk(debt_to_assets, current_ratio, quick_ratio, ocf)
            cashflow_quality_score = self._score_cashflow_quality(ocf_to_profit_ratio, ocf)
            diagnostics = self._build_diagnostics(
                revenue_yoy=revenue_yoy,
                netprofit_yoy=netprofit_yoy,
                single_quarter_netprofit_yoy=single_quarter_netprofit_yoy,
                gross_margin=gross_margin,
                roe=roe,
                debt_to_assets=debt_to_assets,
                current_ratio=current_ratio,
                quick_ratio=quick_ratio,
                inventory_yoy=inventory_yoy,
                accounts_receiv_yoy=accounts_receiv_yoy,
                ocf_to_profit_ratio=ocf_to_profit_ratio,
                growth_score=growth_score,
                quality_score=quality_score,
                risk_score=risk_score,
                cashflow_quality_score=cashflow_quality_score,
            )
            tags = diagnostics['tags']
            strengths = diagnostics['strengths']
            risks = diagnostics['risks']
            watch_points = diagnostics['watch_points']
            warning_flags = diagnostics['warning_flags']

            if latest_cash_div_tax is not None:
                tags.append('有分红记录')
                strengths.append(f'最近分红每股派息 {latest_cash_div_tax:.4f} 元（税前），进度 {latest_div_proc or "NA"}。')
            if dividend_years is not None and dividend_years >= 3:
                strengths.append(f'本地已同步到 {dividend_years} 个年度的分红记录，可继续评估分红稳定性。')
            if audit_result:
                if audit_risk_score is not None and audit_risk_score >= 0.6:
                    tags.append('审计风险需关注')
                    risks.append(f'最近审计意见为「{audit_result}」，需重点关注报表可信度。')
                    warning_flags.append('AUDIT_RISK')
                else:
                    strengths.append(f'最近审计意见为「{audit_result}」，暂无明显审计意见风险。')
            if next_report_pre_date:
                watch_points.append(
                    f'下一次财报披露计划：{self._fmt_period(next_report_end_date)} 预计 {self._fmt_date(next_report_pre_date)} 披露。'
                )
                if days_to_disclosure is not None and 0 <= days_to_disclosure <= 30:
                    tags.append('临近财报披露')
                    warning_flags.append('NEAR_DISCLOSURE_DATE')
            if disclosure_changed_flag:
                watch_points.append('财报披露计划日期与实际披露日期存在变化，建议关注披露节奏变化。')
                warning_flags.append('DISCLOSURE_DATE_CHANGED')

            # de-duplicate after adding dividend/audit/disclosure diagnostics
            tags = list(dict.fromkeys([x for x in tags if x]))
            strengths = list(dict.fromkeys([x for x in strengths if x]))
            risks = list(dict.fromkeys([x for x in risks if x]))
            watch_points = list(dict.fromkeys([x for x in watch_points if x]))
            warning_flags = list(dict.fromkeys([x for x in warning_flags if x]))

            summary_short = self._build_summary_short(
                growth_score,
                quality_score,
                risk_score,
                revenue_yoy,
                netprofit_yoy,
                single_quarter_netprofit_yoy,
                risks=risks,
            )
            summary_long = self._build_summary_long(
                revenue=revenue,
                revenue_yoy=revenue_yoy,
                netprofit=netprofit,
                netprofit_yoy=netprofit_yoy,
                ocf=ocf,
                gross_margin=gross_margin,
                roe=roe,
                debt_to_assets=debt_to_assets,
                current_ratio=current_ratio,
                quick_ratio=quick_ratio,
                total_assets=total_assets,
                total_liab=total_liab,
                inventory=inventory,
                accounts_receiv=accounts_receiv,
                ocf_to_profit_ratio=ocf_to_profit_ratio,
                single_quarter_revenue=single_quarter_revenue,
                single_quarter_revenue_yoy=single_quarter_revenue_yoy,
                single_quarter_netprofit=single_quarter_netprofit,
                single_quarter_netprofit_yoy=single_quarter_netprofit_yoy,
                inventory_yoy=inventory_yoy,
                accounts_receiv_yoy=accounts_receiv_yoy,
                growth_score=growth_score,
                quality_score=quality_score,
                risk_score=risk_score,
                cashflow_quality_score=cashflow_quality_score,
                strengths=strengths,
                risks=risks,
                watch_points=watch_points,
            )

            # The snapshot is a mixed view known at this cutoff. Dating it by
            # the first report would backdate later announcements into history.
            trade_date = pd.to_datetime(as_of_date).date()
            end_date = None
            for candidate in (income.get('end_date'), ind.get('end_date'), bs.get('end_date'), cf.get('end_date')):
                if pd.notna(candidate):
                    end_date = pd.to_datetime(candidate).date()
                    break
            ann_date = None
            for candidate in (income.get('ann_date'), ind.get('ann_date'), ex.get('ann_date'), fc.get('ann_date')):
                if pd.notna(candidate):
                    ann_date = pd.to_datetime(candidate).date()
                    break

            rows.append({
                'symbol': symbol,
                'trade_date': trade_date,
                'end_date': end_date,
                'ann_date': ann_date,
                'revenue': revenue,
                'revenue_yoy': revenue_yoy,
                'netprofit': netprofit,
                'netprofit_yoy': netprofit_yoy,
                'deducted_netprofit': deducted_netprofit,
                'deducted_netprofit_yoy': deducted_netprofit_yoy,
                'ocf': ocf,
                'ocf_to_profit_ratio': ocf_to_profit_ratio,
                'gross_margin': gross_margin,
                'roe': roe,
                'roe_dt': roe_dt,
                'debt_to_assets': debt_to_assets,
                'current_ratio': current_ratio,
                'quick_ratio': quick_ratio,
                'total_assets': total_assets,
                'total_liab': total_liab,
                'inventory': inventory,
                'inventory_yoy': inventory_yoy,
                'accounts_receiv': accounts_receiv,
                'accounts_receiv_yoy': accounts_receiv_yoy,
                'single_quarter_revenue': single_quarter_revenue,
                'single_quarter_revenue_yoy': single_quarter_revenue_yoy,
                'single_quarter_netprofit': single_quarter_netprofit,
                'single_quarter_netprofit_yoy': single_quarter_netprofit_yoy,
                'cashflow_quality_score': cashflow_quality_score,
                'forecast_end_date': forecast_end_date,
                'forecast_ann_date': forecast_ann_date,
                'forecast_type': forecast_type,
                'forecast_netprofit_min': forecast_netprofit_min,
                'forecast_netprofit_max': forecast_netprofit_max,
                'forecast_change_min': forecast_change_min,
                'forecast_change_max': forecast_change_max,
                'forecast_unit': forecast_unit,
                'express_end_date': express_end_date,
                'express_ann_date': express_ann_date,
                'express_revenue': express_revenue,
                'express_netprofit': express_netprofit,
                'latest_div_proc': latest_div_proc,
                'latest_cash_div_tax': latest_cash_div_tax,
                'latest_cash_div_tax_after': latest_cash_div_tax_after,
                'latest_record_date': latest_record_date,
                'latest_ex_date': latest_ex_date,
                'latest_pay_date': latest_pay_date,
                'dividend_years': dividend_years,
                'audit_result': audit_result,
                'audit_agency': audit_agency,
                'audit_fees': audit_fees,
                'audit_sign': audit_sign,
                'audit_risk_flag': audit_risk_flag,
                'audit_risk_score': audit_risk_score,
                'next_report_end_date': next_report_end_date,
                'next_report_pre_date': next_report_pre_date,
                'next_report_actual_date': next_report_actual_date,
                'days_to_disclosure': days_to_disclosure,
                'disclosure_changed_flag': disclosure_changed_flag,
                'quality_score': quality_score,
                'growth_score': growth_score,
                'value_score': value_score,
                'financial_risk_score': risk_score,
                'summary_short': summary_short,
                'summary_long': summary_long,
                'tags_json': _json_list(tags),
                'warning_flags_json': _json_list(warning_flags),
                'strengths_json': _json_list(strengths),
                'risks_json': _json_list(risks),
                'watch_points_json': _json_list(watch_points),
                'snapshot_version': 'v5.0-asof',
            })
        result = pd.DataFrame(rows, columns=SNAPSHOT_COLUMNS)
        if symbols:
            self.repo.replace_symbols('fundamental_snapshot', result, symbols)
        else:
            self.repo.replace_table('fundamental_snapshot', result)
        return result

    def get_stock_snapshot(self, symbol: str, as_of_date: str | None = None) -> dict[str, Any]:
        symbol = str(symbol).zfill(6)
        sql = 'SELECT * FROM fundamental_snapshot WHERE symbol = ?'
        params: list[Any] = [symbol]
        if as_of_date:
            sql += ' AND trade_date <= ?'
            params.append(as_of_date)
        sql += ' ORDER BY trade_date DESC NULLS LAST LIMIT 1'
        df = self.repo.query_df(sql, params)
        if df.empty:
            raise ValueError(f'no fundamental snapshot for {symbol}')
        row = df.iloc[0].to_dict()
        for json_col, out_col in (
            ('tags_json', 'tags'),
            ('warning_flags_json', 'warning_flags'),
            ('strengths_json', 'strengths'),
            ('risks_json', 'risks'),
            ('watch_points_json', 'watch_points'),
        ):
            try:
                row[out_col] = json.loads(row.get(json_col) or '[]')
            except Exception:
                row[out_col] = []
        return row

    def _build_explain_answer(self, snap: dict[str, Any], question: str) -> str:
        answer_parts = [str(snap.get('summary_short') or '').strip()]
        q = question or ''
        if '增长' in q or '成长' in q:
            answer_parts.append(
                f"成长侧：成长分 {self._fmt_score(snap.get('growth_score'))}，"
                f"营收同比 {self._fmt_pct(snap.get('revenue_yoy'))}，"
                f"单季净利同比 {self._fmt_pct(snap.get('single_quarter_netprofit_yoy'))}。"
            )
        if '质量' in q:
            answer_parts.append(
                f"质量侧：质量分 {self._fmt_score(snap.get('quality_score'))}，"
                f"毛利率 {self._fmt_pct(snap.get('gross_margin'))}，"
                f"ROE {self._fmt_pct(snap.get('roe'))}。"
            )
        if '风险' in q or '负债' in q:
            answer_parts.append(
                f"风险侧：财务风险分 {self._fmt_score(snap.get('financial_risk_score'))}（越高风险越高），"
                f"资产负债率 {self._fmt_pct(snap.get('debt_to_assets'))}，"
                f"速动比率 {self._fmt_ratio(snap.get('quick_ratio'))}。"
            )
        if '存货' in q or '应收' in q:
            answer_parts.append(
                f"营运侧：存货 {self._fmt_money_yuan(snap.get('inventory'))}，同比 {self._fmt_pct(snap.get('inventory_yoy'))}；"
                f"应收账款 {self._fmt_money_yuan(snap.get('accounts_receiv'))}，同比 {self._fmt_pct(snap.get('accounts_receiv_yoy'))}。"
            )
        if '现金流' in q:
            answer_parts.append(
                f"现金流侧：经营现金流 {self._fmt_money_yuan(snap.get('ocf'))}，"
                f"经营现金流/利润比 {self._fmt_ratio(snap.get('ocf_to_profit_ratio'))}，"
                f"现金流质量分 {self._fmt_score(snap.get('cashflow_quality_score'))}。"
            )
        if '分红' in q or '股息' in q or '派息' in q:
            answer_parts.append(
                f"分红侧：最近分红进度 {snap.get('latest_div_proc') or 'NA'}，"
                f"每股现金分红 {self._fmt_ratio(snap.get('latest_cash_div_tax'))} 元（税前），"
                f"除权除息日 {self._fmt_date(snap.get('latest_ex_date'))}，派息日 {self._fmt_date(snap.get('latest_pay_date'))}。"
            )
        if '审计' in q or '报表' in q:
            answer_parts.append(
                f"审计侧：最近审计意见 {snap.get('audit_result') or 'NA'}，"
                f"审计机构 {snap.get('audit_agency') or 'NA'}，"
                f"审计风险标记 {snap.get('audit_risk_flag') or 'NA'}。"
            )
        if '披露' in q or '财报' in q or '日历' in q:
            answer_parts.append(
                f"披露日历：下一报告期 {self._fmt_period(snap.get('next_report_end_date'))}，"
                f"预计披露日 {self._fmt_date(snap.get('next_report_pre_date'))}，"
                f"距离披露 {snap.get('days_to_disclosure') if snap.get('days_to_disclosure') is not None else 'NA'} 天。"
            )
        forecast_line = self._format_forecast_line(snap)
        if forecast_line:
            answer_parts.append(forecast_line)
        express_line = self._format_express_line(snap)
        if express_line:
            answer_parts.append(express_line)
        return ' '.join([part for part in answer_parts if part]).strip()

    def explain_stock(
        self,
        symbol: str,
        question: str,
        as_of_date: str | None = None,
        include_snapshot: bool = False,
    ) -> dict[str, Any]:
        snap = self.get_stock_snapshot(symbol, as_of_date=as_of_date)
        risk_score = _safe_float(snap.get('financial_risk_score'))
        data = {
            'symbol': symbol,
            'question': question,
            'answer': self._build_explain_answer(snap, question),
            'summary': snap.get('summary_short'),
            'tags': snap.get('tags', []),
            'strengths': (snap.get('strengths') or [])[:5],
            'risks': (snap.get('risks') or [])[:5],
            'watch_points': (snap.get('watch_points') or [])[:5],
            'warning_flags': snap.get('warning_flags', []),
            'scores': {
                'growth_score': snap.get('growth_score'),
                'quality_score': snap.get('quality_score'),
                'cashflow_quality_score': snap.get('cashflow_quality_score'),
                'value_score': snap.get('value_score'),
                'financial_risk_score': snap.get('financial_risk_score'),
                'financial_safety_score': None if risk_score is None else round(1.0 - risk_score, 4),
            },
            'forecast': {
                'line': self._format_forecast_line(snap),
                'end_date': self._fmt_date(snap.get('forecast_end_date')),
                'ann_date': self._fmt_date(snap.get('forecast_ann_date')),
                'type': snap.get('forecast_type'),
                'netprofit_min_display': self._fmt_money_wanyuan(snap.get('forecast_netprofit_min')),
                'netprofit_max_display': self._fmt_money_wanyuan(snap.get('forecast_netprofit_max')),
                'change_min': snap.get('forecast_change_min'),
                'change_max': snap.get('forecast_change_max'),
                'unit': snap.get('forecast_unit'),
            },
            'express': {
                'included_in_answer': bool(self._format_express_line(snap)),
                'line': self._format_express_line(snap),
                'end_date': self._fmt_date(snap.get('express_end_date')),
                'ann_date': self._fmt_date(snap.get('express_ann_date')),
            },
            'dividend': {
                'latest_div_proc': snap.get('latest_div_proc'),
                'latest_cash_div_tax': snap.get('latest_cash_div_tax'),
                'latest_cash_div_tax_after': snap.get('latest_cash_div_tax_after'),
                'latest_record_date': self._fmt_date(snap.get('latest_record_date')),
                'latest_ex_date': self._fmt_date(snap.get('latest_ex_date')),
                'latest_pay_date': self._fmt_date(snap.get('latest_pay_date')),
                'dividend_years': snap.get('dividend_years'),
            },
            'audit': {
                'audit_result': snap.get('audit_result'),
                'audit_agency': snap.get('audit_agency'),
                'audit_fees': snap.get('audit_fees'),
                'audit_sign': snap.get('audit_sign'),
                'audit_risk_flag': snap.get('audit_risk_flag'),
                'audit_risk_score': snap.get('audit_risk_score'),
            },
            'disclosure': {
                'next_report_end_date': self._fmt_date(snap.get('next_report_end_date')),
                'next_report_pre_date': self._fmt_date(snap.get('next_report_pre_date')),
                'next_report_actual_date': self._fmt_date(snap.get('next_report_actual_date')),
                'days_to_disclosure': snap.get('days_to_disclosure'),
                'disclosure_changed_flag': snap.get('disclosure_changed_flag'),
            },
        }
        if include_snapshot:
            data['snapshot'] = snap
        return data

    def export_schema(self) -> None:
        self.repo.export_catalog(self.paths.schema_dir)
