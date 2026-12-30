"""One optional, process-wide RT snapshot, isolated from confirmed daily bars."""
from __future__ import annotations

import math
import re
from datetime import datetime
from threading import Event, Thread
from time import monotonic

from trade_view.collection.client import CollectionError
from trade_view.collection.stock_sync import CHINA_TIME, _cached_calendar, _key


def _number(value):
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def _session(now):
    minute = now.hour * 60 + now.minute
    return 570 <= minute < 690 or 780 <= minute < 900


def snapshot_rows(frame, now):
    """RT already reports shares and yuan. Never apply daily lots/thousands factors."""
    if frame.empty or not {"ts_code", "close"}.issubset(frame.columns):
        raise ValueError("实时行情暂未返回有效数据")
    result = {}
    today = _key(now)
    for raw in frame.to_dict("records"):
        code = str(raw["ts_code"]).strip().upper()
        if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code):
            continue
        stamp = str(raw.get("trade_time", ""))
        date = re.match(r"^(\d{4})[-/]?(\d{2})[-/]?(\d{2})", stamp)
        if date and "".join(date.groups()) != today:
            continue
        values = {k: _number(raw.get(k)) for k in ("open", "high", "low", "close", "pre_close", "amount")}
        close, prev = values["close"], values["pre_close"]
        if close is None or close <= 0:
            continue
        name = raw.get("name")
        result[code] = {
            "ts_code": code, "name": name if isinstance(name, str) else "", **values,
            "trade_time": stamp if stamp not in ("nan", "NaT", "<NA>", "None", "") else None,
            "volume": _number(raw.get("vol")),
            "pct_chg": round((close / prev - 1) * 100, 4) if prev and prev > 0 else None,
        }
    if not result:
        raise ValueError("没有当日有效的盘中价格")
    return tuple(result[code] for code in sorted(result))


class StockSnapshot:
    def __init__(self, collection, cfg, enabled):
        self.collection = collection
        self.enabled = enabled and cfg.get("realtime") is True
        self.seconds = min(300, max(3, int(cfg.get("realtime_seconds", 5))))
        self.stop_event = Event()
        self.thread = None
        self._data = (None, (), False)
        self.message = "等待交易日历" if self.enabled else "未启用盘中行情"
        self.trading = False
        self.failures = 0

    def start(self):
        if self.enabled and not self.thread:
            self.thread = Thread(target=self._loop, name="tradeview-stock-rt", daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=10)

    def check(self, now):
        today = _key(now)
        self.trading = False
        if not self.enabled or not self.collection.client.configured:
            self.message = "未启用实时行情或未配置 Tushare"
            return 60
        if not _session(now):
            self.message = "当前不在盘中交易时段"
            return max(1, 60 - now.second)
        opened = _cached_calendar(self.collection, today, today).get(today)
        if opened is not True:
            self.message = "休市" if opened is False else "等待交易日历"
            return 600 if opened is False else 5
        self.trading = True
        try:
            frame = self.collection.client.realtime()
            rows = snapshot_rows(frame, now)
            if not self.stop_event.is_set():
                self._data = (now, rows, len(frame) >= 6000)
                self.message = "盘中快照"
                self.failures = 0
            return self.seconds
        except (CollectionError, ValueError, TypeError) as exc:
            self.failures += 1
            message = self.collection.client.sanitize(exc)
            if self.collection.client.access_error(message):
                self.message = "请核对 Tushare 的 A 股日线 RT 权限及额度，正式日线照常同步"
                return 3600
            self.message = "快照获取失败，稍后重试"
            return max(60 if "每分钟" in message or "429" in message else 0,
                       min(300, self.seconds * 2 ** min(6, self.failures)))

    def _loop(self):
        while not self.stop_event.is_set():
            start = monotonic()
            try:
                delay = self.check(datetime.now(CHINA_TIME))
            except Exception:  # noqa: BLE001 - keep polling across local calendar outages
                self.message = "交易日历读取失败，稍后重试"
                delay = 30
            self.stop_event.wait(max(0.5, delay - (monotonic() - start)))

    def _status(self, now, data):
        received, rows, capped = data
        age = int((now - received).total_seconds()) if received else None
        fresh = bool(self.trading and _session(now) and received and received.date() == now.date()
                     and not self.failures and 0 <= age < max(15, 3 * self.seconds))
        message = "快照已过期" if not fresh and self.message == "盘中快照" else self.message
        return {"enabled": self.enabled, "fresh": fresh, "interval_seconds": self.seconds,
                "snapshot_at": received.isoformat(timespec="seconds") if received else None,
                "age_seconds": age, "count": len(rows), "at_limit": capped, "message": message}

    def status(self):
        return self._status(datetime.now(CHINA_TIME), self._data)

    def quotes(self, query, offset, limit, *, now=None):
        data = self._data
        status = self._status(now or datetime.now(CHINA_TIME), data)
        matches = []
        if status["fresh"]:
            search = query.strip().casefold()
            matches = [r for r in data[1] if search in r["ts_code"].casefold() or search in r["name"].casefold()]
        return {"source": "rt_k", "realtime": status, "total": len(matches),
                "items": matches[offset:offset + limit], "volume_unit": "shares", "amount_unit": "yuan",
                "warnings": ["快照达到接口行数上限，可能未覆盖所有股票。"] if status["at_limit"] else []}
