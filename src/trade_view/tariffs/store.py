"""Durable product histories. Changes are committed as complete, immutable batches."""

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from . import wits

DDL = """
CREATE TABLE IF NOT EXISTS imports(
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_name TEXT NOT NULL,
 release TEXT NOT NULL, created TEXT NOT NULL, sha TEXT NOT NULL,
 settings TEXT NOT NULL, n INTEGER NOT NULL, raw BLOB, identity TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS cache(
 series TEXT PRIMARY KEY, batch INTEGER REFERENCES imports(id), checked TEXT, empty INTEGER, started INTEGER
);
CREATE TABLE IF NOT EXISTS annual(
 batch INTEGER NOT NULL REFERENCES imports(id), year INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(batch,year)
);
CREATE TABLE IF NOT EXISTS actions(
 batch INTEGER NOT NULL REFERENCES imports(id), reporter TEXT NOT NULL, partner TEXT NOT NULL,
 hs TEXT NOT NULL, effective TEXT NOT NULL, line INTEGER NOT NULL, data TEXT NOT NULL,
 PRIMARY KEY(batch,line)
);
CREATE INDEX IF NOT EXISTS policy_lookup ON actions(hs,reporter,partner,batch,effective);
"""
_LOCKS = [Lock() for _ in range(32)]
_INIT = Lock()


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def connection(root):
    folder = Path(root) / 'tariffs'
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / 'history.sqlite3', timeout=20)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        if db.execute('PRAGMA user_version').fetchone()[0] == 0:
            with _INIT:
                db.execute('PRAGMA journal_mode=WAL')
                db.executescript(DDL)
                db.execute('PRAGMA user_version=1')
        with db:
            yield db
    finally:
        db.close()


def sync(root, reporter, partner, hs_code, method, *, force=False):
    dims = (reporter, partner, hs_code, method)
    url = wits.series_url(*dims)
    key = '/'.join(dims)
    with _LOCKS[hash(key) % len(_LOCKS)]:
        started = time.time_ns()
        with connection(root) as db:
            entry = db.execute('SELECT * FROM cache WHERE series=?', (key,)).fetchone()
            if entry and not force and 0 <= started - entry['started'] < 86400 * 10**9:
                return {'cached': True, 'empty': bool(entry['empty']), 'url': url}
        url, raw, rows = wits.retrieve(*dims)
        now = stamp()
        with connection(root) as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM cache WHERE series=?', (key,)).fetchone()
            if old and old['started'] > started:
                return {'cached': True, 'empty': bool(old['empty']), 'url': url}
            batch = old['batch'] if old else None
            if rows:
                # A regenerated SDMX header alone does not constitute a revision.
                identity = digest(encode([key, rows]).encode())
                prior = db.execute('SELECT id FROM imports WHERE identity=?', (identity,)).fetchone()
                if prior:
                    batch = prior[0]
                else:
                    batch = db.execute(
                        "INSERT INTO imports(source,source_name,release,created,sha,settings,n,raw,identity) VALUES('wits',?,?,?,?,?,?,?,?)",
                        (url, '', now, digest(raw), encode(dims), len(rows), raw, identity),
                    ).lastrowid
                    db.executemany(
                        'INSERT INTO annual VALUES(?,?,?)',
                        ((batch, row['year'], encode(row)) for row in rows),
                    )
            db.execute(
                'INSERT OR REPLACE INTO cache VALUES(?,?,?,?,?)',
                (key, batch, now, int(not rows), started),
            )
        return {'cached': False, 'empty': not rows, 'url': url}


def history(root, reporter, partner, hs_code, method, start, end, batch=None, page=1):
    key = '/'.join([reporter, partner, hs_code, method])
    with connection(root) as db:
        entry = db.execute(
            'SELECT cache.*,imports.source_name AS url, imports.created, imports.sha FROM cache LEFT JOIN imports ON cache.batch=imports.id WHERE series=?',
            (key,),
        ).fetchone()
        annual = (
            []
            if not entry
            else [
                json.loads(r[0])
                for r in db.execute(
                    'SELECT data FROM annual WHERE batch=? AND year BETWEEN ? AND ? ORDER BY year',
                    (entry['batch'], start, end),
                )
            ]
        )
        args = [hs_code, reporter, partner]
        # A release can contain several files. Never mix different releases by default.
        choices = [
            dict(r)
            for r in db.execute(
                """SELECT i.id,i.source_name,i.release,i.created,i.sha,i.settings
              FROM imports i WHERE i.source='wto' AND EXISTS
              (SELECT 1 FROM actions a WHERE a.hs=? AND a.reporter=? AND a.partner=? AND a.batch=i.id)
              ORDER BY i.release DESC,i.id DESC""",
                args,
            )
        ]
        for c in choices:
            c['member'] = json.loads(c.pop('settings'))['member']
        if batch is not None and not any(c['id'] == batch for c in choices):
            raise ValueError('该批次没有当前商品和伙伴的记录')
        active = batch or (choices[0]['id'] if choices else None)
        bounds = (*args, active, f'{start:04d}-01-01', f'{end:04d}-12-31')
        where = 'FROM actions WHERE hs=? AND reporter=? AND partner=? AND batch=? AND effective BETWEEN ? AND ?'
        count = db.execute('SELECT count(*) ' + where, bounds).fetchone()[0]
        actions = [
            dict(line=r[0], effective=r[1], **json.loads(r[2]))
            for r in db.execute(
                'SELECT line,effective,data '
                + where
                + ' ORDER BY effective DESC,line LIMIT 50 OFFSET ?',
                (*bounds, (page - 1) * 50),
            )
        ]
        return dict(
            series=dict(entry) if entry else None,
            annual=annual,
            choices=choices,
            batch=active,
            actions=actions,
            total=count,
            page=page,
        )


def catalogue(root):
    with connection(root) as db:
        rows = [
            dict(r)
            for r in db.execute("""SELECT id,source_name,release,created,sha,n,settings FROM imports
            WHERE source='wto' ORDER BY id DESC LIMIT 30""")
        ]
        for r in rows:
            r['member'] = json.loads(r.pop('settings'))['member']
            r['example'] = dict(
                db.execute(
                    'SELECT reporter,partner,hs,effective FROM actions WHERE batch=? ORDER BY line LIMIT 1',
                    (r['id'],),
                ).fetchone()
            )
        recent = [
            dict(r)
            for r in db.execute('SELECT series,checked,empty FROM cache ORDER BY started DESC LIMIT 10')
        ]
        return dict(imports=rows, recent=recent)
