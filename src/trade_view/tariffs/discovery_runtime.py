"""Durable single-lane work queue for full-market comparisons."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
import zlib
from datetime import date

from . import discovery as index
from . import schedules, store, wits

COMMON = [
    "156",
    "392",
    "840",
    "918",
    "356",
    "076",
    "410",
    "704",
    "036",
    "124",
    "484",
    "554",
]
CODES = [k for k, v in wits.MARKETS.items() if v[2]]
LOG = logging.getLogger(__name__)


def _jobs(p):
    targets = ["wto"] + (["products"] + p["codes"] if p["codes"] else [])
    p.update(
        status="running",
        finished="",
        started=store.stamp(),
        next=0,
        jobs={c: {"status": "pending", "attempts": 0} for c in targets},
    )


def control(root, action, mode="local", codes=None, year=0, period=0):
    with index.connect(root) as db:
        db.execute("BEGIN IMMEDIATE")
        p = index.plan(db)
        if action == "start":
            if p["status"] == "running":
                raise ValueError("正在检查，请先暂停当前任务再更换范围")
            if mode not in ("local", "common", "all", "custom") or period not in (
                0,
                1,
                7,
                30,
            ):
                raise ValueError("范围或间隔无效")
            countries = {
                "local": [],
                "common": COMMON,
                "all": COMMON + sorted(set(CODES) - set(COMMON)),
                "custom": [wits.area(c) for c in codes or []],
            }[mode]
            if (mode == "custom" and not countries) or any(
                c not in CODES for c in countries
            ):
                raise ValueError("请选择 WITS 目录内的报告方")
            if year and not 1990 <= year <= date.today().year:
                raise ValueError("截止年须在 1990 年至当年之间")
            p.update(
                mode=mode,
                codes=list(dict.fromkeys(countries)),
                year=year,
                period=period,
            )
            _jobs(p)
        elif action == "pause" and p["status"] in ("running", "scheduled"):
            p.update(status="paused", next=0)
        elif action == "resume" and p["status"] == "paused":
            if any(x["status"] in ("pending", "working") for x in p["jobs"].values()):
                p.update(status="running")
            else:
                _jobs(p)
        elif action == "retry" and p["status"] != "running":
            todo = [x for x in p["jobs"].values() if x["status"] == "failed"]
            if not todo:
                raise ValueError("当前没有失败项")
            for x in todo:
                x.update(status="pending", attempts=0, retry=0)
            p.update(status="running", next=0, finished="")
        else:
            raise ValueError("任务状态已改变，请刷新")
        # Invalidate a reply that was already in transit before pause/restart.
        p.update(token="", lease=0)
        index.save(db, p)
        return index._state(db)


def _get(root, code, year, validate, fetch):
    now = time.time()
    with index.connect(root) as db:
        cached = db.execute(
            "SELECT checked,payload FROM cache WHERE code=? AND year=?", (code, year)
        ).fetchone()
        if cached and 0 <= now - cached[0] < (
            7 * 86400 if code == "products" else 86400
        ):
            return zlib.decompress(cached[1]) if cached[1] else None
    raw = fetch(schedules.PRODUCTS if code == "products" else schedules.url(code, year))
    if raw is not None:
        validate(raw)
    elif code == "products":
        raise wits.UpstreamError("商品目录暂不可用")
    with index.connect(root) as db:
        db.execute(
            "INSERT OR REPLACE INTO cache VALUES(?,?,?,?)",
            (code, year, now, zlib.compress(raw) if raw else None),
        )
    return raw


class DiscoveryWorker:
    def __init__(self, root, fetch=None):
        self.root = root
        self.fetch = fetch or schedules.download
        self.closed = threading.Event()
        self.signal = threading.Event()
        self.thread = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.closed.clear()
        self.thread = threading.Thread(
            target=self._run, name="tariff-discovery", daemon=True
        )
        self.thread.start()

    def wake(self):
        self.signal.set()

    def stop(self):
        self.closed.set()
        self.signal.set()
        if self.thread:
            self.thread.join(2)

    def _run(self):
        while not self.closed.is_set():
            self.signal.clear()
            try:
                seconds = self.step()
            except Exception:
                LOG.exception("Discovery task failed")
                seconds = 60
            self.signal.wait(seconds)

    def _claim(self):
        if not index.dbfile(self.root).exists():
            return None
        now = time.time()
        with index.connect(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            p = index.plan(db)
            if p["status"] == "scheduled" and p["next"] <= now:
                _jobs(p)
            if p["status"] != "running" or max(p["lease"], p["wait"]) > now:
                return None
            # Reclaim after crash, then local batches and first markets, then retries.
            targets = ["wto", "products", *p["codes"]]
            for k in targets:
                j = p["jobs"].get(k)
                if (
                    j
                    and j["status"] in ("working", "pending")
                    and j.get("retry", 0) <= now
                ):
                    token = uuid.uuid4().hex
                    j["status"] = "working"
                    p.update(lease=now + (1800 if k == "wto" else 200), token=token)
                    index.save(db, p)
                    return token, k, p["year"], j
        return None

    def step(self):
        if self.closed.is_set():
            return 60
        claim = self._claim()
        if not claim:
            return 12
        token, code, year, job = claim
        staging = None
        try:
            if code == "wto":
                staging = sqlite3.connect("")
                meta = index.stage_wto(self.root, staging)
                result = (index.wto_groups(staging), meta)
            elif code == "products":
                result = schedules.products(
                    _get(self.root, code, 0, schedules.products, self.fetch)
                )
            else:
                result = self.annual(code, year, job)
            self._finish(token, code, job, result)
        except schedules.SlowDown as e:
            self._finish(token, code, job, None, error=str(e), slow=True)
        except wits.UpstreamError as e:
            self._finish(token, code, job, None, error=str(e))
        except Exception:
            LOG.exception("Failed to update discovery index for %s", code)
            self._finish(token, code, job, None, error="数据处理失败，保留上次结果")
        finally:
            if staging is not None:
                staging.close()
        return 3

    def annual(self, code, year, job):
        # One uncached request per pass. Auto mode looks at the last six completed years.
        last = year or date.today().year - 1
        y = job.get("cursor", last)
        raw = _get(
            self.root, code, y, lambda raw: schedules.parse(raw, code, y), self.fetch
        )
        if raw and job.get("next_year") == y + 1:
            newer = _get(
                self.root,
                code,
                y + 1,
                lambda raw: schedules.parse(raw, code, y + 1),
                self.fetch,
            )
            if newer:
                items, meta = schedules.compare(code, y + 1, raw, newer)
                if meta.get("comparable", 0):
                    return index.annual_groups(items, code), meta
        if y <= (last - 1 if year else last - 5) or (year and not raw):
            return "missing"
        job.update(cursor=y - 1, next_year=y if raw else 0)
        return None

    def _finish(self, token, code, job, result, error="", slow=False):
        if self.closed.is_set():
            return
        now = time.time()
        with index.connect(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            p = index.plan(db)
            if p["token"] != token or p["status"] != "running":
                return
            p.update(lease=0, token="", wait=now + (1800 if slow else 2))
            if error:
                job["attempts"] += 1
                job.update(
                    status="failed" if job["attempts"] >= 3 else "pending",
                    error=error,
                    retry=now + (1800 if slow else job["attempts"] * 60),
                )
            elif result is None:
                job.update(status="pending", attempts=0)
            elif result == "missing":
                job["status"] = "missing"
            else:
                if code == "products":
                    db.executemany(
                        "INSERT OR REPLACE INTO names VALUES(?,?)", result.items()
                    )
                else:
                    index.publish(db, code, *result)
                job["status"] = "ok"
            p["jobs"][code] = job
            if all(
                j["status"] not in ("working", "pending") for j in p["jobs"].values()
            ):
                p.update(
                    finished=store.stamp(),
                    status="scheduled" if p["period"] else "done",
                    next=now + p["period"] * 86400 if p["period"] else 0,
                )
            index.save(db, p)
