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

def test_calendar_coverage_warns_before_local_schedule_ends_and_reports_next_year_unknown():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from data_store.official_calendar import calendar_coverage_health

    sh = ZoneInfo("Asia/Shanghai")
    health = calendar_coverage_health(datetime(2026, 12, 15, 16, 0, tzinfo=sh))
    assert health["status"] == "covered_current_year"
    assert health["alert"] == "critical_30d"
    assert health["days_to_coverage_end"] == 16
    assert health["next_year_status"] == "unknown_not_published_or_reviewed"


def test_cross_year_session_lookup_is_unknown_without_reviewed_next_year():
    assert calendar_rows("2026-12-31", "2027-01-04")[0] == []


def test_calendar_coverage_extends_only_through_contiguous_reviewed_years(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import json
    import data_store.official_calendar as calendar

    schedule_path = tmp_path / "calendar.json"
    payload = {
        "version": "test-calendar",
        "years": {
            "2026": {"closed": [], "url": "fixture://2026"},
            "2027": {"closed": [], "url": "fixture://2027"},
            "2029": {"closed": [], "url": "fixture://2029"},
        },
    }
    schedule_path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(calendar, "SCHEDULE", schedule_path)
    sh = ZoneInfo("Asia/Shanghai")

    # 2027 is contiguous and extends coverage; the 2029 entry cannot jump
    # over unsupported 2028.
    health = calendar.calendar_coverage_health(datetime(2026, 12, 15, 16, 0, tzinfo=sh))
    assert health["coverage_through"] == "2027-12-31"
    assert health["alert"] == "none"
    assert health["next_year_status"] == "reviewed"


def test_calendar_coverage_does_not_skip_a_missing_year(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import json
    import data_store.official_calendar as calendar

    schedule_path = tmp_path / "calendar.json"
    schedule_path.write_text(
        json.dumps({"version": "test-calendar", "years": {
            "2026": {"closed": [], "url": "fixture://2026"},
            "2028": {"closed": [], "url": "fixture://2028"},
        }}),
        encoding="utf-8",
    )
    monkeypatch.setattr(calendar, "SCHEDULE", schedule_path)
    health = calendar.calendar_coverage_health(
        datetime(2026, 12, 15, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert health["coverage_through"] == "2026-12-31"
    assert health["alert"] == "critical_30d"
    assert health["next_year_status"] == "unknown_not_published_or_reviewed"


@pytest.mark.parametrize(
    "days_left, expected_alert",
    [(91, "none"), (90, "warning_90d"), (30, "critical_30d"), (29, "critical_30d")],
)
def test_calendar_coverage_alert_boundaries(tmp_path, monkeypatch, days_left, expected_alert):
    from datetime import date, datetime, timedelta
    from zoneinfo import ZoneInfo
    import json
    import data_store.official_calendar as calendar

    schedule_path = tmp_path / "calendar.json"
    schedule_path.write_text(
        json.dumps({"version": "test-calendar", "years": {"2026": {"closed": [], "url": "fixture://2026"}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(calendar, "SCHEDULE", schedule_path)
    local_day = date(2026, 12, 31) - timedelta(days=days_left)
    moment = datetime.combine(local_day, datetime.min.time(), tzinfo=ZoneInfo("Asia/Shanghai"))
    assert calendar.calendar_coverage_health(moment)["alert"] == expected_alert
