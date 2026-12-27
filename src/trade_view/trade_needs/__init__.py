"""Poll read-only research demands without owning collection processes."""

import logging
import os
from threading import Lock
import time

from trade_view.comtrade.db.database import SessionLocal

from .contract import FeedError, fetch_page, validate_page
from .planner import Planner
from .store import Mirror

_LOG = logging.getLogger(__name__)
_WAIT = {
    "ready": 600, "no_record": 600, "pending_release": 180, "pending_import": 60,
    "queued": 60, "error": 180, "inapplicable": 180, "needs_collection": 60,
}


def _enabled(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "on", "yes")


class TradeNeedSync:
    def __init__(self, data_dir, *, external_comtrade=False, db_factory=SessionLocal):
        self.data_dir = data_dir
        self.mirror = Mirror(data_dir)
        self.external_comtrade = external_comtrade
        self.db_factory = db_factory
        self._run_lock = Lock()

    @property
    def enabled(self):
        return _enabled("TRADE_VIEW_TRADE_NEEDS_ENABLED")

    @property
    def queue_enabled(self):
        return self.enabled and not self.external_comtrade and _enabled("TRADE_VIEW_TRADE_NEEDS_QUEUE")

    def status(self):
        return {"enabled": self.enabled, "queue_enabled": self.queue_enabled, **self.mirror.status()}

    def get(self, need_id):
        return self.mirror.get(need_id)

    def list(self, limit=50, offset=0, active=None, state=None):
        return self.mirror.list(limit, offset, active, state)

    def _pull(self, *, now, force, stop):
        for _ in range(4):
            if stop():
                return False
            expected = self.mirror.status()
            if not force and expected["next_attempt"] > now:
                return False
            after = expected["cursor"]
            try:
                response = fetch_page(after, expected["stream_id"])
                if expected["stream_id"] is not None and response["stream_id"] != expected["stream_id"]:
                    if stop():
                        return False
                    after = 0
                    response = fetch_page(after)
                page = validate_page(response, after)
            except FeedError as error:
                self.mirror.failed(expected, str(error), now)
                return False
            if not self.mirror.apply(expected, after, page, now):
                return False
            if not page["has_more"]:
                return True
        return False

    def run_once(self, force=False, *, now=None, stop=None):
        if not self.enabled or (stop is not None and stop()) or not self._run_lock.acquire(blocking=False):
            return self.status()
        try:
            now = time.time() if now is None else now
            def stopping():
                return stop is not None and stop()

            may_schedule = self._pull(now=now, force=force, stop=stopping)
            planner = Planner(self.data_dir, self.db_factory, external_comtrade=self.external_comtrade,
                              queue_enabled=self.queue_enabled, may_schedule=may_schedule, now=now)
            for item in self.mirror.due(now, limit=24, force=force):
                if stopping():
                    break
                try:
                    outcome = planner.assess(item["query"])
                except Exception:
                    _LOG.exception("Local coverage check failed for trade need %s", item["need_id"])
                    outcome = {"state": "error", "reason": "核对本地贸易数据时出错，将重试。"}
                self.mirror.update(item, outcome, now, wait=_WAIT[outcome["state"]])
            return self.status()
        finally:
            self._run_lock.release()
