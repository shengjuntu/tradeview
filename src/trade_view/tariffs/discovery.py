"""Local discovery index. Each successful market replaces its own previous view atomically."""

from __future__ import annotations

import json
import re
import sqlite3
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from itertools import groupby
from pathlib import Path

from . import store, wits
from .store import digest, encode, stamp

# Narrative topic labels. Never use them as customs classifications.
TOPICS = """活动物|肉类|水产品|乳蛋蜂蜜|其他动物产品|活树与花卉|蔬菜|水果与坚果|咖啡茶香料|谷物
制粉产品|油籽与种子|植物提取物|编结植物材料|动植物油脂|肉与水产制品|糖与糖食|可可与巧克力|谷物及糕点|果蔬制品
杂项食品|饮料与酒醋|饲料与食品残渣|烟草制品|盐与石料|矿砂与矿渣|能源与矿物油|无机化学品|有机化学品|药品
肥料|染料与涂料|香精与化妆品|清洁与润滑用品|蛋白质与酶|第 36 章|感光材料|杂项化学品|塑料制品|橡胶制品
皮革|皮具与箱包|毛皮|木材与木制品|软木|编织品|纸浆|纸与纸板|印刷品|蚕丝
羊毛|棉花与棉织品|其他植物纤维|化纤长丝|化纤短纤|无纺布与绳索|地毯|特种织物|工业用纺织品|针织物
针织服装|非针织服装|其他纺织制品|鞋靴|帽子|雨伞与手杖|羽毛与人造花|石材制品|陶瓷|玻璃
珠宝与贵金属|钢铁|钢铁制品|铜制品|镍制品|铝制品|第 77 章|铅制品|锌制品|锡制品
其他贱金属|工具|金属杂项制品|机械设备|电气电子设备|轨道交通|车辆与零部件|航空器|船舶|精密仪器
钟表|乐器|第 93 章|家具与灯具|玩具与运动用品|杂项制品|艺术与收藏品|第 98 章|第 99 章""".replace(
    "\n", "|"
).split("|")


def topic(code):
    n = int(code[:2])
    return TOPICS[n - 1] if 1 <= n <= len(TOPICS) else code


def dbfile(root):
    return Path(root) / "tariffs" / "discovery.sqlite3"


SCHEMA = """
CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, plan TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cache (code TEXT, year INTEGER, checked REAL, payload BLOB, PRIMARY KEY(code,year));
CREATE TABLE IF NOT EXISTS names (hs TEXT PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS coverage (scope TEXT PRIMARY KEY, meta TEXT);
CREATE TABLE IF NOT EXISTS bundles (
  id TEXT PRIMARY KEY, scope TEXT, reporter TEXT, day TEXT, direction INTEGER,
  peak REAL, size INTEGER, china INTEGER, description TEXT, data BLOB, codes TEXT
);
CREATE INDEX IF NOT EXISTS bundle_scope ON bundles(scope);
CREATE INDEX IF NOT EXISTS bundle_date ON bundles(day,peak);
"""


@contextmanager
def connect(root):
    path = dbfile(root)
    path.parent.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("PRAGMA user_version").fetchone()[0]:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("PRAGMA user_version=1")
        with db:
            yield db
    finally:
        db.close()


def plan(db):
    x = db.execute("SELECT plan FROM config WHERE id=1").fetchone()
    return (
        json.loads(x[0])
        if x
        else {
            "status": "idle",
            "mode": "local",
            "codes": [],
            "year": 0,
            "period": 0,
            "jobs": {},
            "next": 0,
            "started": "",
            "finished": "",
            "lease": 0,
            "token": "",
            "wait": 0,
        }
    )


def save(db, p):
    db.execute("INSERT OR REPLACE INTO config VALUES(1,?)", (encode(p),))


def _group(scope, r):
    if scope == "wto":
        # A measure can cover several origins. A date alone is not proof of one instrument.
        ref = r["reference"].strip()
        measure = r["measure"].strip()
        label = (measure, ref, "") if (measure or ref) else ("", "", r["hs"][:2])
    else:
        label = (r["edition"], "", r["hs"][:2])
    return (r["reporter"], r["day"], 1 if r["delta"] > 0 else -1, *label)


