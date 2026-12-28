import pytest
from data_store import connection
from data_store.official_calendar import (
    calendar_rows,
    calendar_rows_with_status,
    ensure_official_calendar,
)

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

def test_2027_full_schedule_imports_weekdays_and_holidays(db):
    assert ensure_official_calendar('2027-01-01','2027-01-03')['status'] == 'ready'
    assert ensure_official_calendar('2027-01-05','2027-01-05')['status'] == 'ready'
    assert db.execute('SELECT COUNT(*) FROM trade_calendar').fetchone()[0] == 4


@pytest.mark.parametrize("day", ["2027-01-05", "2027-02-16", "2027-03-01"])
def test_2027_full_schedule_ordinary_weekdays_are_confirmed(day):
    rows, _ = calendar_rows_with_status(day, day)
    assert rows == [(day.replace("-", ""), "confirmed_open")]
    assert calendar_rows(day, day)[0] == [(day.replace("-", ""), 1)]


def test_partial_2027_reopen_closed_weekend_and_holiday_statuses():
    assert calendar_rows_with_status("2027-01-04", "2027-01-04")[0] == [
        ("20270104", "confirmed_open")
    ]
    assert calendar_rows_with_status("2027-01-01", "2027-01-03")[0] == [
        ("20270101", "closed"), ("20270102", "closed"), ("20270103", "closed")
    ]
    assert calendar_rows_with_status("2027-01-09", "2027-01-10")[0] == [
        ("20270109", "closed"), ("20270110", "closed")
    ]

def test_calendar_coverage_reports_next_year_full_schedule_source():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from data_store.official_calendar import calendar_coverage_health

    sh = ZoneInfo("Asia/Shanghai")
    health = calendar_coverage_health(datetime(2026, 12, 15, 16, 0, tzinfo=sh))
    assert health["status"] == "covered_current_year"
    assert health["alert"] == "none"
    assert health["coverage_through"] == "2027-12-31"
    assert health["next_year_status"] == "reviewed"
    assert health["source_url"].endswith("c_20251222_10802507.shtml")
    assert health["coverage_source_url"].endswith("c_20261224_10842072.shtml")
    assert health["next_year_source_url"].endswith("c_20261224_10842072.shtml")


def test_watchdog_uses_coverage_year_source_and_recommends_monitoring_revisions(monkeypatch):
    from analysis import research_health_watchdog
    import data_store.official_calendar as calendar

    monkeypatch.setattr(calendar, "calendar_coverage_health", lambda: {
        "status": "covered_current_year", "alert": "none",
        "coverage_type": "full_year_reviewed", "coverage_through": "2027-12-31",
        "source_url": "https://www.sse.com.cn/2026-current-year",
        "coverage_source_url": "https://www.sse.com.cn/2027-coverage-year",
        "next_year_status": "unknown_not_published_or_reviewed",
    })
    result = research_health_watchdog._check_calendar_coverage()

    assert result["status"] == "ok"
    assert result["details"]["source_url"].endswith("2026-current-year")
    assert result["details"]["coverage_source_url"].endswith("2027-coverage-year")
    assert "2027-coverage-year" in result["summary"]
    assert "临时休市或更正公告" in result["remediation"]


def test_cross_year_session_lookup_keeps_announced_reopen_day():
    rows, _ = calendar_rows_with_status("2026-12-31", "2027-01-04")
    assert rows == [
        ("20261231", "confirmed_open"),
        ("20270101", "closed"),
        ("20270102", "closed"),
        ("20270103", "closed"),
        ("20270104", "confirmed_open"),
    ]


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

    # A missing 2028 breaks the horizon; the later 2029 entry cannot be skipped.
    health = calendar.calendar_coverage_health(datetime(2026, 12, 15, 16, 0, tzinfo=sh))
    assert health["coverage_through"] == "2027-12-31"
    assert health["alert"] == "coverage_gap"
    assert health["gap_years"] == [2028]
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
    assert health["alert"] == "coverage_gap"
    assert health["gap_years"] == [2027]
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


