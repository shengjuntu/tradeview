"""Commit original and parsed years in one short transaction after validation."""

import gzip
import hashlib
import io
import json
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from xml.etree.ElementTree import ParseError
from zipfile import ZipFile, ZipInfo

import httpx

from . import export_value, nbs, processing, production, satellite, world
from .analysis import validate
from .catalog import (
    ANNUAL_FILES,
    ANNUAL_WORKBOOKS,
    SOURCES,
    WORLD_FILES,
    default_year,
    wiod_member,
)
from .parse import parse

LIMIT = 96 * 1024**2


WORLD_LIMIT = 192 * 1024**2
_compile_lock = Lock()


def file_limit(key):
    if key == processing.EXTENDED:
        return 512 * 1024**2
    return WORLD_LIMIT if key in WORLD_FILES else LIMIT


def download(source, progress, year=None):
    if year is None:
        year = default_year(source.kind) if source.kind in ANNUAL_FILES else 2020
    entry = ANNUAL_FILES.get(source.kind, {}).get(str(year))
    if source.kind in ANNUAL_FILES and not entry:
        raise ValueError("该发布版未登记这个年份")
    if entry and not entry["url"]:
        raise ValueError("此年份需要导入原始年度 CSV 或官方发布包")
    limit = file_limit(source.kind)
    parts = []
    with httpx.Client(
        timeout=httpx.Timeout(70, connect=20),
        follow_redirects=True,
        headers={"User-Agent": "TradeView/5.33 (public input-output tables)"},
    ) as client:
        urls = entry.get("urls", [entry["url"]]) if entry else source.urls
        received = 0
        for url in urls:
            with client.stream("GET", url) as response:
                if response.status_code == 403 and source.kind == processing.EXTENDED:
                    raise ValueError(
                        f"OECD 拒绝本次下载（HTTP 403）。可在所选年份导入官方 {entry['bundle']} 或 {entry['name']}。"
                    )
                response.raise_for_status()
                buf = io.BytesIO()
                for block in response.iter_bytes(256 * 1024):
                    if received + buf.tell() + len(block) > limit:
                        raise ValueError(f"下载大小超过 {limit // 1024**2} MiB")
                    buf.write(block)
                    progress(
                        received + buf.tell(),
                        0
                        if len(urls) > 1
                        else int(response.headers.get("content-length") or 0),
                    )
                received += buf.tell()
                parts.append(buf.getvalue())
    if source.kind == nbs.SOURCE:
        return nbs.bundle(year, parts), entry["name"]
    if entry:
        return parts[0], entry.get("bundle", entry["name"])
    if source.kind == "yearbook":
        return pack_plates(source, parts), "NBS-2023-yearbook.zip"
    if source.kind == "wiod":
        # Archive the country workbook so a later upload of that file deduplicates.
        with ZipFile(io.BytesIO(parts[0])) as z:
            member = z.getinfo(wiod_member(source))
            if member.file_size > LIMIT:
                raise ValueError("WIOD 工作簿超过大小上限")
            return z.read(member), member.filename
    if source.kind == "nesdc":
        return parts[0], "NESDC-2021-16.xlsx"
    if source.kind == "estat":
        return parts[0], "naio_10_cp1700_" + source.region + f"_{source.years[0]}.json"
    return parts[0], url.rsplit("/", 1)[-1]


def pack_plates(source, parts):
    out = io.BytesIO()
    with ZipFile(out, "w") as z:
        for url, body in zip(source.urls, parts):
            z.writestr(ZipInfo(url.rsplit("/", 1)[-1]), body)
    return out.getvalue()