def _bundle(scope, rows, meta, seen):
    rows.sort(key=lambda r: (-abs(r["delta"]), r["hs"], r["partner"]))
    top = rows[0]
    position = _group(scope, top)
    codes = sorted({x["hs"] for x in rows})
    partners = sorted({x["partner"] for x in rows})
    labels = list(dict.fromkeys(topic(x) for x in codes))
    signature = digest(
        encode(
            [
                position,
                scope,
                [
                    [
                        x["hs"],
                        x["partner"],
                        x["edition"],
                        x["before"],
                        x["after"],
                        x["delta"],
                    ]
                    for x in rows
                ],
            ]
        ).encode()
    )
    changes = sum(x.get("lines", [0, 0])[0] != x.get("lines", [0, 0])[1] for x in rows)
    item = {
        "id": signature,
        "source": "WTO" if scope == "wto" else "WITS",
        "reporter": top["reporter"],
        "day": top["day"],
        "direction": position[2],
        "size": len(codes),
        "n": len(rows),
        "partners": len(partners),
        "china": "156" in partners or top["reporter"] == "156",
        "peak": abs(top["delta"]),
        "sample": top,
        "topics": labels[:3],
        "lines_changed": changes,
        "first": seen.get(signature, meta["checked"]),
        "broad": scope == "wto" and not (position[3] or position[4]),
        "checked": meta["checked"],
    }
    return (
        signature,
        scope,
        top["reporter"],
        top["day"],
        position[2],
        item["peak"],
        len(codes),
        int(item["china"]),
        encode(item),
        zlib.compress(encode(rows).encode()),
        " ".join(codes),
    )


def publish(db, scope, groups, meta):
    seen = {
        r[0]: json.loads(r[1])["first"]
        for r in db.execute(
            "SELECT id,description FROM bundles WHERE scope=?", (scope,)
        )
    }
    db.execute("DELETE FROM bundles WHERE scope=?", (scope,))
    meta["checked"] = stamp()
    n = 0
    for rows in groups:
        db.execute(
            "INSERT INTO bundles VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            _bundle(scope, rows, meta, seen),
        )
        n += 1
    meta["groups"] = n
    db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?)", (scope, encode(meta)))
    return n


def annual_groups(rows, code):
    key = lambda r: _group(code, r)
    for _, items in groupby(sorted(rows, key=key), key):
        yield list(items)


def _wto_row(r):
    a = json.loads(r["data"])
    x, y, d = a["before"], a["after"], a["delta"]
    if x is not None and y is not None:
        if d is not None and abs(y - x - d) > 1e-6:
            return None
        d = round(y - x, 8)
    if d is None:
        return None
    a.update(
        hs=r["hs"],
        partner=r["partner"],
        reporter=r["reporter"],
        day=r["effective"],
        delta=d,
        batch=r["batch"],
        line=r["line"],
        release=r["release"],
        sha=r["sha"],
    )
    return a


def stage_wto(root, staging):
    """Sort on temporary disk. At a given effective date take the newest release per measure."""
    meta = {"lines": 0, "skipped": 0, "changes": 0, "duplicates": 0}
    staging.execute("CREATE TABLE grouped (g TEXT, item TEXT)")
    with store.connection(root) as src:
        src.execute("BEGIN")
        meta["last_batch"] = src.execute(
            "SELECT coalesce(max(id),0) FROM imports WHERE source='wto'"
        ).fetchone()[0]
        cur = src.execute("""SELECT a.*,i.release,i.sha,
          trim(json_extract(a.data,'$.measure')) AS measure,
          trim(json_extract(a.data,'$.edition')) AS edition
          FROM actions a JOIN imports i ON a.batch=i.id WHERE i.source='wto'
          ORDER BY a.reporter,a.partner,a.hs,a.effective,measure,edition,i.release DESC,i.id DESC,a.line""")

        def key(x):
            return tuple(
                x[k]
                for k in (
                    "reporter",
                    "partner",
                    "hs",
                    "effective",
                    "measure",
                    "edition",
                )
            )

        for _, items in groupby(cur, key):
            first = None
            bad = False
            for row in items:
                meta["lines"] += 1
                if first is None:
                    first = row
                    winner = _wto_row(row)
                elif (
                    row["release"] == first["release"]
                    and row["batch"] == first["batch"]
                ):
                    other = _wto_row(row)
                    if (
                        not other
                        or not winner
                        or any(
                            other[k] != winner[k] for k in ("after", "delta", "before")
                        )
                    ):
                        bad = True
                    else:
                        meta["duplicates"] += 1
            if bad or not winner:
                meta["skipped"] += 1
                continue
            if winner["delta"]:
                staging.execute(
                    "INSERT INTO grouped VALUES(?,?)",
                    (encode(_group("wto", winner)), encode(winner)),
                )
                meta["changes"] += 1
    staging.execute("CREATE INDEX sortgroup ON grouped(g)")
    staging.commit()
    return meta


def wto_groups(staging):
    for _, items in groupby(
        staging.execute("SELECT g,item FROM grouped ORDER BY g"), lambda r: r[0]
    ):
        yield [json.loads(r[1]) for r in items]


