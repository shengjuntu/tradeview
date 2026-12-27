import pandas as pd
import pytest

from trade_view.collection.repository import CollectionRepository
from trade_view.collection.stock_read import StockRead


@pytest.fixture
def quotes(tmp_path):
    repo = CollectionRepository(tmp_path)
    yield StockRead(repo, tmp_path)
    repo.close()


def add_day(read, day, *codes, **fields):
    frame = pd.DataFrame([{'ts_code': code, 'trade_date': day, 'open': 10, 'high': 11,
                           'low': 9, 'close': 10, 'vol': 0, 'amount': 1, **fields} for code in codes])
    read.repo.upsert('daily', frame, {'trade_date': day}, 'test')


def legacy(read, dates, **fields):
    path = read.root / 'daily' / '000001.parquet'
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([{'trade_date': day, 'ts_code': '000001.SZ', 'name': '平安银行',
                   'open': 9, 'high': 11, 'low': 9, 'close': 10, **fields}
                  for day in dates]).to_parquet(path)
    return path


def test_physical_coverage_includes_partial_days_excludes_manifest_and_legacy(quotes):
    assert quotes.overview()['total_rows'] == 0
    quotes.repo.record_partition('daily', {'trade_date': '20260403'}, 'success', rows=100)
    add_day(quotes, '20260401', '000001.SZ', '600001.SH')
    add_day(quotes, '20260402', '000001.SZ')
    legacy(quotes, ['20260401', '20260402'])
    assert quotes.overview() == {
        'first_date': '20260401', 'latest_date': '20260402', 'total_rows': 3,
        'stock_count': 2, 'latest_stock_count': 1,
        'recent_days': [{'trade_date': '20260402', 'stock_count': 1},
                        {'trade_date': '20260401', 'stock_count': 2}], 'legacy_file_count': 1}
    # A committed replacement must be visible immediately even with the old manifest.
    add_day(quotes, '20260402', '000001.SZ', '600001.SH')
    assert quotes.overview()['latest_stock_count'] == 2


def test_canonical_candles_recent_valid_sorted_nullable_units_and_qualified_id(quotes):
    for day in ('20260401', '20260402', '20260403'):
        add_day(quotes, day, '000001.SZ', '600001.SH', vol=3 if day == '20260402' else None)
    add_day(quotes, '20260407', '000001.SZ', low=20)
    result = quotes.candles('000001', 2)
    assert [b['trade_date'] for b in result['items']] == ['20260402', '20260403']
    assert (result['items'][0]['volume'], result['items'][0]['amount']) == (300, 1000)
    assert result['items'][1]['volume'] is None
    assert result['invalid_rows'] == 1 and result['warnings']
    assert quotes.candles('000001.SH')['available_sources'] == []
    assert quotes.candles('000001.SH')['items'] == []
    assert quotes.candles('000001', source='legacy')['items'] == []
    with pytest.raises(ValueError):
        quotes.candles('../foo')


def test_symbol_search_exact_leading_zero_name_master_only_and_overlap(quotes):
    add_day(quotes, '20260401', '000001.SZ', '600001.SH')
    legacy(quotes, ['20260401'])
    # Name is available from the individual history even without a stock master.
    assert quotes.candles('000001')['name'] == '平安银行'
    assert quotes.symbols('平安')['items'] == [{'ts_code': '000001.SZ', 'name': '平安银行', 'source': 'canonical'}]
    for code, name in [('600001.SH', '银行测试'), ('000002.SZ', '清单孤项')]:
        quotes.repo.upsert('stock_basic', pd.DataFrame([{'ts_code': code, 'name': name}]), {'ts_code': code}, 'test')
    assert [row['ts_code'] for row in quotes.symbols('银行')['items']] == ['000001.SZ', '600001.SH']
    assert quotes.symbols('清单孤项')['items'] == []
    assert quotes.symbols('000001')['items'][0]['source'] == 'canonical'
    assert len(quotes.symbols('', 1)['items']) == 1


