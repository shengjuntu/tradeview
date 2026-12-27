"""Control the built-in, all-reporter monthly catalogue collector."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from trade_view import __version__
from trade_view.comtrade.core.config import settings
from trade_view.comtrade.db.database import get_db
from trade_view.comtrade.db.models import ApiUsage, Availability, CollectionTask
from trade_view.comtrade.reporter_order import GDP_YEAR
from trade_view.comtrade.services.global_sync import global_sync
from trade_view.comtrade.services.secrets import credential_status
from trade_view.comtrade.services.worker import as_utc, queue_gate, retry_schedule, worker

from trade_view.comtrade.api.key_access import check_same_origin

router = APIRouter(prefix="/sync")
Task = CollectionTask


def _coverage(db):
    available, reporters, latest = db.execute(select(
        func.count(Availability.id), func.count(func.distinct(Availability.reporter_code)),
        func.max(Availability.period),
    )).one()
    # One verified root per catalogue release. Split parents own the verified
    # totals for their children. Historical subfiles or repeated registrations
    # do not constitute additional datasets or trade rows.
    roots = (select(Availability.dataset_code, Availability.reporter_code, Availability.period,
                    func.max(Task.returned_records).label("rows"))
             .join(Task, Task.availability_dataset_code == Availability.dataset_code)
             .where(Task.parent_id.is_(None),
                    *(or_(field.is_(None), field == "") for field in (Task.flow_code, Task.partner_code, Task.cmd_code)),
                    Task.returned_records == Availability.total_records,
                    or_(and_(Task.status == "completed", Task.returned_records > 0),
                        and_(Task.status == "empty", Task.returned_records == 0)))
             .group_by(Availability.dataset_code, Availability.reporter_code, Availability.period)
             .subquery())
    confirmed, covered, records, earliest, newest = db.execute(select(
        func.count(), func.count(func.distinct(roots.c.reporter_code)).filter(roots.c.rows > 0),
        func.sum(roots.c.rows),
        func.min(roots.c.period).filter(roots.c.rows > 0), func.max(roots.c.period).filter(roots.c.rows > 0),
    ).select_from(roots)).one()
    return {"catalog_datasets": available, "catalog_reporters": reporters, "catalog_latest_period": latest,
            "completed_datasets": confirmed, "covered_reporters": covered, "completed_records": records or 0,
            "earliest_period": earliest, "latest_period": newest}


def _phase(state):
    if state["api_key_state"] != "saved":
        return "waiting_for_key"
    if not state["enabled"]:
        return "pausing" if state["current_task"] else "paused"
    if state["current_task"]:
        return "syncing"
    if state["gate_reason"]:
        return state["gate_reason"]
    if state["scheduler_error"]:
        return "error"
    if state["catalog_refreshing"] and not state["active_period"] and not state["pending_count"]:
        return "refreshing_catalog"
    if (state["pending_count"] or state["retry_ready"]) and state["api_calls_today"] >= state["planned_limit"]:
        return "quota"
    if state["unconfirmed_running"]:
        return "recovering"
    if state["pending_count"] or state["retry_ready"]:
        return "queued" if state["worker_running"] else "starting"
    if state["retry_waiting"]:
        return "waiting_retry"
    if state["failed_count"] or state["catalog_error"]:
        return "error"
    if state["catalog_datasets"] and state["completed_datasets"] == state["catalog_datasets"]:
        return "caught_up"
    return "refreshing_catalog" if state["catalog_refreshing"] else "starting"


def _active_task(db, current):
    if current is None:
        return None
    active = db.get(Task, current["task_id"])
    if active is None or active.status != "running" or active.lease_token != current.pop("lease_token"):
        return None
    current["previous_note"] = active.last_error
    root = active
    while root.parent_id is not None:
        root = db.get(Task, root.parent_id)
        if root is None:
            return current
    current.update(root_task_id=root.id, dataset_expected_rows=root.expected_records)
    if root.id == active.id:
        return current
    tasks = Task.__table__
    tree = select(tasks.c.id, tasks.c.status, tasks.c.returned_records).where(
        tasks.c.parent_id == root.id, tasks.c.status != "superseded").cte("active_parts", recursive=True)
    tree = tree.union_all(select(tasks.c.id, tasks.c.status, tasks.c.returned_records)
                          .join(tree, tasks.c.parent_id == tree.c.id).where(tasks.c.status != "superseded"))
    has_children = select(tasks.c.id).where(tasks.c.parent_id == tree.c.id, tasks.c.status != "superseded").exists()
    confirmed = tree.c.status.in_(("completed", "empty"))
    total, done, rows = db.execute(select(
        func.count(), func.count().filter(confirmed), func.sum(tree.c.returned_records).filter(confirmed),
    ).select_from(tree).where(~has_children)).one()
    current.update(parts_total=total, parts_done=done, parts_rows=rows or 0)
    return current


@router.get("/status")
def sync_status(db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    usage = db.get(ApiUsage, now.date())
    ready, waiting, next_retry = retry_schedule(db, now)
    gate, until = queue_gate(db, now)
    states = dict(db.execute(select(Task.status, func.count()).group_by(Task.status)).all())
    activity = worker.activity.snapshot()
    active = _active_task(db, activity["current"])
    next_task = worker.peek_next(db, now)
    issue = db.execute(select(Task.id, Task.reporter_code, Task.reporter_desc, Task.period, Task.attempts,
                              Task.status, Task.last_error, Task.retry_at)
                       .where(Task.status.in_(("retry", "failed", "needs_split", "incomplete")), Task.last_error.is_not(None))
                       .order_by(Task.updated_at.desc()).limit(1)).first()
    latest_issue = dict(issue._mapping) if issue else None
    if latest_issue and issue.retry_at:
        latest_issue["retry_at"] = as_utc(issue.retry_at).isoformat()
    result = {
        "supported": True, "collector_mode": "embedded", "collector_version": __version__,
        **_coverage(db), **credential_status(db), **global_sync.status(db),
        "worker_running": worker.running, "worker_message": worker.last_message,
        "api_calls_today": usage.calls if usage else 0,
        "planned_limit": max(0, settings.comtrade_daily_limit - settings.comtrade_safety_reserve),
        "quota_resets_at": (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
        "retry_ready": ready, "retry_waiting": waiting, "next_retry_at": next_retry.isoformat() if next_retry else None,
        "gate_reason": gate, "gate_until": as_utc(until).isoformat() if until else None,
        "pending_count": states.get("pending", 0),
        "failed_count": sum(states.get(s, 0) for s in ("failed", "needs_split", "incomplete")),
        "server_time": now.isoformat(), "worker_last_loop_at": activity["last_loop_at"],
        "active_period": active["period"] if active else None,
        "active_reporter": (active["reporter_desc"] or str(active["reporter_code"])) if active else None,
        "unconfirmed_running": max(0, states.get("running", 0) - int(active is not None)),
        "current_task": active, "recent_events": activity["events"], "latest_issue": latest_issue,
        "next_period": next_task.period if next_task else None,
        "next_task": dict(next_task._mapping) if next_task else None, "gdp_year": GDP_YEAR,
    }
    result["phase"] = _phase(result)
    return result


@router.post("/start", dependencies=[Depends(check_same_origin)])
def start_sync(db: Session = Depends(get_db)):
    key = credential_status(db)
    if key["api_key_state"] != "saved":
        raise HTTPException(409, key.get("api_key_message") or "请先保存可用的 UN Comtrade API Key。")
    global_sync.set_enabled(db, True)
    return sync_status(db)


@router.post("/pause", dependencies=[Depends(check_same_origin)])
def pause_sync(db: Session = Depends(get_db)):
    global_sync.set_enabled(db, False)
    return sync_status(db)
