"""Plan against existing monthly facts, customs archives and the normal collector."""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from trade_view.comtrade.db.models import Availability, CollectionTask
from trade_view.comtrade.services.analysis_facts import _Unverified, _current_dataset
from trade_view.comtrade.services.research_observations import monthly_observation as comtrade_observation
from trade_view.comtrade.services.tasks import generate_missing_tasks
from trade_view.comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS, INDIVIDUAL_REPORTERS
from trade_view.comtrade.services.worker import worker
from trade_view.customs.research import monthly_observation as customs_observation

_BEIJING = ZoneInfo("Asia/Shanghai")
_QUEUED = {"pending", "running", "retry", "split"}


def _result(state, reason, *, observation=None, dataset=None, task=None):
    return {
        "state": state, "reason": reason, "observation": observation,
        "dataset_code": dataset.dataset_code if dataset is not None else None,
        "task_id": task.id if task is not None else None,
    }


def _fact_status(observation):
    coverage = observation["coverage"]
    if observation["value"] is not None:
        return _result("ready", "已有可核对的数据。", observation=observation)
    if coverage["local"] == "verified":
        reason = coverage["reason"] or "已核对统计范围，但没有可引用的数值。"
        return _result("no_record", reason, observation=observation)
    return None


def _catalogue(db, query):
    rows = db.scalars(select(Availability)
                      .where(Availability.reporter_code == query["reporter_code"],
                             Availability.period == query["period"],
                             Availability.classification_code == query["classification_code"])).all()
    return _current_dataset({row.id: row for row in rows}) if rows else None


def _root(db, code):
    return db.scalar(select(CollectionTask)
                     .where(CollectionTask.availability_dataset_code == code, CollectionTask.parent_id.is_(None),
                            CollectionTask.status != "superseded",
                            *(func.coalesce(field, "") == "" for field in
                              (CollectionTask.flow_code, CollectionTask.partner_code, CollectionTask.cmd_code)))
                     .order_by(CollectionTask.id.desc()).limit(1))


class Planner:
    def __init__(self, data_dir, db_factory, *, external_comtrade, queue_enabled, may_schedule, now):
        self.data_dir = Path(data_dir)
        self.db_factory = db_factory
        self.external_comtrade = external_comtrade
        self.queue_enabled = queue_enabled
        self.may_schedule = may_schedule
        self.month = datetime.fromtimestamp(now, _BEIJING).strftime("%Y%m")
        self.roots = {}

    def assess(self, query):
        if query["source"] == "gacc":
            observation = customs_observation(self.data_dir, query)
            status = _fact_status(observation)
            if status is not None:
                return status
            if query["period"] < self.month:
                return _result("pending_import", observation["coverage"]["reason"] or "等待导入中国海关原表。",
                               observation=observation)
        if query["period"] >= self.month:
            return _result("pending_release", "观察月份尚未结束。")
        if self.external_comtrade:
            return _result("inapplicable", "当前部署的 Comtrade 数据由外置服务管理。")
        if (query["reporter_code"] not in INDIVIDUAL_REPORTERS
                or (query["partner_code"] != 0 and query["partner_code"] not in INDIVIDUAL_PARTNERS)):
            return _result("inapplicable", "统计地区不在当前 Comtrade 目录的可查询范围。")
        with self.db_factory() as db:
            observation = comtrade_observation(db, query)
            available = _fact_status(observation)
            if available is not None:
                return available
            try:
                dataset = _catalogue(db, query)
            except _Unverified as error:
                return _result("error", str(error), observation=observation)
            if dataset is None:
                return _result("pending_release", "本地发布目录无该报告地区、月份和版本。上游发布状态待确认。",
                               observation=observation)
            if dataset.total_records <= 0:
                return _result("pending_release", "本地目录已登记该月，尚无可核对的已发布行数。",
                               observation=observation, dataset=dataset)
            return self._pending(db, dataset, observation)

    def _pending(self, db, dataset, observation):
        code = dataset.dataset_code
        if code not in self.roots:
            task = _root(db, code)
            if task is None and self.queue_enabled and self.may_schedule:
                generated = generate_missing_tasks(db, dataset_codes=[code], max_new_tasks=1)
                if generated["created"]:
                    worker.wake()
                task = _root(db, code)
            self.roots[code] = task
        task = self.roots[code]
        if task is not None and task.status in _QUEUED:
            return _result("queued", "已共用对应的报告地区和月份采集任务。", observation=observation,
                           dataset=dataset, task=task)
        if task is not None:
            reason = "已有整月任务，但当前文件或任务状态仍需在全球贸易采集台账核对。"
            if task.status in ("failed", "incomplete", "needs_split"):
                reason = "现有采集任务需要复查或重试，请查看全球贸易采集台账。"
            return _result("error", reason, observation=observation, dataset=dataset, task=task)
        reason = "可补采此月的发布记录，当前尚未建任务。"
        if not self.queue_enabled:
            reason = "需要补采该月，当前研究需求可读，自动建任务开关关闭。"
        elif not self.may_schedule:
            reason = "等待完成需求同步后，再按当前订阅建立采集任务。"
        return _result("needs_collection", reason, observation=observation, dataset=dataset)
