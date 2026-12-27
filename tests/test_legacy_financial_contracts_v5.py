from types import SimpleNamespace

import pandas as pd
import pytest

from trade_view.fundamentals.adapters import TushareFinancialDataAdapter, IncompleteFinancialResponse


def _adapter(name, rows):
    calls = []
    def invoke(**params):
        calls.append(params)
        return rows.copy() if isinstance(rows, pd.DataFrame) else rows
    adapter = TushareFinancialDataAdapter.__new__(TushareFinancialDataAdapter)
    adapter.pro = SimpleNamespace(**{name: invoke})
    return adapter, calls


@pytest.mark.parametrize('method,api', [('fetch_income', 'income'), ('fetch_balancesheet', 'balancesheet'),
                                      ('fetch_cashflow', 'cashflow'), ('fetch_indicator', 'fina_indicator'),
                                      ('fetch_forecast', 'forecast'), ('fetch_express', 'express'),
                                      ('fetch_fina_audit', 'fina_audit')])
def test_official_range_params_are_forwarded(method, api):
    rows = pd.DataFrame([{'ts_code': '920001.BJ', 'ann_date': '20260420', 'end_date': '20251231', 'native_metric': 123.4}])
    adapter, calls = _adapter(api, rows)
    result = getattr(adapter, method)('920001', '2025-01-01', '20261231')
    assert calls == [{'ts_code': '920001.BJ', 'start_date': '20250101', 'end_date': '20261231'}]
    pd.testing.assert_frame_equal(result, rows)


@pytest.mark.parametrize('method,api,cap', [('fetch_indicator', 'fina_indicator', 100),
                                          ('fetch_forecast', 'forecast', 3500),
                                          ('fetch_dividend', 'dividend', 2000),
                                          ('fetch_disclosure_date', 'disclosure_date', 6000)])
def test_documented_cap_detected_before_local_filtering(method, api, cap):
    # All rows lie outside the requested range. Filtering first would conceal
    # truncation and wrongly report a complete empty response.
    rows = pd.DataFrame([{'ts_code': '920001.BJ', 'ann_date': '20200101', 'pre_date': '20200101'}] * cap)
    adapter, _ = _adapter(api, rows)
    with pytest.raises(IncompleteFinancialResponse, match=f'{cap}-row limit'):
        getattr(adapter, method)('920001', '20260101', '20261231')


@pytest.mark.parametrize('method,api,field', [('fetch_dividend', 'dividend', 'ann_date'),
                                            ('fetch_disclosure_date', 'disclosure_date', 'pre_date')])
def test_exact_date_only_apis_do_not_receive_range_arguments(method, api, field):
    rows = pd.DataFrame([{'ts_code': '920001.BJ', field: '20260420', 'end_date': '20251231', 'native_metric': 12}])
    adapter, calls = _adapter(api, rows)
    result = getattr(adapter, method)('920001', '20260401', '20260430')
    assert calls == [{'ts_code': '920001.BJ'}]
    pd.testing.assert_frame_equal(result, rows)


def test_optional_date_filter_does_not_fall_back_to_report_period():
    rows = pd.DataFrame([{'ts_code': '920001.BJ', 'end_date': '20251231'}])
    adapter, _ = _adapter('dividend', rows)
    with pytest.raises(ValueError, match='ann_date'):
        adapter.fetch_dividend('920001', '20250101', '20261231')


@pytest.mark.parametrize('start,end', [('20260101', '20250101'), ('garbage', '20260101'), ('20260230', None)])
def test_invalid_range_rejected_before_upstream_call(start, end):
    adapter, calls = _adapter('income', pd.DataFrame())
    with pytest.raises(ValueError):
        adapter.fetch_income('920001', start, end)
    assert not calls


def test_none_upstream_response_not_treated_as_successful_empty():
    adapter, _ = _adapter('income', None)
    with pytest.raises(TypeError, match='non-DataFrame'):
        adapter.fetch_income('920001')


def test_stock_identity_is_checked_without_dropping_native_fields():
    adapter, _ = _adapter('income', pd.DataFrame([{'ts_code': '600000.SH', 'native': 1}]))
    with pytest.raises(ValueError, match='different stock'):
        adapter.fetch_income('920001')
