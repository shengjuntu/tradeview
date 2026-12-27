from trade_view.comtrade.services.comtrade_client import ComtradeClient

from requests import Response


def fake_response():
    response = Response()
    response.status_code = 200
    response._content = b'{"count": 1, "data": [{"reporterCode": 156}]}'
    response._content_consumed = True
    return response


def test_availability_uses_public_monthly_endpoint(monkeypatch):
    client = ComtradeClient()
    seen = {}
    def fake_get(url, params=None, timeout=None, stream=False):
        assert stream
        seen.update(url=url, params=params or {}, timeout=timeout)
        return fake_response()
    monkeypatch.setattr(client.session, "get", fake_get)
    result = client.get_availability("HS")
    assert result["count"] == 1
    assert seen["url"].endswith("/public/v1/getDA/C/M/HS")


def test_trade_data_uses_key_header_and_keeps_partner_detail(monkeypatch):
    client = ComtradeClient("example-subscription-key")
    seen = {}
    def fake_get(url, params=None, timeout=None, stream=False):
        assert stream
        seen.update(url=url, params=params or {}, headers=dict(client.session.headers))
        return fake_response()
    monkeypatch.setattr(client.session, "get", fake_get)
    client.get_trade_data(156, "202401", "HS")
    assert seen["url"].endswith("/data/v1/get/C/M/HS")
    assert seen["headers"]["Ocp-Apim-Subscription-Key"] == "example-subscription-key"
    assert "partnerCode" not in seen["params"]
    assert "cmdCode" not in seen["params"]
    assert seen["params"]["maxRecords"] == 50000
