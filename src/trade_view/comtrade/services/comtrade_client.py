"""HTTP access to the official UN Comtrade APIs."""

import json
import math
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import requests
from trade_view.comtrade.core.config import settings
from trade_view.comtrade.services.activity import report


class ComtradeAPIError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = True,
                 status_code: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after = retry_after


def _retry_after_seconds(value: str | None) -> int | None:
    if not value:
        return None
    try:
        if value.strip().isdecimal():
            return int(value.strip())
        deadline = parsedate_to_datetime(value)
        return max(0, math.ceil((deadline - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


class ComtradeClient:
    """Small HTTP client for the official UN Comtrade API."""
    def __init__(self, api_key: str | None = None, timeout: float | None = None):
        self.api_key = (api_key or "").strip()
        self.timeout = settings.comtrade_timeout_seconds if timeout is None else timeout
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Trade-View-ComtradeCollector",
            "Accept-Encoding": "gzip, deflate",
        })
        if self.api_key:
            self.session.headers["Ocp-Apim-Subscription-Key"] = self.api_key

    def _get(self, path: str, params: dict[str, Any] | None = None,
             authenticated: bool = False, attempts: int | None = None) -> dict:
        if authenticated and not self.api_key:
            raise ComtradeAPIError("尚未配置 UN Comtrade API Key。请先在系统设置中保存 API Key。",
                                   retryable=False)
        url = f"{settings.comtrade_base_url.rstrip('/')}/{path.lstrip('/')}"
        attempts = settings.comtrade_http_attempts if attempts is None else attempts
        for attempt in range(1, attempts):
            try:
                return self._get_once(url, params or {})
            except ComtradeAPIError as exc:
                delay = max(2 ** (attempt - 1), exc.retry_after or 0)
                if not exc.retryable or delay > 60:
                    raise
                time.sleep(delay)
        return self._get_once(url, params or {})

    def _get_once(self, url: str, params: dict[str, Any]) -> dict:
        timeout = (min(self.timeout, settings.comtrade_connect_timeout_seconds), self.timeout)
        report("requesting")
        try:
            with self.session.get(url, params=params, timeout=timeout, stream=True) as response:
                self._check_status(response)
                body = bytearray()
                report("receiving", received_bytes=0)
                for chunk in response.iter_content(chunk_size=8192):
                    if len(body) + len(chunk) > settings.comtrade_max_response_bytes:
                        raise ComtradeAPIError("UN Comtrade 响应超过本地解压后体积上限。", retryable=False)
                    body.extend(chunk)
                    report("receiving", received_bytes=len(body))
        except requests.RequestException as exc:
            detail = str(exc)
            if self.api_key:
                detail = detail.replace(self.api_key, "***")
            raise ComtradeAPIError(f"UN Comtrade 网络请求失败：{detail[:600]}") from exc
        report("parsing")
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise ComtradeAPIError("UN Comtrade 返回内容不是有效 JSON，可能传输不完整。") from exc
        if not isinstance(payload, dict):
            raise ComtradeAPIError("UN Comtrade 返回的 JSON 结构异常。")
        if payload.get("error"):
            detail = str(payload["error"])[:800]
            if self.api_key:
                detail = detail.replace(self.api_key, "***")
            raise ComtradeAPIError(f"UN Comtrade 返回错误：{detail}")
        return payload

    def _check_status(self, response):
        status = response.status_code
        if status in (401, 403):
            raise ComtradeAPIError(f"API Key 无效或当前账户无权访问该接口（HTTP {status}）。",
                                   retryable=False, status_code=status)
        if not response.ok:
            delay = _retry_after_seconds(response.headers.get("Retry-After"))
            if status == 429:
                detail = "触发频率或额度限制。"
                if delay is not None:
                    detail += f"请在 {delay} 秒后重试。"
            else:
                detail = "上游请求失败。"
            raise ComtradeAPIError(f"UN Comtrade 返回 HTTP {status}：{detail}",
                                   retryable=(status in (408, 425, 429) or 500 <= status < 600),
                                   status_code=status, retry_after=delay)

    def test_key(self) -> dict:
        # A deliberately small authenticated final-data query.
        return self._get("data/v1/get/C/M/HS", {
            "reporterCode": 156, "period": "202401", "cmdCode": "TOTAL",
            "flowCode": "X", "partnerCode": 0, "maxRecords": 1,
        }, authenticated=True, attempts=1)

    def get_availability(self, classification: str = "HS") -> dict:
        # Availability endpoint is exposed through the public API; no key required.
        return self._get(f"public/v1/getDA/C/M/{classification}")

    def preview(self, reporter: int, period: str, flow: str = "X", classification: str = "HS") -> dict:
        return self._get(f"public/v1/preview/C/M/{classification}", {
            "reporterCode": reporter, "period": period, "flowCode": flow,
            "partnerCode": 0, "cmdCode": "TOTAL",
        })

    def get_trade_data(self, reporter: int, period: str, classification: str,
                       flow: str | None = None, partner: str | None = None,
                       commodity: str | None = None, *, breakdown_mode: str = "classic") -> dict:
        if breakdown_mode not in ("classic", "plus"):
            raise ValueError("Comtrade breakdown_mode must be classic or plus")
        params: dict[str, Any] = {
            "reporterCode": reporter,
            "period": period,
            "maxRecords": settings.comtrade_max_records,
            "breakdownMode": breakdown_mode,
            "includeDesc": "true",
        }
        if flow:
            params["flowCode"] = flow
        if partner is not None and partner != "":
            params["partnerCode"] = partner
        if commodity:
            params["cmdCode"] = commodity
        # A queue attempt corresponds to exactly one billable data request.
        # Its persisted retry policy survives a pause or a process restart.
        return self._get(f"data/v1/get/C/M/{classification}", params, authenticated=True, attempts=1)
