"""Local calendar derived from reviewed exchange closure announcements.

No provider call, paid token, or national compensatory workday calendar.
Unsupported years and conflicting records remain unresolved.
"""
from datetime import date,timedelta
from pathlib import Path
import hashlib
import json

SCHEDULE = Path(__file__).resolve().parents[1] / 'config/official_exchange_calendar.json'


def calendar_rows(start, end, *, schedule=None):
    data = schedule or json.loads(SCHEDULE.read_text(encoding='utf-8'))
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
