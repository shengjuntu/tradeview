from datetime import datetime, timedelta, timezone
import json
import logging
import threading
from uuid import uuid4

import requests
from sqlalchemy import func, literal, or_, select, union_all, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import SessionLocal
from trade_view.comtrade.db.models import ApiUsage, Availability, CollectionTask, DataFile, Setting, utcnow
from trade_view.comtrade.services.activity import CollectionActivity, report
from trade_view.comtrade.services.comtrade_client import ComtradeAPIError, ComtradeClient
from trade_view.comtrade.services.hs_reference import ReferenceUnavailable, VALID_VERSIONS
from trade_view.comtrade.services.partitions import FLOW_CODES, child_scopes, includes_commodity
from trade_view.comtrade.services.secrets import decrypt_secret
from trade_view.comtrade.services.storage import discard_result, save_result

QUEUED = ("pending", "retry")
FINISHED = ("completed", "empty")
LOGGER = logging.getLogger(__name__)
RETRY_COOLDOWN = timedelta(days=1)
AUTH_BLOCK = "comtrade_queue_auth_failed_task"
RATE_BLOCK = "comtrade_queue_retry_after"


def _eligible(now):
    task = CollectionTask
    return (
        task.status.in_(QUEUED),
        or_(task.attempts < settings.max_task_attempts,
            (task.status == "retry") & task.retry_at.is_not(None)),
        or_(task.retry_at.is_(None), task.retry_at <= now),
    )


def _queue_candidate(now, prefer_retry):
    task = CollectionTask
    preferred = ("retry", "pending") if prefer_retry else ("pending", "retry")
    heads = []
    for precedence, status in enumerate(preferred):
        first = (select(task.id, task.reporter_rank)
                 .where(task.status == status, *_eligible(now))
                 .order_by(task.reporter_rank, task.period.desc(), task.priority, task.created_at, task.id)
                 .limit(1).subquery())
        heads.append(select(first.c.id, first.c.reporter_rank, literal(precedence).label("precedence")))
    candidates = union_all(*heads).subquery()
    return (select(candidates.c.id).order_by(candidates.c.reporter_rank, candidates.c.precedence)
            .limit(1).scalar_subquery())


def as_utc(value):
    # SQLite drops tzinfo on read. All queue deadlines are persisted in UTC.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def queue_gate(db, now=None):
    """Account-wide stops must apply to fresh datasets as well as the failed one."""
    blocks = dict(db.execute(select(Setting.key, Setting.value)
                             .where(Setting.key.in_((AUTH_BLOCK, RATE_BLOCK)))).all())
    if blocks.get(AUTH_BLOCK):
        return "auth_error", None
    if blocks.get(RATE_BLOCK):
        deadline = as_utc(datetime.fromisoformat(blocks[RATE_BLOCK]))
        if deadline > (now or utcnow()):
            return "rate_limit", deadline
    return None, None


def retry_schedule(db, now):
    retry = CollectionTask.retry_at
    ready, waiting, next_at = db.execute(select(
        func.count().filter(or_(retry.is_(None), retry <= now)),
        func.count().filter(retry > now),
        func.min(retry).filter(retry > now),
    ).where(CollectionTask.status == "retry")).one()
    return ready, waiting, as_utc(next_at) if next_at else None


class EmptyDatasetResponse(ValueError):
    """A whole dataset returned no observations without a matching zero in its catalog."""


def _whole(task):
    return not (task.flow_code or task.partner_code or task.cmd_code)


