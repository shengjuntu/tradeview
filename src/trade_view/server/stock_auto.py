"""Automatic A-share updates. The existing job manager is the only daily writer."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from functools import partial
from threading import Event, Thread

from trade_view.collection.stock_sync import (
    CHINA_TIME,
    EXCHANGES,
    _cached_calendar,
    _date,
    _key,
    run_stock_sync,
    stock_sync_window,
)
from trade_view.server.jobs import ActiveJobConflict
from trade_view.server.stock_live import StockSnapshot

LOG = logging.getLogger(__name__)
JOB_TYPE = "stock_daily_sync"
MASTER_TIMES = ((8, 45), (9, 25), (17, 5))


def _at(now, hour, minute):
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _stamp(item, field):
    return datetime.fromisoformat(item[field]).astimezone(CHINA_TIME) if item and item.get(field) else None


def _wait(item, now, seconds, client):
    attempt = _stamp(item, "last_attempt")
    if attempt and item.get("status") != "success":
        if client.access_error(item.get("error") or ""):
            seconds = max(seconds, 3600)
        return max(0, (attempt - now).total_seconds() + seconds)
    return 0


def _access_wait(records, now, client):
    # Permission failures apply to the endpoint, not just the first missing date.
    return max((_wait(row, now, 0, client) for row in records if row.get("status") == "failed"
                and client.access_error(row.get("error") or "")), default=0)


def plan(collection, now: datetime, poll_seconds: int, include_basic: bool):
    """Use persisted network evidence so restarts and manual runs count too."""
    now = now.astimezone(CHINA_TIME)
    window = stock_sync_window(collection, now=now)
    start, end = window["start_date"], window["end_date"]
    today = _key(now)
    calendar = _cached_calendar(collection, start, today)
    need_calendar = len(calendar) != (_date(today) - _date(start)).days + 1
    opened = sorted(day for day, flag in calendar.items() if flag and day <= end)
    today_open = calendar.get(today, now.weekday() < 5)
    fast = today_open and 15 <= now.hour < 17
    # Probe right at session boundaries, even when the previous check was quiet.
    boundaries = [_at(now, h, m) for h, m in (*MASTER_TIMES, (15, 0), (17, 0))]
    boundaries.append(_at(now, 0, 0) + timedelta(days=1))
    delay = min(900, min((time - now).total_seconds() for time in boundaries if time > now))
    calendar_wait = 0
    if need_calendar:
        calendar_rows = collection.repo.partition_records("trade_cal", start_date=start, end_date=today)
        latest = max((row for row in calendar_rows if row["params"].get("exchange") == "SSE"),
                     key=lambda row: row["last_attempt"], default=None)
        calendar_wait = _wait(latest, now, 300, collection.client)
        delay = min(delay, calendar_wait or 300)

    masters = {r["params"].get("exchange"): r for r in
               collection.repo.partition_records("stock_basic", full_market_only=True)
               if r["params"].get("list_status") == "L" and r["source"] == "network"}
    slots = [_at(now, h, m) for h, m in MASTER_TIMES if now >= _at(now, h, m)]
    # Before the first refresh, catch up on missing or stale reference data.
    cutoff = slots[-1] if slots and today_open else now - timedelta(days=1)
    exchanges = []
    for exchange in EXCHANGES:
        item = masters.get(exchange)
        success = _stamp(item, "last_success")
        if (success and (not today_open or success >= cutoff) and item["rows"] > 0
                and collection.repo.partition_rows("stock_basic", item["params"]) == item["rows"]):
            continue
        wait = _wait(item, now, 300, collection.client)
        if not wait:
            exchanges.append(exchange)
        delay = min(delay, wait or 300)

    if calendar_wait:
        if not exchanges:
            return None, delay
        return {"stage": "stock_basic", "start_date": end, "end_date": end, "automatic": True,
                "refresh_exchanges": exchanges}, delay

    recheck, due, held = {}, {}, []
    for dataset in (["daily", "daily_basic"] if include_basic else ["daily"]):
        verified = collection.repo.verified_stock_days(dataset, start, end)
        records = {r["trade_date"]: r for r in collection.repo.partition_records(
            dataset, start_date=start, end_date=end, full_market_only=True) if r["trade_date"]}
        blocked = _access_wait(records.values(), now, collection.client)
        if blocked:
            held.append(dataset)
            delay = min(delay, blocked)
            continue
        pending = []
        for day in reversed(opened):
            item = records.get(day)
            if day in verified:
                # A nonempty, early batch need not be the provider's final batch.
                if day != opened[-1]:
                    continue
                final = datetime.combine(_date(day), _at(now, 17, 5).timetz())
                success = _stamp(item, "last_success")
                if success and success < final <= now:
                    recheck[dataset] = day
                    pending.append(day)
                continue
            seconds = poll_seconds if fast and day == today else 900
            wait = _wait(item, now, seconds, collection.client)
            if not wait:
                pending.append(day)
            delay = min(delay, wait or seconds)
        if pending:
            due[dataset] = pending

    if not (need_calendar or exchanges or due):
        return None, delay
    payload = {"automatic": True, "refresh_exchanges": exchanges,
               "priority_date": today, "recheck": recheck}
    if held:
        payload["held"] = held
    if include_basic:
        payload["include_daily_basic"] = True
    # For post-close probes avoid replaying the whole historical range and
    # other failed stages (particularly ones without account permissions).
    if not need_calendar and not exchanges and len(due) == 1 and len(next(iter(due.values()))) == 1:
        dataset, days = next(iter(due.items()))
        payload.update(stage=dataset, trade_date=days[0], start_date=days[0], end_date=days[0])
    else:
        payload["calendar_through"] = today
    return payload, delay


class StockAutoSync:
    def __init__(self, collection, manager, *, default_enabled=True):
        self.collection, self.manager = collection, manager
        cfg = collection.settings.get("stock_auto") or {}
        self.enabled = cfg.get("enabled", default_enabled) is True
        self.include_basic = cfg.get("include_daily_basic", False) is True
        self.poll_seconds = min(600, max(10, int(cfg.get("publish_poll_seconds", 30))))
        self.live = StockSnapshot(collection, cfg, self.enabled)
        self.stop_event = Event()
        self.thread = None
        self.next_check = None
        self.last_check = None
        self.last_job = None
        self.error = None

    def start(self):
        if not self.enabled or not self.collection.client.configured or self.thread:
            return
        self.thread = Thread(target=self._loop, name="tradeview-stock-schedule", daemon=True)
        self.thread.start()
        self.live.start()

    def stop(self):
        self.stop_event.set()
        self.live.stop()
        if self.thread:
            self.thread.join()

    def status(self):
        return {
            "enabled": self.enabled, "running": bool(self.thread and self.thread.is_alive()),
            "timezone": "Asia/Shanghai", "include_daily_basic": self.include_basic,
            "publish_poll_seconds": self.poll_seconds,
            "last_check": self.last_check, "next_check": self.next_check,
            "last_job_id": self.last_job, "error": self.error, "realtime": self.live.status(),
        }

    def check(self, now):
        if not self.enabled or not self.collection.client.configured or self.stop_event.is_set():
            return 60
        if self.last_job:
            last = self.manager.get_job(self.last_job)
            if last and not last["terminal"]:
                return 3
        self.last_check = now.isoformat(timespec="seconds")
        payload, delay = plan(self.collection, now, self.poll_seconds, self.include_basic)
        self.error = None
        if payload and not self.stop_event.is_set():
            try:
                self.last_job = self.manager.submit(
                    JOB_TYPE, payload, partial(run_stock_sync, self.collection), reuse_active=True,
                )
            except ActiveJobConflict:
                return 5
            # Re-evaluate the ledger when the task has finished. Do not retry
            # calendar failures or a cancelled job in a tight loop.
            return min(delay, 30)
        return delay

    def _loop(self):
        while not self.stop_event.is_set():
            now = datetime.now(CHINA_TIME)
            try:
                delay = self.check(now)
            except Exception as exc:  # noqa: BLE001 - keep the scheduler alive across storage interruptions
                self.error = self.collection.client.sanitize(exc)
                LOG.warning("Stock auto sync check failed: %s", self.error)
                delay = 60
            wake = now + timedelta(seconds=delay)
            self.next_check = wake.isoformat(timespec="seconds")
            self.stop_event.wait(max(0.5, (wake - datetime.now(CHINA_TIME)).total_seconds()))