def test_series_are_separate_and_old_dates_gaps_unknown_units_and_zeros_preserved(quotes):
    legacy(quotes, [20260330, 20260331, 20260407, 20260407], volume=0, amount=0)
    add_day(quotes, '20260408', '000001.SZ')
    assert quotes.candles('000001')['available_sources'] == ['canonical', 'legacy']
    assert quotes.candles('000001')['items'][0]['trade_date'] == '20260408'
    bars = quotes.candles('000001', source='legacy')
    assert [bar['trade_date'] for bar in bars['items']] == ['20260330', '20260331']
    assert bars['name'] == '平安银行'
    assert bars['invalid_rows'] == 2
    assert bars['items'][0]['volume'] == 0 and bars['items'][0]['amount'] == 0
    assert bars['adjustment'] == 'unknown' and bars['volume_unit'] == 'unknown' and bars['warnings']
    assert quotes.candles('000001.SH', source='legacy')['available_sources'] == []


def test_legacy_unreadable_or_mixed_not_reported_as_no_data(quotes):
    path = legacy(quotes, ['20260401', '20260402'], provider='akshare', adjustment='qfq')
    frame = pd.read_parquet(path)
    frame.loc[0, 'adjustment'] = 'hfq'
    frame.to_parquet(path)
    with pytest.raises(ValueError, match='复权'):
        quotes.candles('000001')
    path.write_bytes(b'corrupt')
    assert quotes.symbols('000001')['items'][0]['source'] == 'legacy'
    with pytest.raises(ValueError, match='无法读取'):
        quotes.candles('000001')
    path.unlink()
    assert quotes.overview()['legacy_file_count'] == 0


def test_legacy_stock_list_names_and_stable_sort(quotes):
    legacy(quotes, ['20260401'])
    pd.DataFrame([{'symbol': '000001', 'name': '测试一'}, {'symbol': '000002', 'name': '测试二'}]).to_parquet(
        quotes.root / 'stock_list_akshare.parquet')
    assert quotes.symbols('测试')['items'] == [{'ts_code': '000001.SZ', 'name': '测试一', 'source': 'legacy'}]


def test_market_quotes_latest_exact_day_and_paging_with_nullable_units(quotes):
    assert quotes.quotes()['trade_date'] is None
    assert quotes.quotes(date='2026-04-05')['items'] == []
    add_day(quotes, '20260401', '000001.SZ', '600001.SH')
    add_day(quotes, '20260402', '000001.SZ', '600001.SH', '600009.SH', pct_chg=-2.5, vol=0, amount=None)
    result = quotes.quotes(limit=1, offset=1)
    assert (result['trade_date'], result['dates'], result['total']) == ('20260402', ['20260402', '20260401'], 3)
    assert result['items'] == [{'ts_code': '600001.SH', 'name': '600001', 'trade_date': '20260402',
                                'open': 10, 'high': 11, 'low': 9, 'close': 10, 'pct_chg': -2.5,
                                'volume': 0, 'amount': None}]
    assert quotes.quotes(date='2026-04-01', q='6000')['total'] == 1
    closed = quotes.quotes(date='2026-04-05')
    assert closed['trade_date'] == '20260405' and closed['total'] == 0 and closed['items'] == []
    assert quotes.quotes(offset=100)['total'] == 3 and quotes.quotes(offset=100)['items'] == []
    with pytest.raises(ValueError):
        quotes.quotes(date='20260230')


def test_market_quotes_search_stock_name_and_older_reference_name(quotes):
    add_day(quotes, '20260401', '000001.SZ', '600001.SH', vol=2, amount=5)
    legacy(quotes, ['20260401'])
    quotes.repo.upsert('stock_basic', pd.DataFrame([{'ts_code': '600001.SH', 'name': '测试股份'}]),
                       {'ts_code': '600001.SH'}, 'test')
    assert quotes.quotes(q='平安')['items'][0]['ts_code'] == '000001.SZ'
    row = quotes.quotes(q='股份')['items'][0]
    assert (row['name'], row['volume'], row['amount']) == ('测试股份', 200, 5000)
    assert quotes.quotes(q='%')['items'] == []
