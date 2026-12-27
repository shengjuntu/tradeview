"""Quarter-end reporting snapshots, preserving observed statement revisions."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from trade_view.collection.client import CollectionError, normalize_code, normalize_date
from trade_view.collection.repository import plain
from trade_view.server.jobs import JobCancelled
from .adapters import OFFICIAL_ROW_LIMITS

# The four entries mirror the separate statement and indicator contracts.
TABLES = {'income': ('利润表', '营业收入', 'revenue'), 'balancesheet': ('资产负债表', '资产总计', 'total_assets'),
          'cashflow': ('现金流量表', '经营现金流净额', 'n_cashflow_act'), 'fina_indicator': ('财务指标', '每股收益', 'eps')}
QUARTERS = ('0331', '0630', '0930', '1231')
JOB = 'quarterly_reports'
PAGE_SIZE = 1000


def period_key(value):
    period = normalize_date(value)
    if period[4:] not in QUARTERS:
        raise ValueError('请选择季度末报告期。')
    return period


def cells(payload):
    return [(table, code) for table in payload['tables'] for code in (payload['symbols'] or [''])]


class QuarterlyStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / 'fundamentals' / 'quarterly.sqlite'
        self.path.parent.mkdir(exist_ok=True, parents=True)
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS reports(
                  period TEXT NOT NULL, dataset TEXT NOT NULL, code TEXT NOT NULL,
                  disclosed TEXT, report_type TEXT, revision TEXT NOT NULL, payload TEXT NOT NULL,
                  first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                  PRIMARY KEY(period,dataset,code,revision));
                CREATE INDEX IF NOT EXISTS reports_by_code ON reports(code,period,dataset);
                CREATE TABLE IF NOT EXISTS attempts(
                  job_id TEXT, period TEXT, dataset TEXT, code TEXT, status TEXT, count INTEGER,
                  observed_at TEXT, error TEXT, request_scope TEXT, PRIMARY KEY(job_id,period,dataset,code));
                CREATE INDEX IF NOT EXISTS attempts_by_period ON attempts(period,dataset,observed_at);
            """)
            if 'request_scope' not in {r[1] for r in db.execute('PRAGMA table_info(attempts)')}:
                db.execute('ALTER TABLE attempts ADD COLUMN request_scope TEXT')

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def coverage(self, period, symbols=()):
        scope = ' AND code IN (' + ','.join('?' for _ in symbols) + ')' if symbols else ''
        with closing(self.connect()) as db:
            stats = {row['dataset']: dict(row) for row in db.execute("""
                SELECT dataset,count(*) AS versions,count(DISTINCT code) AS companies,
                       max(disclosed) AS latest_disclosure
                FROM reports WHERE period=?""" + scope + ' GROUP BY dataset', [period, *symbols])}
            attempts = db.execute("""
                SELECT dataset,code,status,count,observed_at,error,job_id FROM attempts WHERE period=?
                AND request_scope=? ORDER BY observed_at DESC,rowid DESC LIMIT 12""",
                [period, json.dumps(sorted(symbols), separators=(',', ':'))]).fetchall()
        return {'period': period, 'items': [
            {'table': table, 'label': info[0], 'metric_label': info[1],
             'companies': stats.get(table, {}).get('companies', 0), 'versions': stats.get(table, {}).get('versions', 0),
             'latest_disclosure': stats.get(table, {}).get('latest_disclosure')} for table, info in TABLES.items()],
            'attempts': [dict(row) for row in attempts]}

    def reports(self, period, table, symbols, limit, offset):
        if table not in TABLES:
            raise ValueError('未知财务报表类型。')
        where = 'period=? AND dataset=?'
        if symbols:
            where += ' AND code IN (' + ','.join('?' for _ in symbols) + ')'
        args = [period, table, *symbols]
        with closing(self.connect()) as db:
            db.execute('BEGIN')
            total = db.execute('SELECT count(*) FROM reports WHERE ' + where, args).fetchone()[0]
            rows = db.execute('SELECT code,disclosed,report_type,payload,last_seen FROM reports WHERE ' + where +
                              ' ORDER BY code,disclosed DESC,first_seen DESC,revision LIMIT ? OFFSET ?', [*args,limit,offset]).fetchall()
        return {'total': total, 'period': period, 'table': table, 'metric_label': TABLES[table][1], 'items': [
            {'ts_code': r['code'], 'disclosure_date': r['disclosed'], 'report_type': r['report_type'],
             'metric': json.loads(r['payload']).get(TABLES[table][2]), 'fields': json.loads(r['payload']),
             'last_seen': r['last_seen']} for r in rows]}

    def finished(self, job_id):
        with closing(self.connect()) as db:
            return {(r[0], r[1]) for r in db.execute("SELECT dataset,code FROM attempts WHERE job_id=? AND status='success'", [job_id])}

    def persist(self, job_id, period, table, code, rows, status, error, symbols):
        stamp = datetime.now(timezone.utc).isoformat()
        with closing(self.connect()) as db, db:
            if rows:
                db.executemany("""INSERT INTO reports VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(period,dataset,code,revision) DO UPDATE SET last_seen=excluded.last_seen""",
                    ((period, table, symbol, disclosed, report_type, revision, payload, stamp, stamp)
                     for revision, (symbol,disclosed,report_type,payload) in rows.items()))
            db.execute('INSERT OR REPLACE INTO attempts VALUES(?,?,?,?,?,?,?,?,?)',
                       [job_id, period, table, code, status, len(rows), stamp, error,
                        json.dumps(sorted(symbols), separators=(',', ':'))])


