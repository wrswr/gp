import pytest
from data_store import connection
from data_store.official_calendar import calendar_rows,ensure_official_calendar

@pytest.mark.parametrize('day,opened',[
    ('2024-02-09',0),('2024-02-18',0),('2024-02-19',1),
    ('2025-01-28',0),('2025-02-05',1),('2025-10-08',0),
    ('2026-02-23',0),('2026-02-24',1),('2026-10-10',0),('2026-11-12',1)])
def test_reviewed_exchange_closures(day,opened):
    rows,_=calendar_rows(day,day)
    assert rows==[(day.replace('-',''),opened)]

@pytest.fixture
def db(tmp_path,monkeypatch):
    monkeypatch.setenv('KRONOS_SQLITE_PATH',str(tmp_path/'calendar.sqlite'))
    connection.reset_for_testing()
    yield connection.get_conn()
    connection.reset_for_testing()

def test_import_includes_closed_days_is_idempotent_and_audited(db):
    assert ensure_official_calendar('2026-10-01','2026-10-12')['inserted']==12
    assert ensure_official_calendar('2026-10-01','2026-10-12')['inserted']==0
    assert db.execute('SELECT COUNT(*) FROM trade_calendar_import_audit').fetchone()[0]==1
    assert db.execute("SELECT is_open FROM trade_calendar WHERE cal_date='20261010'").fetchone()[0]==0

def test_conflict_preserves_existing_and_does_not_partly_import(db):
    db.execute("INSERT INTO trade_calendar(cal_date,is_open) VALUES ('20261112',0)")
    result=ensure_official_calendar('2026-11-11','2026-11-13')
    assert result['status']=='conflict'
    assert db.execute('SELECT COUNT(*) FROM trade_calendar').fetchone()[0]==1

def test_unreviewed_year_is_not_invented(db):
    assert ensure_official_calendar('2027-01-01','2027-01-03')['status']=='unsupported_year'
    assert db.execute('SELECT COUNT(*) FROM trade_calendar').fetchone()[0]==0
