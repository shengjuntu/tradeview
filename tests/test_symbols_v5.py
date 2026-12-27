import pytest

from trade_view.common.symbols import normalize_ts_code, normalize_symbol, to_baostock_code
from trade_view.data.providers import _to_ts_code as market_code
from trade_view.fundamentals.adapters import _to_ts_code as finance_code
from trade_view.company_graph.adapters import TushareCompanyGraphAdapter, CninfoAnnouncementAdapter
from trade_view.shortline.limit_up.daban import normalize_ts_code as shortline_code


@pytest.mark.parametrize("value,expected", [
    ("600000", "600000.SH"), ("000001", "000001.SZ"),
    ("300001", "300001.SZ"), ("430047", "430047.BJ"),
    ("830001", "830001.BJ"), ("920001", "920001.BJ"),
    (" 920001.bj ", "920001.BJ"), ("000001.SH", "000001.SH"),
])
def test_canonical_identifier_shared_across_adapters(value, expected):
    for normalize in (normalize_ts_code, market_code, finance_code,
                      TushareCompanyGraphAdapter._to_ts_code,
                      CninfoAnnouncementAdapter._to_ts_code, shortline_code):
        assert normalize(value) == expected
        assert normalize(expected) == expected
    assert normalize_symbol(value) == expected[:6]
    assert to_baostock_code(value) == expected[-2:].lower() + "." + expected[:6]


@pytest.mark.parametrize("value", ["", "../600000", "600000.SH/../../x", "abc", "1234567", "60000", "600000.US", "600000.SH,000001.SZ"])
def test_invalid_identifier_rejected(value):
    with pytest.raises(ValueError):
        normalize_ts_code(value)