def _fetch_pages(client, table, period, code, check):
    params = {'period': period}
    if code:
        params['ts_code'] = code
    offset = 0
    seen = {}
    for _ in range(300):
        check()
        if code:
            # The regular endpoint documents a single stock and quarter scope.
            # Passing an undocumented offset can repeat the same exact filing.
            frame = client.quarterly(table, **params)
            cap = OFFICIAL_ROW_LIMITS.get(table)
            if cap and len(frame) >= cap:
                raise ValueError(f'单股财报返回达到 {cap} 行上限，原有记录已保留。可选择全市场 VIP 按季采集。')
        else:
            frame = client.quarterly(table, **params, limit=PAGE_SIZE, offset=offset)
        if frame.empty:
            return seen
        page = set()
        for raw in frame.to_dict(orient='records'):
            record = plain(raw)
            symbol = normalize_code(record.get('ts_code'))
            if (code and code != symbol) or normalize_date(record.get('end_date')) != period:
                raise ValueError('上游返回了所选股票或报告期以外的数据。')
            record['end_date'], record['ts_code'] = period, symbol
            # Native pandas dtypes can depend on other companies in the page.
            # Normalize missing fields and integral floats before fingerprinting so
            # market and single-company requests do not invent extra revisions.
            record = {key: int(value) if isinstance(value, float) and value.is_integer() else value
                      for key, value in record.items() if value is not None}
            for date_column in ('ann_date', 'f_ann_date'):
                if record.get(date_column):
                    record[date_column] = normalize_date(record[date_column])
            disclosed = record.get('f_ann_date') or record.get('ann_date')
            payload = json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            key = hashlib.sha256(payload.encode()).hexdigest()
            if key in seen and key not in page:
                raise ValueError('上游分页重复或重叠，本次范围未写入。可改选股票后重试。')
            page.add(key)
            seen[key] = (symbol, disclosed or None, record.get('report_type'), payload)
        if code:
            return seen
        # A short market page can reflect an undocumented tighter cap. Probe the next
        # offset even then. If the upstream ignores offsets, it cannot report success.
        offset += len(frame)
    raise ValueError('财报查询超过分页上限，可按股票分批重试。')


def run_quarterly(store, client, jm, job_id, payload):
    period = payload['period']
    units = cells(payload)
    old = set(tuple(pair) for pair in payload.get('completed', []))
    successes = len(old)
    empty = failed = revisions = tried = 0
    message = None
    jm.start_job(job_id, len(units), '正在采集季度财报')
    for seq, (table, code) in enumerate(units, 1):
        if (table,code) in old:
            # Propagate confirmed checkpoints across chained retries/interruption.
            continue
        jm.check_cancelled(job_id)
        item = f"{TABLES[table][0]} · {code or '全市场'}"
        jm.set_progress(job_id, successes + empty + failed, total=len(units), current_item=item)
        error = None
        try:
            rows = _fetch_pages(client, table, period, code, lambda: jm.check_cancelled(job_id))
            jm.check_cancelled(job_id)
            status = 'success' if rows else 'empty'
            error = None if rows else '该范围暂无已披露数据'
            store.persist(job_id, period, table, code, rows, status, error, payload['symbols'])
            successes += bool(rows)
            empty += not rows
            revisions += len(rows)
        except JobCancelled:
            raise
        except (ValueError, CollectionError) as exc:
            rows, status, error = {}, 'failed', client.sanitize(exc)
            store.persist(job_id, period, table, code, {}, status, error, payload['symbols'])
            failed += 1
        tried += 1
        jm.record_item(job_id,seq,item,status,rows=len(rows),message=error or '已写入季度库',
                       detail={'table':table,'ts_code':code,'period':period})
        jm.set_progress(job_id,successes + empty + failed,total=len(units),current_item=item,
                        success_count=successes-len(old),failed_count=failed,skipped_count=len(old))
        message = message or error
        if status == 'failed' and client.access_error(error):
            break
    pending = len(units) - len(old) - tried
    status = 'success' if not (failed or empty or pending) else ('partial' if successes or empty else 'failed')
    return {'status':status,'period':period,'successful':successes,'empty':empty,'failed':failed,
            'skipped':len(old),'pending':pending,'returned_versions':revisions,'message':message}
