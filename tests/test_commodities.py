from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade_view.server.routes import commodities


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv('TRADE_VIEW_PRICEDB_BASE_URL', raising=False)
    monkeypatch.delenv('TRADE_VIEW_NEWS2DOUYIN_PUBLIC_URL', raising=False)
    app = FastAPI()
    app.state.cfg = SimpleNamespace(raw={})
    app.include_router(commodities.router, prefix='/api/v1/commodities')
    return TestClient(app, base_url='http://example.test/api/v1/commodities/')


def row(code='CU', field='close', source='ak.fut', freq='D', unit='元'):
    return {'series_id': f'{source}:{code}.{field}', 'code': code, 'source': source, 'field': field,
            'freq': freq, 'name': f'{code} price', 'unit': unit}


def test_catalog_identity_search_mapping_and_limit(client, monkeypatch):
    catalog = [row(), row(code='CU2'), row(source='ak.spot', field='basis'),
               row(code='copper', field='monthly', source='wb', freq='M', unit='USD/mt')]
    monkeypatch.setattr(commodities, '_read', lambda path, filters: catalog[:filters['limit']])
    monkeypatch.setenv('TRADE_VIEW_NEWS2DOUYIN_PUBLIC_URL', 'https://news.example.org')
    data = client.get('series', params={'product_id': 'copper'}).json()['data']
    assert [r['series_id'] for r in data['items']] == ['ak.fut:CU.close', 'ak.spot:CU.basis', 'wb:copper.monthly']
    assert data['events_url'] == 'https://news.example.org/commodities/copper/events'
    limited = client.get('series', params={'product_id': 'copper', 'limit': 1}).json()['data']
    assert len(limited['items']) == 1 and limited['truncated']
    filtered = client.get('series', params={'product_id': 'copper', 'source': 'wb', 'q': 'MONTHLY'}).json()['data']
    assert filtered['items'][0]['unit'] == 'USD/mt' and filtered['items'][0]['freq'] == 'M'
    generic = client.get('series', params={'limit': 1}).json()['data']
    assert generic['truncated'] and generic['events_url'] is None


def test_new_mapping_without_code_changes_and_no_fake_series(client, monkeypatch):
    client.app.state.cfg.raw['commodities'] = {'products': {'aluminum': ['ak.fut:AL'], 'no-quote': []}}
    def get(path, params):
        assert path == '/api/series' and params['source'] == 'ak.fut' and params['q'] == 'ak.fut:AL.'
        return [row(code='AL')]
    monkeypatch.setattr(commodities, '_read', get)
    assert client.get('series?product_id=aluminum').json()['data']['items'][0]['series_id'] == 'ak.fut:AL.close'
    assert client.get('series?product_id=no-quote').json()['data']['items'] == []
    monkeypatch.setenv('TRADE_VIEW_NEWS2DOUYIN_PUBLIC_URL', 'https://news.example.org')
    unmapped = client.get('series?product_id=undiscovered').json()['data']
    assert unmapped['items'] == [] and unmapped['mapping_state'] == 'unmapped'
    assert unmapped['events_url'] == 'https://news.example.org/commodities/undiscovered/events'
    assert client.get('series?product_id=bad.id').status_code == 422


PARAMS = {'series_id': 'ak.fut:CU.close', 'start': '2024-01-01', 'end': '2024-01-05'}


def mock_wide(monkeypatch, wide):
    def read(path, params):
        if path == '/api/series':
            assert params['q'] == PARAMS['series_id'] and params['source'] == 'ak.fut'
            return [row()]
        assert path == '/api/wide' and params == {'ids': PARAMS['series_id'], 'start': PARAMS['start'],
                                                 'end': PARAMS['end'], 'align': 'raw', 'transform': 'none'}
        return wide
    monkeypatch.setattr(commodities, '_read', read)


def test_native_values_keep_zeros_nulls_and_absent_dates(client, monkeypatch):
    mock_wide(monkeypatch, {'dates': ['2024-01-01', '2024-01-03', '2024-01-05'],
                            'series': [{'id': PARAMS['series_id'], 'data': [0, None, 1.23]}]})
    data = client.get('observations', params=PARAMS).json()['data']
    assert data['vintage'] == 'latest' and data['availability'] == 'available'
    assert data['items'] == [{'date': '2024-01-01', 'value': 0}, {'date': '2024-01-03', 'value': None},
                             {'date': '2024-01-05', 'value': 1.23}]
    mock_wide(monkeypatch, {'dates': [], 'series': []})
    assert client.get('observations', params=PARAMS).json()['data']['availability'] == 'no_data'
    monkeypatch.setattr(commodities, '_read', lambda *args: [])
    assert client.get('observations', params=PARAMS).status_code == 404


@pytest.mark.parametrize('response', [None, {'dates': ['2024-01-01'], 'series': []},
    {'dates': ['2024-01-02'], 'series': [{'id': PARAMS['series_id'], 'data': []}]},
    {'dates': ['2024-01-01'], 'series': [{'id': 'wb:wrong.monthly', 'data': [5]}]},
    {'dates': ['2024-01-06'], 'series': [{'id': PARAMS['series_id'], 'data': [5]}]},
    {'dates': ['2024-01-05'], 'series': [{'id': PARAMS['series_id'], 'data': ['bad']}]},
])
def test_invalid_upstream_data(client, monkeypatch, response):
    mock_wide(monkeypatch, response)
    assert client.get('observations', params=PARAMS).status_code == 502


def test_invalid_queries_and_disabled_source(client, monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_PRICEDB_BASE_URL", "invalid-address")
    for overrides in ({'as_of': '2024-01-05'}, {'vintage': 'as_of'}, {'end': '2023-01-05'},
                      {'end': '2036-01-01'}, {'series_id': 'CU,AU'}, {'start': 'not a date'}):
        assert client.get('observations', params={**PARAMS, **overrides}).status_code == 422
    assert client.get('series?as_of=2024-01-05').status_code == 422
    assert client.get('series?product_id=copper').status_code == 503
    assert client.get('observations', params=PARAMS).status_code == 503


@pytest.mark.parametrize(('upstream_error', 'status'), [(commodities.requests.Timeout, 504),
                                                     (commodities.requests.ConnectionError, 502)])
def test_upstream_error_is_distinct_from_empty_observations(client, monkeypatch, upstream_error, status):
    monkeypatch.setenv('TRADE_VIEW_PRICEDB_BASE_URL', 'https://prices.example.org')

    def fail(session, url, **options):
        assert url == 'https://prices.example.org/api/series'
        assert options['allow_redirects'] is False and not session.trust_env
        assert not options['headers'].get('X-API-Key')
        raise upstream_error()

    monkeypatch.setattr(commodities.requests.Session, 'get', fail)
    assert client.get('series?q=anything').status_code == status


@pytest.mark.parametrize('settings', [None, 'bad', {'products': None}])
def test_invalid_mapping_configuration_is_isolated_from_generic_catalog(client, monkeypatch, settings):
    client.app.state.cfg.raw['commodities'] = settings
    monkeypatch.setattr(commodities, '_read', lambda *args: [row()])
    assert client.get('series?product_id=copper').status_code == 503
    assert client.get('series').json()['data']['items'][0]['series_id'] == 'ak.fut:CU.close'


def test_invalid_catalog_dates(client, monkeypatch):
    monkeypatch.setattr(commodities, '_read', lambda *args: [{**row(), 'last_date': 'not a date'}])
    assert client.get('series').status_code == 502
