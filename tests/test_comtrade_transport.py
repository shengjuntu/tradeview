import gzip
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
import requests

from trade_view.comtrade.core.config import Settings, settings
from trade_view.comtrade.services import comtrade_client as transport
from trade_view.comtrade.services.comtrade_client import ComtradeAPIError, ComtradeClient


def response(status, payload=None, retry_after=None):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload).encode()
    result._content_consumed = True
    if retry_after is not None:
        result.headers["Retry-After"] = retry_after
    return result


def simulate(monkeypatch, client, outcomes):
    calls = []
    delays = []
    responses = iter(outcomes)

    def get(url, *, params, timeout, stream):
        assert stream
        calls.append((url, params, timeout))
        result = next(responses)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(client.session, "get", get)
    monkeypatch.setattr(transport.time, "sleep", delays.append)
    return calls, delays


def test_public_directory_retry_respects_delay_and_configured_timeout(monkeypatch):
    monkeypatch.setattr(settings, "comtrade_timeout_seconds", 220)
    monkeypatch.setattr(settings, "comtrade_http_attempts", 3)
    client = ComtradeClient()
    expected = {"data": [{"classificationCode": "H3", "classificationSearchCode": "HS"}]}
    calls, delays = simulate(monkeypatch, client, [
        requests.Timeout("idle"), response(429, retry_after="3"), response(200, expected)
    ])
    assert client.get_availability() == expected
    assert len(calls) == 3
    assert all(timeout == (30, 220) for _, _, timeout in calls)
    assert delays == [1, 3]


def test_directory_retries_are_bounded_even_if_response_is_truncated(monkeypatch):
    client = ComtradeClient()
    monkeypatch.setattr(settings, "comtrade_http_attempts", 2)
    damaged = response(200)
    damaged._content = b'{"data": ['
    calls, delays = simulate(monkeypatch, client, [damaged, damaged])
    with pytest.raises(ComtradeAPIError, match="JSON"):
        client.get_availability()
    assert len(calls) == 2
    assert delays == [1]


@pytest.mark.parametrize("status", [401, 403, 400, 404])
def test_nontransient_failures_do_not_retry(monkeypatch, status):
    client = ComtradeClient("valid-test-key")
    calls, delays = simulate(monkeypatch, client, [response(status)])
    with pytest.raises(ComtradeAPIError) as err:
        client.test_key()
    assert err.value.status_code == status
    assert err.value.retryable is False
    assert len(calls) == 1
    assert not delays


def test_key_test_also_charges_only_one_attempt_on_server_error(monkeypatch):
    client = ComtradeClient("test-key")
    calls, delays = simulate(monkeypatch, client, [response(503)])
    with pytest.raises(ComtradeAPIError) as error:
        client.test_key()
    assert error.value.retryable
    assert error.value.status_code == 503
    assert len(calls) == 1
    assert not delays


def test_long_quota_wait_is_passed_to_caller_without_blocking(monkeypatch):
    calls, delays = simulate(monkeypatch, client := ComtradeClient(), [
        response(429, retry_after="3600")
    ])
    with pytest.raises(ComtradeAPIError, match="3600") as err:
        client.get_availability()
    assert err.value.retry_after == 3600
    assert err.value.retryable
    assert len(calls) == 1
    assert not delays


def test_trade_requests_preserve_scope_and_leave_retries_to_queue(monkeypatch):
    monkeypatch.setattr(settings, "comtrade_max_records", 1000)
    client = ComtradeClient("example-key", timeout=240)
    calls, delays = simulate(monkeypatch, client, [requests.Timeout("read timed out")])
    with pytest.raises(ComtradeAPIError) as err:
        client.get_trade_data(694, "201602", "HS", "X", partner="0", commodity="01,0101")
    assert err.value.retryable
    assert len(calls) == 1
    url, params, timeout = calls[0]
    assert url.endswith("/data/v1/get/C/M/HS")
    assert params == {"reporterCode": 694, "period": "201602", "maxRecords": 1000,
                      "breakdownMode": "classic", "includeDesc": "true", "flowCode": "X",
                      "partnerCode": "0", "cmdCode": "01,0101"}
    assert timeout == (30, 240)
    assert not delays


def test_extended_breakdown_leaves_all_dimensions_unfiltered(monkeypatch):
    client = ComtradeClient("test-key")
    calls, _ = simulate(monkeypatch, client, [response(200, {"count": 0, "data": []})])
    client.get_trade_data(156, "202412", "HS", breakdown_mode="plus")
    params = calls[0][1]
    assert params["breakdownMode"] == "plus"
    assert not {"flowCode", "partnerCode", "partner2Code", "motCode", "customsCode", "cmdCode"} & params.keys()


def test_timeout_and_record_limit_have_environment_overrides(monkeypatch):
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_TIMEOUT_SECONDS", "270")
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_MAX_RECORDS", "5000")
    monkeypatch.setenv("TRADE_VIEW_COMTRADE_HTTP_ATTEMPTS", "1")
    conf = Settings(_env_file=None)
    assert (conf.comtrade_timeout_seconds, conf.comtrade_max_records, conf.comtrade_http_attempts) == (270, 5000, 1)


def test_retry_after_http_date():
    future = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert 298 <= transport._retry_after_seconds(format_datetime(future, usegmt=True)) <= 300
    assert transport._retry_after_seconds("invalid") is None


def test_http_directory_advertises_gzip_and_reads_compressed_json(monkeypatch):
    payload = {"count": 1, "data": [{"period": 201602, "totalRecords": 875}]}
    encodings = []

    class CompressedDirectory(BaseHTTPRequestHandler):
        def do_GET(self):
            encodings.append(self.headers.get("Accept-Encoding"))
            data = gzip.compress(json.dumps(payload).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), CompressedDirectory) as httpd:
        server = threading.Thread(target=httpd.handle_request, daemon=True)
        server.start()
        monkeypatch.setattr(settings, "comtrade_base_url", f"http://127.0.0.1:{httpd.server_port}")
        assert ComtradeClient(timeout=5).get_availability() == payload
        server.join(5)
        assert not server.is_alive()
    assert encodings == ["gzip, deflate"]
