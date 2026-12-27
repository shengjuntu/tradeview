"""One market at a time. Keep each source and its coverage separate."""

import json
import math
import re
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..comtrade.db.models import Availability
from ..comtrade.services.analysis_facts import iter_monthly_facts
from ..comtrade.services.trade_analysis import INDIVIDUAL_PARTNERS, INDIVIDUAL_REPORTERS
from . import store, wits

MAX_ACTIONS = 2000


def snapshot(root, reporter, partner, hs_code, mode):
    r, p = wits.area(reporter), wits.area(partner)
    if r == p or r == "000" or hs_code.startswith("00"):
        raise ValueError("请核对商品、进口方与伙伴")
    args = (r, p, hs_code, "reported")
    error = ""
    if mode != "local":
        try:
            store.sync(root, *args, force=mode == "force")
        except (wits.UpstreamError, ValueError) as exc:
            error = str(exc)[:200]
    series = "/".join(args)
    with store.connection(root) as db:
        db.execute("BEGIN")
        state = db.execute(
            """SELECT c.batch,c.checked,c.empty,i.sha,i.source_name AS url
          FROM cache c LEFT JOIN imports i ON i.id=c.batch WHERE c.series=?""",
            (series,),
        ).fetchone()
        annual = []
        if state and not state["empty"] and not error:
            annual = [
                json.loads(x[0])
                for x in db.execute(
                    "SELECT data FROM annual WHERE batch=? ORDER BY year",
                    (state["batch"],),
                )
            ]
        batch = db.execute(
            """SELECT id,release,sha,source_name,settings FROM imports i WHERE source='wto'
          AND EXISTS(SELECT 1 FROM actions a WHERE a.batch=i.id AND a.hs=? AND a.reporter=? AND a.partner=?)
          ORDER BY release DESC,id DESC LIMIT 1""",
            (hs_code, r, p),
        ).fetchone()
        actions, meta = [], {}
        if batch:
            meta = {
                "batch": batch["id"],
                "release": batch["release"],
                "sha": batch["sha"],
                "filename": batch["source_name"],
                "member": json.loads(batch["settings"])["member"],
            }
            actions = [
                dict(line=x[0], effective=x[1], **json.loads(x[2]))
                for x in db.execute(
                    """SELECT line,effective,data FROM actions WHERE hs=? AND reporter=? AND partner=? AND batch=?
                   ORDER BY effective,line LIMIT ?""",
                    (hs_code, r, p, batch["id"], MAX_ACTIONS + 1),
                )
            ]
            if len(actions) > MAX_ACTIONS:
                raise ValueError(
                    "单一商品及伙伴的变动记录超过 2000 条，未截断处理，请分表核对"
                )
    return {
        "version": 1,
        "reporter": r,
        "partner": p,
        "hs_code": hs_code,
        "wits_error": error,
        "wits": dict(state) if state else {},
        "annual": annual,
        "wto": meta,
        "actions": actions,
    }


def _window(day):
    # Twelve full months strictly before the implementation/observation month.
    day = min(day, date.today())
    end = day.year * 12 + day.month - 2
    return [f"{i // 12:04}{i % 12 + 1:02}" for i in range(end - 11, end + 1)]


def _trade(db, reporter, hs_code, edition, day):
    months = _window(day)
    common = {"period_from": months[0], "period_to": months[-1], "edition": edition}

    def missing(reason):
        return dict(common, reason=reason)

    if not re.fullmatch("H[0-6]", edition):
        return missing("缺少可直接匹配的 HS 版本，未跨版本合并。")
    iso = wits.MARKETS.get(reporter, [""])[0]
    if not re.fullmatch("[A-Z]{3}", iso):
        return missing("未找到唯一的报告方 ISO3。")
    # Do not assume WITS and Comtrade numbers are interchangeable (e.g. 840/842).
    ids = set(
        db.scalars(
            select(Availability.reporter_code)
            .where(
                Availability.reporter_iso == iso,
                Availability.classification_code == edition,
                Availability.period.between(months[0], months[-1]),
            )
            .distinct()
        )
    )
    if len(ids) != 1 or not ids.issubset(INDIVIDUAL_REPORTERS):
        return missing("本地没有该期间和版本的唯一报告方匹配。")
    code = ids.pop()
    sums = defaultdict(list)
    labels = {}
    evidence = []
    for fact in iter_monthly_facts(
        db,
        classification_code=edition,
        cmd_code=hs_code,
        period_from=months[0],
        period_to=months[-1],
        reporter_code=code,
        flow_code="M",
    ):
        if fact["status"] != "verified":
            continue
        for pc, item in fact["partners"].items():
            v = item["primary_value"]
            if v is None or (pc != 0 and pc not in INDIVIDUAL_PARTNERS):
                continue
            labels[pc] = item["partner_desc"] or str(pc)
            sums[pc].append(v)
            if pc == 0:
                evidence.append(
                    {
                        "period": fact["period"],
                        "file_id": item["file_id"],
                        "task_id": item["task_id"],
                    }
                )
    if not sums:
        return missing("未检出匹配的已核验月度进口记录。")
    world = sums.pop(0, [])
    top = sorted(sums, key=lambda pc: (-math.fsum(sums[pc]), pc))[:5]
    return dict(
        common,
        reporter_code=code,
        months=len(world),
        usd=math.fsum(world) if world else None,
        evidence=evidence,
        suppliers=[
            {
                "code": pc,
                "name": labels[pc],
                "usd": math.fsum(sums[pc]),
                "months": len(sums[pc]),
            }
            for pc in top
        ],
    )


def context(db, repo, reporter, hs_code, edition, day, product, external):
    if external:
        trade = {"reason": "外部采集器未在本机核验月度文件。"}
    else:
        try:
            trade = _trade(db, wits.area(reporter), hs_code, edition, day)
        except (SQLAlchemyError, OSError, ValueError):
            trade = {"reason": "本地贸易统计暂不可用。"}
    companies = repo.product_matches(product.strip())
    return {
        "version": 1,
        "reporter": wits.area(reporter),
        "hs_code": hs_code,
        "trade": trade,
        "companies": companies,
    }