def _state(db):
    p = plan(db)
    jobs = p["jobs"]
    pending = [k for k, v in jobs.items() if v["status"] in ("pending", "working")]
    failed = {k: v.get("error", "") for k, v in jobs.items() if v["status"] == "failed"}
    skipped = [k for k, v in jobs.items() if v["status"] == "missing"]
    return {
        "status": p["status"],
        "states": {k: v["status"] for k, v in jobs.items()},
        "mode": p["mode"],
        "year": p["year"],
        "codes": p["codes"],
        "period": p["period"],
        "total": len(jobs),
        "done": len(jobs) - len(pending),
        "failed": failed,
        "missing": skipped,
        "current": next(
            (k for k, v in jobs.items() if v["status"] == "working"),
            pending[0] if pending else "",
        ),
        "next": p["next"],
        "started": p["started"],
        "finished": p["finished"],
        "wait": p["wait"],
    }


def report(
    root,
    source="all",
    reporter="",
    direction=0,
    hs="",
    minimum=0,
    china=False,
    page=1,
    order="recent",
):
    with connect(root) as db:
        db.execute("BEGIN")
        active = plan(db)
        valid = ["wto", *active["codes"]]
        allowed = ",".join("?" for _ in valid)
        clauses, args = ["peak>=?", f"scope IN ({allowed})"], [minimum, *valid]
        if source != "all":
            clauses.append("scope='wto'" if source == "WTO" else "scope<>'wto'")
        if reporter:
            clauses.append("reporter=?")
            args.append(wits.area(reporter))
        if direction:
            clauses.append("direction=?")
            args.append(direction)
        if china:
            clauses.append("china=1")
        if hs:
            if not re.fullmatch("(?:[0-9]{2}){1,3}", hs):
                raise ValueError("请使用 2、4 或 6 位商品编码")
            clauses.append("instr(' '||codes,?)>0")
            args.append(" " + hs)
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        if order == "soon":
            clauses.append("length(day)=10 AND day>?")
            args.append(today)
        where = " WHERE " + " AND ".join(clauses)
        ranking = (
            "day ASC,peak DESC,size DESC"
            if order == "soon"
            else "peak DESC,size DESC,day DESC"
            if order == "delta"
            else "size DESC,peak DESC,day DESC"
            if order == "size"
            else "CASE WHEN length(day)=10 AND day>? THEN 1 ELSE 0 END, day DESC,peak DESC,size DESC"
        )
        n = db.execute("SELECT count(*) FROM bundles" + where, args).fetchone()[0]
        if order == "recent":
            args.append(today)
        cards = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT description FROM bundles"
                + where
                + " ORDER BY "
                + ranking
                + ",id LIMIT 12 OFFSET ?",
                (*args, (page - 1) * 12),
            )
        ]
        for x in cards:
            scope = "wto" if x["source"] == "WTO" else x["reporter"]
            x["previous_run"] = active["jobs"].get(scope, {}).get("status") != "ok"
            if hs and not x["sample"]["hs"].startswith(hs):
                blob = db.execute(
                    "SELECT data FROM bundles WHERE id=?", (x["id"],)
                ).fetchone()[0]
                x["sample"] = next(
                    r
                    for r in json.loads(zlib.decompress(blob))
                    if r["hs"].startswith(hs)
                )
        _labels(db, [x["sample"] for x in cards])
        coverage = {
            r[0]: json.loads(r[1])
            for r in db.execute(
                f"SELECT scope,meta FROM coverage WHERE scope IN ({allowed}) ORDER BY scope",
                valid,
            )
        }
        return {
            "version": 1,
            "plan": _state(db),
            "coverage": coverage,
            "items": cards,
            "total": n,
            "page": page,
        }


def _labels(db, rows):
    for r in rows:
        label = db.execute("SELECT name FROM names WHERE hs=?", (r["hs"],)).fetchone()
        r["name"] = label[0] if label else ""
        r["topic"] = topic(r["hs"])


def detail(root, identity, page=1, hs=""):
    with connect(root) as db:
        row = db.execute(
            "SELECT b.description,b.data,c.meta FROM bundles b JOIN coverage c ON b.scope=c.scope WHERE b.id=?",
            (identity,),
        ).fetchone()
        if not row:
            raise ValueError("原组已被新数据替换，请刷新列表")
        items = [
            r for r in json.loads(zlib.decompress(row[1])) if r["hs"].startswith(hs)
        ]
        part = items[(page - 1) * 50 : page * 50]
        _labels(db, part)
        return {
            "version": 1,
            "group": json.loads(row[0]),
            "evidence": json.loads(row[2]),
            "items": part,
            "total": len(items),
            "page": page,
        }