def test_partial_current_year_health_is_not_officially_complete(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import json
    import data_store.official_calendar as calendar

    path = tmp_path / "partial-calendar.json"
    path.write_text(json.dumps({
        "version": "partial-test-v1",
        "years": {
            "2027": {
                "published": "2026-12-23",
                "url": "https://example.test/calendar-2027",
                "coverage_type": "announced_partial",
                "coverage_note": "partial",
                "known_open": ["01-04"],
                "closed": [["01-01", "01-03"]],
            }
        },
    }), encoding="utf-8")
    monkeypatch.setattr(calendar, "SCHEDULE", path)
    health = calendar.calendar_coverage_health(
        datetime(2027, 1, 5, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert health["status"] == "announced_partial"
    assert health["alert"] == "partial_coverage"
    assert health["coverage_through"] is None
    assert health["last_announced_date"] == "2027-01-04"
    assert health["source_url"] == "https://example.test/calendar-2027"


def test_2027_full_year_is_365_days_and_matches_official_closure_boundaries():
    rows, data = calendar_rows_with_status("2027-01-01", "2027-12-31")
    assert len(rows) == 365
    assert data["years"]["2027"]["coverage_type"] == "full"
    assert {source["published"] for source in data["years"]["2027"]["sources"]} == {
        "2026-12-24", "2026-04-24",
    }
    states = {day: status for day, status in rows}
    closures = [
        ("2027-01-01", "2027-01-03"),
        ("2027-02-05", "2027-02-13"),
        ("2027-04-03", "2027-04-05"),
        ("2027-05-01", "2027-05-05"),
        ("2027-06-09", "2027-06-09"),
        ("2027-09-15", "2027-09-15"),
        ("2027-10-01", "2027-10-07"),
    ]
    from datetime import date, timedelta
    expected_closed = set()
    for start, end in closures:
        day = date.fromisoformat(start)
        last = date.fromisoformat(end)
        while day <= last:
            expected_closed.add(day.strftime("%Y%m%d"))
            day += timedelta(days=1)
    for day, status in rows:
        parsed = date.fromisoformat(f"{day[:4]}-{day[4:6]}-{day[6:]}")
        should_close = parsed.weekday() >= 5 or day in expected_closed
        assert status == ("closed" if should_close else "confirmed_open"), day
    for day in ("20270204", "20270215", "20270406", "20270506", "20270610", "20270916", "20271008"):
        assert states[day] == "confirmed_open"


def test_synthetic_partial_year_still_distinguishes_confirmed_provisional_and_closed(tmp_path, monkeypatch):
    import data_store.official_calendar as calendar
    import json

    path = tmp_path / "partial-calendar.json"
    path.write_text(json.dumps({
        "version": "partial-test-v1",
        "years": {
            "2027": {
                "published": "2026-12-23", "url": "https://example.test/partial",
                "coverage_type": "announced_partial", "known_open": ["01-04"],
                "closed": [["01-01", "01-03"]],
            },
        },
    }), encoding="utf-8")
    monkeypatch.setattr(calendar, "SCHEDULE", path)

    rows, _ = calendar.calendar_rows_with_status("2027-01-01", "2027-01-06")
    assert rows == [
        ("20270101", "closed"), ("20270102", "closed"), ("20270103", "closed"),
        ("20270104", "confirmed_open"), ("20270105", "provisional_open"),
        ("20270106", "provisional_open"),
    ]


def test_synthetic_partial_year_does_not_import_provisional_days(db, tmp_path, monkeypatch):
    import data_store.official_calendar as calendar
    import json

    path = tmp_path / "partial-calendar-import.json"
    path.write_text(json.dumps({
        "version": "partial-test-v2",
        "years": {
            "2027": {
                "published": "2026-12-23", "url": "https://example.test/partial",
                "coverage_type": "announced_partial", "known_open": ["01-04"],
                "closed": [["01-01", "01-03"]],
            },
        },
    }), encoding="utf-8")
    monkeypatch.setattr(calendar, "SCHEDULE", path)

    assert calendar.ensure_official_calendar("2027-01-05", "2027-01-05")["status"] == "partial_coverage_provisional"
    assert db.execute("SELECT COUNT(*) FROM trade_calendar").fetchone()[0] == 0