class Store:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "input_output"
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "catalog.sqlite"
        with closing(self.connect()) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS revision(
                id INTEGER PRIMARY KEY, source TEXT NOT NULL, sha TEXT NOT NULL,
                filename TEXT NOT NULL, acquired TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                original BLOB NOT NULL, UNIQUE(source,sha));
            CREATE TABLE IF NOT EXISTS annual(
                revision INTEGER NOT NULL, year INTEGER NOT NULL, data BLOB NOT NULL,
                PRIMARY KEY(revision,year), FOREIGN KEY(revision) REFERENCES revision(id));
            CREATE TABLE IF NOT EXISTS world_block(
                revision INTEGER NOT NULL, year INTEGER NOT NULL, country TEXT NOT NULL, data BLOB NOT NULL,
                PRIMARY KEY(revision,year,country), FOREIGN KEY(revision,year) REFERENCES annual(revision,year));
            CREATE TABLE IF NOT EXISTS export_block(
                revision INTEGER NOT NULL, year INTEGER NOT NULL, method TEXT NOT NULL, country TEXT NOT NULL,
                data BLOB NOT NULL, PRIMARY KEY(revision,year,method,country),
                FOREIGN KEY(revision,year) REFERENCES annual(revision,year));
            CREATE TABLE IF NOT EXISTS production_length(
                revision INTEGER NOT NULL, year INTEGER NOT NULL, method TEXT NOT NULL, country TEXT NOT NULL,
                data BLOB NOT NULL, PRIMARY KEY(revision,year,method,country),
                FOREIGN KEY(revision,year) REFERENCES annual(revision,year));
            CREATE TABLE IF NOT EXISTS import_attempt(
                id INTEGER PRIMARY KEY, source TEXT NOT NULL, filename TEXT NOT NULL,
                status TEXT NOT NULL, message TEXT NOT NULL, finished TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS satellite_source(
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL DEFAULT '',
                edition TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(name,provider,edition));
            CREATE TABLE IF NOT EXISTS satellite_revision(
                id INTEGER PRIMARY KEY, base_revision INTEGER NOT NULL, year INTEGER NOT NULL,
                sha TEXT NOT NULL, filename TEXT NOT NULL, acquired TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                original BLOB NOT NULL, data BLOB NOT NULL, source_id INTEGER,
                UNIQUE(base_revision,year,sha), FOREIGN KEY(base_revision) REFERENCES revision(id));
            """)
            satellite_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(satellite_revision)")
            }
            if "source_id" not in satellite_columns:
                db.execute("ALTER TABLE satellite_revision ADD COLUMN source_id INTEGER")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def install(self, key, payload, name, year=None, checkpoint=None):
        if year is None:
            year = default_year(key)
        if key in ANNUAL_FILES and year not in SOURCES[key].years:
            raise ValueError("该发布版未登记这个年份")
        limit = file_limit(key)
        if len(payload) > limit:
            raise ValueError(f"文件超过 {limit // 1024**2} MiB")
        # Only one multi-country solve may hold dense matrices in this process.
        with _compile_lock if key in WORLD_FILES else nullcontext():
            if checkpoint:
                checkpoint()
            return self._install(key, payload, name, year, checkpoint)

    def _install(self, key, payload, name, selected_year, checkpoint):
        source = SOURCES[key]
        if key == nbs.SOURCE:
            payload = nbs.original(selected_year, payload)
            name = ANNUAL_FILES[key][str(selected_year)]["name"]
        if source.kind == "yearbook":
            with ZipFile(io.BytesIO(payload)) as z:
                names = [url.rsplit("/", 1)[-1] for url in source.urls]
                if sorted(z.namelist()) != sorted(names) or any(
                    z.getinfo(n).file_size > 8 * 1024**2 for n in names
                ):
                    raise ValueError("请导入只含两张国家统计局原始图版的 ZIP")
                payload = pack_plates(source, [z.read(n) for n in names])
                name = "NBS-2023-yearbook.zip"
        if source.kind == "wiod":
            with ZipFile(io.BytesIO(payload)) as z:
                if wiod_member(source) in z.namelist():
                    member = z.getinfo(wiod_member(source))
                    if member.file_size > LIMIT:
                        raise ValueError("WIOD 工作簿超过大小上限")
                    payload, name = z.read(member), member.filename
        blocks = {}
        if key in WORLD_FILES and key not in processing.SOURCES:
            payload, name = world.original(key, selected_year, payload, name)
        digest = hashlib.sha256(payload).hexdigest()
        with closing(self.connect()) as db:
            old = db.execute(
                "SELECT id FROM revision WHERE source=? AND sha=?", (key, digest)
            ).fetchone()
            if old:
                if (
                    key in ANNUAL_FILES
                    and not db.execute(
                        "SELECT 1 FROM annual WHERE revision=? AND year=?",
                        (old[0], selected_year),
                    ).fetchone()
                ):
                    raise ValueError("同一原件已经按其他年份入库，请核对文件年份")
                return {"revision": old[0], "added": False}
        if key == nbs.SOURCE:
            years = {selected_year: nbs.compile_table(selected_year)}
        elif key == processing.EXTENDED:
            years, name = processing.read_extended(
                payload, name, selected_year, checkpoint
            )
        elif key == processing.SOURCE:
            years, name = processing.read_years(
                payload, name, selected_year, checkpoint
            )
        elif key in WORLD_FILES:
            try:
                accounts = world.read_accounts(key, payload, selected_year)
            except (KeyError, IndexError, ParseError) as exc:
                raise ValueError("跨国原表缺少完整的标识或工作表") from exc
            if checkpoint:
                checkpoint()
            meta, blocks = world.compile_accounts(accounts, selected_year)
            years = {selected_year: meta}
        else:
            years = (
                parse(source, payload, selected_year=selected_year)
                if key in ANNUAL_WORKBOOKS
                else parse(source, payload)
            )
        packed = []
        for year, t in years.items():
            if key not in WORLD_FILES:
                validate(t)
            packed.append(
                (
                    year,
                    gzip.compress(
                        json.dumps(t, allow_nan=False, ensure_ascii=False).encode(),
                        compresslevel=3,
                    ),
                )
            )
        with closing(self.connect()) as db, db:
            if checkpoint:
                checkpoint()
            cur = db.execute(
                "INSERT OR IGNORE INTO revision(source,sha,filename,original) VALUES(?,?,?,?)",
                (key, digest, Path(name).name, payload),
            )
            if cur.rowcount == 0:
                return {
                    "revision": db.execute(
                        "SELECT id FROM revision WHERE source=? AND sha=?",
                        (key, digest),
                    ).fetchone()[0],
                    "added": False,
                }
            revision = cur.lastrowid
            db.executemany(
                "INSERT INTO annual VALUES(?,?,?)",
                [(revision, year, data) for year, data in packed],
            )
            db.executemany(
                "INSERT INTO world_block VALUES(?,?,?,?)",
                ((revision, selected_year, c, b) for c, b in blocks.items()),
            )
            if checkpoint:
                checkpoint()
        return {"revision": revision, "added": True}

    def partners(self, rev, year, meta, origin, destination, sector):
        with closing(self.connect()) as db:

            def block(country):
                row = db.execute(
                    "SELECT data FROM world_block WHERE revision=? AND year=? AND country=?",
                    (rev, year, country),
                ).fetchone()
                if row is None:
                    raise RuntimeError("已入库版本缺少国家矩阵块")
                return row[0]

            return world.bilateral(meta, block, origin, destination, sector)

    def _world_accounts(self, rev, year, meta):
        _, raw = self.raw(rev)
        accounts = world.read_accounts(meta["source"], raw, year)
        del raw
        if (
            accounts.countries != meta["source_codes"]
            or accounts.sectors != meta["codes"]
        ):
            raise ValueError("原表的国家或行业与入库记录不一致")
        return accounts

    def processing_report(self, rev, reference, sector, partner):
        result = processing.report(reference, sector, partner)
        series = []
        seen = set()
        with closing(self.connect()) as db:
            rows = db.execute(
                """
                SELECT a.revision,a.year,a.data FROM annual a JOIN revision r ON a.revision=r.id
                WHERE r.source=? ORDER BY a.year,a.revision DESC
            """,
                (reference["source"],),
            )
            for entry in rows:
                year = entry["year"]
                if year in seen:
                    continue
                active = year == reference["year"]
                t = reference if active else json.loads(gzip.decompress(entry["data"]))
                if any(
                    t[k] != reference[k]
                    for k in ("method", "codes", "unit", "countries", "names")
                ):
                    continue
                seen.add(year)
                item = (
                    result
                    if active
                    else processing.report(t, sector, partner, include_sectors=False)
                )
                series.append(
                    {
                        "revision": rev if active else entry["revision"],
                        "year": year,
                        "exports": item["total"]["exports"],
                        "processing": item["cn2"]["exports"],
                        "processing_share": item["processing_share"],
                        "import_share": item["total"]["import_share"],
                        "member_sha": t["member_sha"],
                    }
                )
        return {**result, "series": series, "revision": rev}

    def has_lengths(self, rev, year):
        with closing(self.connect()) as db:
            return (
                db.execute(
                    "SELECT 1 FROM production_length WHERE revision=? AND year=? AND method=? LIMIT 1",
                    (rev, year, production.METHOD),
                ).fetchone()
                is not None
            )

    def build_lengths(self, rev, year, meta, checkpoint=lambda: None):
        with _compile_lock:
            checkpoint()
            if self.has_lengths(rev, year):
                return
            accounts = self._world_accounts(rev, year, meta)
            checkpoint()
            rows = production.calculate(accounts, checkpoint)
            count = len(meta["codes"])
            packed = []
            for i, country in enumerate(meta["countries"]):
                sectors = rows[i * count : (i + 1) * count]
                data = gzip.compress(
                    json.dumps(sectors, allow_nan=False).encode(), compresslevel=3
                )
                packed.append((rev, year, production.METHOD, country, data))
            checkpoint()
            with closing(self.connect()) as db, db:
                db.executemany(
                    "INSERT OR IGNORE INTO production_length VALUES(?,?,?,?,?)", packed
                )
                checkpoint()

    def length_series(self, reference, country, sector):
        if country not in reference["countries"] or sector not in reference["codes"]:
            raise ValueError("请选择原表中的单个经济体和行业")
        index = reference["codes"].index(sector)
        with closing(self.connect()) as db:
            rows = db.execute(
                """
                SELECT a.revision, a.year, r.filename, r.sha, a.data AS meta, p.data
                FROM annual a JOIN revision r ON r.id=a.revision
                LEFT JOIN production_length p ON p.revision=a.revision AND p.year=a.year
                    AND p.method=? AND p.country=?
                WHERE r.source=? ORDER BY a.year, a.revision
            """,
                (production.METHOD, country, reference["source"]),
            ).fetchall()
        series = []
        for row in rows:
            other = json.loads(gzip.decompress(row["meta"]))
            item = {k: row[k] for k in ("revision", "year", "filename", "sha")}
            if not production.compatible(reference, other):
                item.update(
                    state="incompatible", message="行业分类、地区范围或计价口径不同"
                )
            elif row["data"] is None:
                item.update(state="unprepared")
            else:
                values = json.loads(gzip.decompress(row["data"]))[index]
                item.update(state="ready", **values)
            series.append(item)
        return series

    def export_block(self, rev, year, country):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT data FROM export_block WHERE revision=? AND year=? AND method=? AND country=?",
                (rev, year, export_value.METHOD, country),
            ).fetchone()
        return row[0] if row else None

    def build_exports(self, rev, year, meta, checkpoint=lambda: None):
        with _compile_lock:
            checkpoint()
            if self.export_block(rev, year, meta["countries"][0]) is not None:
                return
            accounts = self._world_accounts(rev, year, meta)
            checkpoint()
            blocks = export_value.compile_exports(accounts, checkpoint)
            with closing(self.connect()) as db, db:
                db.executemany(
                    "INSERT OR IGNORE INTO export_block VALUES(?,?,?,?,?)",
                    (
                        (rev, year, export_value.METHOD, c, blocks[i])
                        for i, c in enumerate(meta["countries"])
                    ),
                )
                checkpoint()

    def record_import(self, key, filename, status, message):
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO import_attempt(source,filename,status,message) VALUES(?,?,?,?)",
                (key, filename, status, message),
            )

    def satellite_sources(self):
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT id,name,provider,edition,url,notes,created FROM satellite_source "
                "ORDER BY provider,name,edition,id"
            ).fetchall()
        return [dict(row) for row in rows]

    def create_satellite_source(self, name, provider="", edition="", url="", notes=""):
        values = {
            "name": str(name or "").strip(),
            "provider": str(provider or "").strip(),
            "edition": str(edition or "").strip(),
            "url": str(url or "").strip(),
            "notes": str(notes or "").strip(),
        }
        if not values["name"]:
            raise ValueError("环境账户来源名称不能为空")
        if any(len(values[key]) > limit for key, limit in (("name", 160), ("provider", 160), ("edition", 120), ("url", 1000), ("notes", 2000))):
            raise ValueError("环境账户来源字段过长")
        with closing(self.connect()) as db, db:
            row = db.execute(
                "SELECT id FROM satellite_source WHERE name=? AND provider=? AND edition=?",
                (values["name"], values["provider"], values["edition"]),
            ).fetchone()
            if row:
                source_id = row[0]
                db.execute(
                    "UPDATE satellite_source SET url=?,notes=? WHERE id=?",
                    (values["url"], values["notes"], source_id),
                )
            else:
                source_id = db.execute(
                    "INSERT INTO satellite_source(name,provider,edition,url,notes) VALUES(?,?,?,?,?)",
                    tuple(values[key] for key in ("name", "provider", "edition", "url", "notes")),
                ).lastrowid
        return next(item for item in self.satellite_sources() if item["id"] == source_id)

    def _satellite_source(self, db, source_id):
        if source_id is None:
            return None
        row = db.execute(
            "SELECT id,name,provider,edition,url,notes,created FROM satellite_source WHERE id=?",
            (int(source_id),),
        ).fetchone()
        if not row:
            raise KeyError("环境账户来源不存在")
        return dict(row)

    def install_satellite(self, revision, year, payload, name, source_id=None):
        table = self.annual(revision, year)
        source_id = int(source_id) if source_id is not None else None
        account = satellite.parse(name, payload, table)
        report = satellite.validation_report(account, table)
        if not report["valid"]:
            missing = ", ".join(
                f"{indicator} 缺少 {len(rows)} 行"
                for indicator, rows in report["missing"].items()
            )
            raise ValueError("环境卫星账户模板校验失败：" + missing)
        account["validation"] = report
        account["base_revision"] = revision
        account["year"] = year
        digest = hashlib.sha256(payload).hexdigest()
        packed = gzip.compress(
            json.dumps(account, allow_nan=False, ensure_ascii=False).encode(),
            compresslevel=3,
        )
        with closing(self.connect()) as db, db:
            source = self._satellite_source(db, source_id)
            old = db.execute(
                "SELECT id,source_id FROM satellite_revision WHERE base_revision=? AND year=? AND sha=?",
                (revision, year, digest),
            ).fetchone()
            if old:
                if source_id is not None and old["source_id"] is None:
                    db.execute("UPDATE satellite_revision SET source_id=? WHERE id=?", (source_id, old["id"]))
                result = {"satellite_id": old["id"], "added": False, **satellite.metadata(account, old["id"])}
                result["source"] = source or self._satellite_source(db, old["source_id"])
                return result
            cur = db.execute(
                "INSERT INTO satellite_revision(base_revision,year,sha,filename,original,data,source_id) VALUES(?,?,?,?,?,?,?)",
                (revision, year, digest, Path(name).name, payload, packed, source_id),
            )
            account_id = cur.lastrowid
        result = {"satellite_id": account_id, "added": True, **satellite.metadata(account, account_id)}
        result["source"] = source
        return result

    def satellite(self, revision, year, account_id=None):
        with closing(self.connect()) as db:
            if account_id is None:
                row = db.execute(
                    "SELECT id,filename,sha,acquired,data,source_id FROM satellite_revision "
                    "WHERE base_revision=? AND year=? ORDER BY id DESC LIMIT 1",
                    (revision, year),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT id,filename,sha,acquired,data,source_id FROM satellite_revision "
                    "WHERE id=? AND base_revision=? AND year=?",
                    (account_id, revision, year),
                ).fetchone()
            source = self._satellite_source(db, row["source_id"]) if row else None
        if not row:
            raise KeyError("环境卫星账户不存在")
        account = json.loads(gzip.decompress(row["data"]))
        meta = satellite.metadata(account, row["id"])
        meta.update(filename=row["filename"], sha=row["sha"], acquired=row["acquired"])
        meta["source"] = source
        return account, meta

    def satellite_versions(self, revision, year):
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT id,filename,sha,acquired,data,source_id FROM satellite_revision "
                "WHERE base_revision=? AND year=? ORDER BY id DESC",
                (revision, year),
            ).fetchall()
            result = []
            for row in rows:
                account = json.loads(gzip.decompress(row["data"]))
                item = satellite.metadata(account, row["id"])
                item.update(filename=row["filename"], sha=row["sha"], acquired=row["acquired"])
                item["source"] = self._satellite_source(db, row["source_id"])
                result.append(item)
        return result

    def catalog(self):
        with closing(self.connect()) as db:
            attempts = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM import_attempt ORDER BY id DESC LIMIT 15"
                )
            ]
            latest_rows = db.execute(
                "SELECT source,filename,status,message,finished FROM import_attempt "
                "ORDER BY id DESC"
            ).fetchall()
            rows = db.execute("""SELECT id,source,sha,filename,acquired,year FROM revision
                JOIN annual ON revision.id=annual.revision ORDER BY id DESC,year""").fetchall()
        latest_imports = {}
        for row in latest_rows:
            latest_imports.setdefault(row["source"], dict(row))
        versions = {}
        for row in rows:
            rec = versions.setdefault(
                row["id"],
                {k: row[k] for k in ("id", "source", "sha", "filename", "acquired")},
            )
            rec.setdefault("years", []).append(row["year"])
        return {
            "sources": {
                k: {
                    **asdict(v),
                    **({"year_info": nbs.descriptions()} if k == nbs.SOURCE else {}),
                    **(
                        {
                            "year_pages": {
                                y: e["homepage"] for y, e in ANNUAL_WORKBOOKS[k].items()
                            }
                        }
                        if k in ANNUAL_WORKBOOKS
                        else {}
                    ),
                    **(
                        {
                            **(
                                {
                                    "bundles": {
                                        y: e["bundle"]
                                        for y, e in WORLD_FILES[k].items()
                                    }
                                }
                                if k in processing.SOURCES
                                else {}
                            ),
                            "download_years": [
                                int(y) for y, e in ANNUAL_FILES[k].items() if e["url"]
                            ],
                        }
                        if k in ANNUAL_FILES
                        else {}
                    ),
                }
                for k, v in SOURCES.items()
            },
            "versions": list(versions.values()),
            "imports": attempts,
            "latest_imports": latest_imports,
        }

    def annual(self, rev, year):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT data FROM annual WHERE revision=? AND year=?", (rev, year)
            ).fetchone()
        if not row:
            raise KeyError("版本或年份不存在")
        return json.loads(gzip.decompress(row[0]))

    def raw(self, rev):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT filename,original FROM revision WHERE id=?", (rev,)
            ).fetchone()
        if not row:
            raise KeyError("版本不存在")
        return tuple(row)
