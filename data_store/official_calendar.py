"""Local calendar derived from reviewed exchange closure announcements.

No provider call, paid token, or national compensatory workday calendar.
Unsupported years and conflicting records remain unresolved.
"""
from datetime import date,datetime,time,timedelta
from pathlib import Path
from functools import lru_cache
import hashlib
import json
from zoneinfo import ZoneInfo

SCHEDULE = Path(__file__).resolve().parents[1] / 'config/official_exchange_calendar.json'


@lru_cache(maxsize=4)
def _load_schedule_cached(path: str, modified_ns: int, size_bytes: int):
    """Read the small reviewed calendar once per file revision.

    PIT replay validates many rows against the same static calendar. Re-reading
    and JSON-decoding the file for every row adds avoidable seconds to reviews.
    The mtime and size are part of the cache key so an edited schedule reloads.
    """
    del modified_ns, size_bytes  # cache-key inputs intentionally track file revisions
    return json.loads(Path(path).read_text(encoding='utf-8'))


def calendar_rows(start, end, *, schedule=None):
    if schedule:
        data = schedule
    else:
        stat = SCHEDULE.stat()
        data = _load_schedule_cached(str(SCHEDULE.resolve()), stat.st_mtime_ns, stat.st_size)
    first=date.fromisoformat(start); last=date.fromisoformat(end)
    if first>last: raise ValueError('calendar start after end')
    required=range(first.year,last.year+1)
    if any(str(year) not in data['years'] for year in required):
        return [],data
    result=[]
    day=first
    while day<=last:
        y=data['years'][str(day.year)]
        holiday=any(date.fromisoformat(f'{day.year}-{a}')<=day<=date.fromisoformat(f'{day.year}-{b}') for a,b in y['closed'])
        result.append((day.strftime('%Y%m%d'),int(day.weekday()<5 and not holiday)))
        day+=timedelta(days=1)
    return result,data


def latest_completed_session(moment=None, *, close_cutoff=time(15, 5)):
    """Return the latest official session whose close cutoff has passed.

    This uses only the reviewed local exchange calendar. It does not infer
    sessions from weekdays or from whichever stock table was most recently
    updated.
    """
    shanghai = ZoneInfo("Asia/Shanghai")
    current = moment if moment is not None else datetime.now(shanghai)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("moment must be timezone-aware")
    local = current.astimezone(shanghai)
    start = (local.date() - timedelta(days=30)).isoformat()
    end = local.date().isoformat()
    rows, _ = calendar_rows(start, end)
    if not rows:
        return None
    completed = [day for day, is_open in rows if int(is_open) == 1]
    if (completed and completed[-1] == local.date().strftime("%Y%m%d")
            and local.time().replace(tzinfo=None) < close_cutoff):
        completed.pop()
    return (
        f"{completed[-1][:4]}-{completed[-1][4:6]}-{completed[-1][6:8]}"
        if completed else None
    )


def prospective_target_session(moment, *, after_date=None):
    """First session that has not closed at the request time in Shanghai.

    Pre-open and intraday (before 15:00 Asia/Shanghai) on a trading day are
    treated identically: today's session has not closed yet, so the anchor is
    the latest completed prior session and the first predicted session is
    today. Only after 15:00 Asia/Shanghai (market close) does the target
    advance to the next trading session after today.
    """
    from datetime import time
    from zoneinfo import ZoneInfo

    local = moment.astimezone(ZoneInfo("Asia/Shanghai"))
    start = (date.fromisoformat(after_date) + timedelta(days=1) if after_date
             else local.date() + timedelta(days=int(local.time() >= time(15, 0))))
    for offset in range(21):
        day = (start + timedelta(days=offset)).isoformat()
        rows, _ = calendar_rows(day, day)
        if not rows:
            return None
        if rows[0][1]:
            return day
    return None


def ensure_official_calendar(start, end):
    from data_store.connection import get_conn
    rows,data=calendar_rows(start,end)
    if not rows: return {'status':'unsupported_year','inserted':0}
    conn=get_conn()
    existing={str(r[0]):int(r[1]) for r in conn.execute(
        'SELECT cal_date,is_open FROM trade_calendar WHERE cal_date BETWEEN ? AND ?', (rows[0][0],rows[-1][0]))}
    conflicts=[day for day,value in rows if day in existing and existing[day]!=value]
    if conflicts: return {'status':'conflict','conflicts':conflicts,'inserted':0}
    missing=[r for r in rows if r[0] not in existing]
    conn.execute("CREATE TABLE IF NOT EXISTS trade_calendar_import_audit (id TEXT PRIMARY KEY, version TEXT NOT NULL, source_json TEXT NOT NULL, range_start TEXT NOT NULL, range_end TEXT NOT NULL, imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    source=json.dumps(data,sort_keys=True,separators=(',',':'))
    key=hashlib.sha256((source+start+end).encode()).hexdigest()
    conn.execute('SAVEPOINT official_calendar_import')
    try:
        conn.executemany('INSERT OR IGNORE INTO trade_calendar(cal_date,is_open) VALUES (?,?)', missing)
        conn.execute('INSERT OR IGNORE INTO trade_calendar_import_audit(id,version,source_json,range_start,range_end) VALUES (?,?,?,?,?)',(key,data['version'],source,start,end))
        conn.execute('RELEASE SAVEPOINT official_calendar_import')
    except Exception:
        conn.execute('ROLLBACK TO SAVEPOINT official_calendar_import')
        conn.execute('RELEASE SAVEPOINT official_calendar_import')
        raise
    return {'status':'ready','inserted':len(missing),'version':data['version'],'audit_id':key}