def _validated_rows(task, payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("API 响应缺少有效的 data 列表。")
    rows = payload["data"]
    count = payload.get("count", len(rows))
    if type(count) is not int or count != len(rows):
        raise ValueError(f"API 响应 count={count}，data 实际有 {len(rows)} 行。")
    if count > settings.comtrade_max_records:
        raise ValueError(f"API 响应 {count} 行，超过请求上限 {settings.comtrade_max_records}。")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("API 响应含无效的贸易记录。")
        for field, expected in (("reporterCode", task.reporter_code), ("period", task.period),
                                ("flowCode", task.flow_code), ("partnerCode", task.partner_code)):
            if expected is not None and str(row.get(field)) != str(expected):
                raise ValueError(f"API 响应 {field} 与任务范围 {expected} 不一致。")
        edition = row.get("classificationCode")
        if task.classification_code in VALID_VERSIONS and edition and edition != task.classification_code:
            raise ValueError(f"API 响应 HS 修订版 {edition} 与目录 {task.classification_code} 不符。")
        if task.cmd_code and not includes_commodity(task.cmd_code, str(row.get("cmdCode", ""))):
            raise ValueError(f"API 响应 cmdCode 超出任务范围 {task.cmd_code}。")
    return rows


def _invalidate_files(db, task_ids):
    db.execute(update(DataFile).where(DataFile.task_id.in_(task_ids), DataFile.complete.is_(True))
               .values(complete=False))


def _supersede_descendants(db, task):
    # Work one depth at a time using a recursive SQL query; a flow can have thousands of descendants.
    tree = select(CollectionTask.id).where(CollectionTask.parent_id == task.id).cte("descendants", recursive=True)
    tree = tree.union_all(select(CollectionTask.id).join(tree, CollectionTask.parent_id == tree.c.id))
    ids = select(tree.c.id)
    _invalidate_files(db, ids)
    db.execute(update(CollectionTask).where(CollectionTask.id.in_(ids)).values(status="superseded", retry_at=None)
               .execution_options(synchronize_session=False))


class CollectorWorker:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._running = False
        self._lock = threading.Lock()
        self._last_message = "空闲"
        self._prefer_retry = True
        self._owned = None
        self.activity = CollectionActivity()

    def reset_runtime(self):
        self._owned = None
        self._prefer_retry = True
        self.activity.reset()

    @property
    def running(self):
        return self._running

    @property
    def last_message(self):
        return self._last_message

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                self._stop.clear()
                self._wake.set()
                return
            self._stop.clear()
            self._running = True
            self._last_message = "采集循环已启动"
            self._thread = threading.Thread(target=self._run, daemon=True, name="comtrade-collector")
            self._thread.start()

    def pause(self):
        self._stop.set()
        self._wake.set()
        self._last_message = "已请求暂停；当前请求结束后停止"

    def shutdown(self):
        self.pause()
        if self._thread:
            self._thread.join()

    def wake(self):
        self._wake.set()

    def _api_key(self, db):
        item = db.get(Setting, "comtrade_api_key_enc", populate_existing=True)
        return decrypt_secret(item.value) if item else ""

    def credentials_changed(self, db):
        """Release the credential gate in the same transaction as saving a key."""
        block = db.get(Setting, AUTH_BLOCK)
        # Earlier versions could exhaust an entire backlog on the same denied
        # credential. Only their specific transport classification is safe to revive.
        denied = CollectionTask.last_error.like("API Key 无效或当前账户无权访问该接口（HTTP %")
        if block:
            denied = or_(denied, CollectionTask.id == int(block.value))
            db.delete(block)
        db.execute(update(CollectionTask).where(CollectionTask.status == "failed", denied)
                   .values(status="pending", attempts=0, retry_at=None, last_error=None))

    def _daily_usage(self, db):
        row = db.get(ApiUsage, datetime.now(timezone.utc).date())
        return row.calls if row else 0

    def record_usage(self, db, rows=0, error=False):
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        db.execute(insert(ApiUsage).values(usage_date=utcnow().date(), calls=1, rows=rows, errors=int(error))
                   .on_conflict_do_update(index_elements=[ApiUsage.usage_date],
                                          set_={"calls": ApiUsage.calls + 1, "rows": ApiUsage.rows + rows,
                                                "errors": ApiUsage.errors + int(error)}))

    def _next_task(self, db, task_id=None, *, own=False):
        now = utcnow()
        eligible = _eligible(now)
        if task_id is None:
            # Country stays first across both types of work. Within a GDP rank,
            # alternate due retries and first attempts.
            candidate = _queue_candidate(now, self._prefer_retry)
        else:
            candidate = task_id
        # The conditional UPDATE is the claim. Two consumers must not select and work the same pending row.
        token = str(uuid4())
        claimed = db.scalar(update(CollectionTask).where(*eligible, CollectionTask.id == candidate)
                            .values(status="running", attempts=CollectionTask.attempts + 1,
                                    retry_at=None, lease_token=token, updated_at=now).returning(CollectionTask.id)
                            .execution_options(synchronize_session=False))
        if own and claimed is not None:
            self._owned = (claimed, token)
        task = db.get(CollectionTask, claimed, populate_existing=True) if claimed is not None else None
        if task is not None and task_id is None:
            self._prefer_retry = not self._prefer_retry
        if task is not None and _whole(task) and task.availability_dataset_code:
            current_total = db.scalar(select(Availability.total_records)
                                      .where(Availability.dataset_code == task.availability_dataset_code))
            if current_total is not None:
                task.expected_records = current_total
        db.commit()
        return task

    def peek_next(self, db, now):
        task = CollectionTask
        return db.execute(select(task.id, task.reporter_code, task.reporter_desc,
                                 task.period, task.status, task.reporter_rank)
                          .where(task.id == _queue_candidate(now, self._prefer_retry))).first()

    def _hold_claim(self, db, task_id, token):
        # Recheck ownership after the long network request. Directory refreshes and manual
        # recovery may invalidate an in-flight claim, even if its replacement is running.
        matched = db.scalar(update(CollectionTask).where(CollectionTask.id == task_id,
                            CollectionTask.status == "running", CollectionTask.lease_token == token)
                            .values(updated_at=utcnow()).returning(CollectionTask.id)
                            .execution_options(synchronize_session=False))
        return matched is not None

    def _recover_owned_task(self, db):
        # A replacement thread only enters here after start() observed the old
        # thread exit. The recorded token also fences manual or catalogue edits.
        if self._owned is None:
            return
        task_id, lease = self._owned
        if self._hold_claim(db, task_id, lease):
            task = db.get(CollectionTask, task_id, populate_existing=True)
            task.status, task.lease_token = "retry", None
            task.retry_at = utcnow() + (RETRY_COOLDOWN if task.attempts >= settings.max_task_attempts else timedelta())
            task.last_error = "采集线程已退出，本次任务已重新排队。"
            db.commit()
            LOGGER.warning("Requeued interrupted Comtrade task %s", task_id)
        else:
            db.rollback()
        self._owned = None

    def _switch_to_plus(self, db, task, observed):
        _supersede_descendants(db, task)
        _invalidate_files(db, [task.id])
        task.status = "pending"
        task.breakdown_mode = "plus"
        task.last_error = f"classic 返回 {observed}，目录共 {task.expected_records} 行，改用 plus 核对全量。"
        task.returned_records = 0
        task.file_path = task.completed_at = task.retry_at = None
        task.attempts = 0

    def _plan_large_month(self, db, task, lease):
        if (task.parent_id is not None or not _whole(task) or not task.availability_dataset_code
                or task.classification_code not in VALID_VERSIONS
                or task.expected_records <= settings.comtrade_max_records):
            return False
        total = db.scalar(select(Availability.total_records).where(
            Availability.dataset_code == task.availability_dataset_code,
            Availability.reporter_code == task.reporter_code, Availability.period == task.period,
            Availability.classification_code == task.classification_code,
            Availability.api_classification == task.api_classification,
        ))
        if total != task.expected_records:
            return False
        report("planning")
        if not self._hold_claim(db, task.id, lease):
            db.rollback()
            return True
        task.breakdown_mode = "plus"
        task.lease_token = None
        task.attempts -= 1
        self._split(db, task, [(flow, None) for flow in FLOW_CODES])
        task.last_error = f"目录共 {total:,} 行，超过单次上限 {settings.comtrade_max_records:,}，已按流向拆分。"
        db.commit()
        report("split", message=task.last_error)
        return True

    def _split(self, db, task, scopes):
        existing = {row.task_key: row for row in db.scalars(select(CollectionTask)
                    .where(CollectionTask.parent_id == task.id))}
        active = set()
        queued = 0
        for flow, commodity in scopes:
            key = "|".join((str(task.reporter_code), task.period, task.classification_code,
                            task.availability_dataset_code or "", flow, task.partner_code or "*", commodity or "*"))
            if not _whole(task):
                # A different reference edition/release can regroup the same codes under a
                # different branch. Scope child keys by parent to keep old history intact.
                key = f"partition:{task.id}:{flow}:{task.partner_code or '*'}:{commodity or '*'}"
            active.add(key)
            child = existing.get(key)
            if child is None:
                child = CollectionTask(task_key=key, parent_id=task.id, reporter_code=task.reporter_code,
                                       reporter_desc=task.reporter_desc, availability_dataset_code=task.availability_dataset_code,
                                       period=task.period, classification_code=task.classification_code,
                                       api_classification=task.api_classification, flow_code=flow, partner_code=task.partner_code,
                                       cmd_code=commodity, expected_records=0, priority=task.priority - 1)
                db.add(child)
            elif child.status != "superseded" and child.breakdown_mode == task.breakdown_mode:
                continue
            else:
                _supersede_descendants(db, child)
                _invalidate_files(db, [child.id])
            child.breakdown_mode = task.breakdown_mode
            child.status, child.attempts, child.returned_records = "pending", 0, 0
            child.file_path = child.last_error = child.completed_at = child.retry_at = None
            queued += 1
        for key, child in existing.items():
            if key not in active and child.status != "superseded":
                _supersede_descendants(db, child)
                _invalidate_files(db, [child.id])
                child.status = "superseded"
        _invalidate_files(db, [task.id])
        task.status = "split"
        task.returned_records = 0
        task.file_path = task.completed_at = task.retry_at = None
        task.updated_at = utcnow()
        db.flush()
        self._reconcile(db, task.id)
        return queued

    def split_task(self, db, task):
        if task.status == "split":
            return 0
        if task.status in ("running", "completed", "empty", "superseded"):
            raise ValueError(f"当前任务状态 {task.status}，不能手工拆分。")
        task_id, status, version = task.id, task.status, task.updated_at
        scopes = child_scopes(db, task)
        db.commit()  # Reference loading can take time. Check the original state before writing.
        locked = db.scalar(update(CollectionTask).where(CollectionTask.id == task_id,
                           CollectionTask.status == status, CollectionTask.updated_at == version)
                           .values(updated_at=utcnow()).returning(CollectionTask.id)
                           .execution_options(synchronize_session=False))
        if locked is None:
            db.rollback()
            if db.get(CollectionTask, task_id, populate_existing=True).status == "split":
                return 0
            raise ValueError("任务状态已变化，请刷新任务列表。")
        created = self._split(db, task, scopes)
        db.commit()
        self.wake()
        return created

    def _reconcile(self, db, parent_id):
        while parent_id is not None:
            parent = db.get(CollectionTask, parent_id)
            if parent is None or parent.status != "split":
                return
            groups = db.execute(select(CollectionTask.status, func.count(), func.sum(CollectionTask.returned_records))
                                .where(CollectionTask.parent_id == parent_id, CollectionTask.status != "superseded")
                                .group_by(CollectionTask.status)).all()
            done = sum(n for status, n, _ in groups if status in FINISHED)
            total = sum(n for _, n, _ in groups)
            records = sum(rows or 0 for status, _, rows in groups if status in (*FINISHED, "split", "incomplete"))
            parent.returned_records = records
            parent.updated_at = utcnow()
            if total and done == total:
                if (parent.expected_records and records != parent.expected_records) or records == 0:
                    if _whole(parent) and parent.breakdown_mode == "classic" and parent.expected_records and records:
                        self._switch_to_plus(db, parent, records)
                    else:
                        parent.status = "incomplete"
                        parent.last_error = (f"{parent.breakdown_mode} 分片合计 {records}，目录预期 {parent.expected_records}。"
                                             "请核验目录版本和统计口径后重试。")
                else:
                    parent.status, parent.completed_at, parent.last_error = "completed", utcnow(), None
            else:
                blocked = sum(n for status, n, _ in groups if status in ("failed", "incomplete", "needs_split"))
                parent.last_error = f"已完成 {done}/{total} 个分片，已核对 {records} 行，异常分片 {blocked}。"
            db.flush()
            parent_id = parent.parent_id

    def retry_tasks(self, db):
        retried = 0
        for task in db.scalars(select(CollectionTask).where(
                CollectionTask.status.in_(("retry", "failed", "incomplete", "needs_split"))).order_by(CollectionTask.id)):
            db.refresh(task)
            if task.status not in ("retry", "failed", "incomplete", "needs_split"):
                continue
            if task.status in ("incomplete", "needs_split"):
                _supersede_descendants(db, task)
                _invalidate_files(db, [task.id])
                task.file_path, task.returned_records = None, 0
            task.status, task.attempts = "pending", 0
            task.retry_at = task.last_error = task.completed_at = None
            db.flush()
            retried += 1
        db.commit()
        return retried

    def _process(self, db, task):
        if task.status != "running":
            task = self._next_task(db, task.id)
            if task is None:
                return
        task_id, lease = task.id, task.lease_token
        result = None
        attempted_http = False
        request_key = None
        count = 0
        finalizing = False
        try:
            if self._plan_large_month(db, task, lease):
                return
            request_key = self._api_key(db)
            client = ComtradeClient(request_key)
            known_empty = (_whole(task) and task.expected_records == 0 and
                           db.scalar(select(Availability.total_records).where(
                               Availability.dataset_code == task.availability_dataset_code)) == 0)
            db.commit()  # Release the read transaction before waiting on the network.
            attempted_http = True
            report("requesting")
            payload = client.get_trade_data(reporter=task.reporter_code, period=task.period,
                                           classification=task.api_classification, flow=task.flow_code,
                                           partner=task.partner_code, commodity=task.cmd_code,
                                           breakdown_mode=task.breakdown_mode)
            report("validating")
            rows = _validated_rows(task, payload)
            count = len(rows)
            report("validating", rows=count)
            if not count and _whole(task) and not known_empty:
                raise EmptyDatasetResponse(f"未过滤查询返回 0 行，目录预期 {task.expected_records}。请核查目录及搜索码。")
            exact = _whole(task) and task.expected_records > 0 and count == task.expected_records
            mismatch = _whole(task) and task.expected_records > 0 and not exact
            scopes, issue = None, None
            if count and known_empty:
                outcome = "incomplete"
            elif mismatch and task.breakdown_mode == "classic":
                outcome = "plus"
            elif count >= settings.comtrade_max_records and not exact:
                try:
                    scopes = child_scopes(db, task, rows)
                    outcome = "split"
                except ValueError as exc:
                    outcome, issue = "needs_split", str(exc)
            elif mismatch:
                outcome = "incomplete"
            elif count:
                # Stage verified, uniquely named artifacts before taking any database write lock.
                result = save_result(task, {**payload, "count": count})
                outcome = "completed"
            else:
                outcome = "empty"

            if not self._hold_claim(db, task_id, lease):
                self.record_usage(db, count)
                db.commit()
                if result:
                    discard_result(result)
                report("superseded")
                return
            report("committing", rows=count)
            if outcome == "plus":
                self._switch_to_plus(db, task, count)
            elif outcome == "split":
                self._split(db, task, scopes)
            elif outcome in ("needs_split", "incomplete"):
                _invalidate_files(db, [task.id])
                task.status = outcome
                task.last_error = issue or f"{task.breakdown_mode} 返回 {count}，目录预期 {task.expected_records}。请核验统计口径及版本。"
                task.file_path, task.returned_records, task.completed_at = None, count, None
            else:
                _invalidate_files(db, [task.id])
                if db.scalar(select(CollectionTask.id).where(CollectionTask.parent_id == task.id).limit(1)):
                    _supersede_descendants(db, task)
                task.status, task.returned_records = outcome, count
                task.last_error, task.completed_at, task.file_path = None, utcnow(), None
                if result:
                    task.file_path = result["json_path"]
                    for fmt, sha in (("json", "sha256"), ("parquet", "parquet_sha256")):
                        db.add(DataFile(task_id=task.id, file_type=fmt, path=result[fmt + "_path"],
                                        sha256=result[sha], records=count, complete=True))
            self.record_usage(db, count)
            task.lease_token = None
            task.updated_at = utcnow()
            db.flush()
            self._reconcile(db, task.parent_id)
            finalizing = True
            db.commit()
            finalizing = False
            result = None
            report(task.status if outcome != "plus" else "switch_plus", rows=count, message=task.last_error)
            self._last_message = f"任务 #{task.id}：{task.status}，本次返回 {count} 行"
        except Exception as exc:
            db.rollback()
            if result:
                # If commit raised after the DB accepted it, keep files already
                # referenced by its ledger. If verification fails too, retain them.
                registered = finalizing and db.scalar(select(DataFile.id).where(
                    DataFile.task_id == task_id, DataFile.path == result["json_path"]).limit(1))
                if registered:
                    return
                discard_result(result)
            if not self._hold_claim(db, task_id, lease):
                # When commit already ran, its usage update may be durable.
                if attempted_http and not finalizing:
                    self.record_usage(db, count, error=True)
                db.commit()
                return
            task = db.get(CollectionTask, task_id, populate_existing=True)
            task.lease_token = None
            if attempted_http:
                self.record_usage(db, count, error=True)
            retryable = not isinstance(exc, ComtradeAPIError) or exc.retryable
            status_code = getattr(exc, "status_code", None)
            transient = isinstance(exc, ComtradeAPIError) and (
                status_code in (408, 425, 429) or (status_code is not None and 500 <= status_code < 600)
                or isinstance(exc.__cause__, (requests.RequestException, OSError, UnicodeError, json.JSONDecodeError))
            )
            if isinstance(exc, OSError):
                transient = True
            if isinstance(exc, ReferenceUnavailable) and isinstance(exc.__cause__, OSError):
                transient = True
            retry = retryable and (task.attempts < settings.max_task_attempts or transient)
            detail = str(exc)
            task.last_error = (detail.replace(request_key, "***") if request_key else detail)[:1000]
            if retry and isinstance(exc, EmptyDatasetResponse) and task.expected_records and task.breakdown_mode == "classic":
                attempts = task.attempts
                self._switch_to_plus(db, task, 0)
                task.attempts = attempts  # Consecutive empty responses share the same retry budget.
            task.status = "retry" if retry else "failed"
            delay = max(min(60, 2 ** min(task.attempts, 6)), getattr(exc, "retry_after", None) or 0)
            now = utcnow()
            if status_code in (401, 403):
                # The operator may have replaced the key while this request was in flight.
                if self._api_key(db) == request_key:
                    db.merge(Setting(key=AUTH_BLOCK, value=str(task.id)))
                else:
                    task.status, task.attempts = "pending", 0
            if status_code == 429 or (status_code == 503 and getattr(exc, "retry_after", None)):
                delay = max(delay, getattr(exc, "retry_after", None) or 60)
                db.merge(Setting(key=RATE_BLOCK, value=(now + timedelta(seconds=delay)).isoformat()))
            if retry and task.attempts >= settings.max_task_attempts:
                delay = max(delay, RETRY_COOLDOWN.total_seconds())
            task.retry_at = now + timedelta(seconds=delay) if retry else None
            task.updated_at = now
            db.flush()
            self._reconcile(db, task.parent_id)
            db.commit()
            report(task.status, message=task.last_error, rows=count,
                   retry_at=as_utc(task.retry_at).isoformat() if task.retry_at else None)
            self._last_message = f"任务 #{task.id} {task.status}：{task.last_error}"

    def _run(self):
        try:
            while not self._stop.is_set():
                self.activity.loop()
                with SessionLocal() as db:
                    self._recover_owned_task(db)
                    usage = self._daily_usage(db)
                    limit = max(0, settings.comtrade_daily_limit - settings.comtrade_safety_reserve)
                    reason, until = queue_gate(db)
                    if reason == "auth_error":
                        self._last_message = "上游拒绝当前密钥，等待更新"
                        delay = 30
                    elif reason == "rate_limit":
                        self._last_message = "上游限制请求，等待自动恢复"
                        delay = min(30, max(0.05, (until - utcnow()).total_seconds()))
                    elif usage >= limit:
                        self._last_message = f"今日采集额度已用 {usage}/{limit}，等待 UTC 日期切换或调整额度"
                        delay = 30
                    elif (task := self._next_task(db, own=True)) is None:
                        now = utcnow()
                        _, _, next_at = retry_schedule(db, now)
                        self._last_message = "等待重试到期" if next_at else "等待可执行任务"
                        delay = min(5, max(0.05, (next_at - now).total_seconds())) if next_at else 5
                    else:
                        with self.activity.tracking(task):
                            try:
                                self._process(db, task)
                            except Exception:
                                report("interrupted", message="采集线程异常，等待恢复未完成任务。")
                                raise
                        self._owned = None
                        delay = max(1.0 / max(settings.comtrade_requests_per_second, .01), settings.worker_poll_seconds)
                self._wake.wait(delay)
                self._wake.clear()
        except Exception as exc:
            LOGGER.exception("Comtrade queue stopped unexpectedly")
            self._last_message = f"采集队列异常停止（{type(exc).__name__}），请检查服务器日志后重新启动队列"
        finally:
            self._running = False
            if self._stop.is_set():
                self._last_message = "采集已暂停"


worker = CollectorWorker()
