from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from data_store.unlock_schedule_repo import (
    collect_unlock_schedule_eod,
    read_unlock_schedule_window,
)


class _Response:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


def _provider(rows, *, page_size=100, mutate=None):
    pages = max(1, (len(rows) + page_size - 1) // page_size)
    calls = []

    def request_get(url, *, params, **_kwargs):
        page = int(params["pageNumber"])
        calls.append((url, dict(params)))
        start = (page - 1) * page_size
        body = {
            "success": True,
            "result": {
                "count": len(rows),
                "pages": pages,
                "pageSize": page_size,
                "pageNumber": page,
                "data": rows[start:start + page_size],
            },
        }
        if mutate:
            body = mutate(page, body)
        return _Response(body)

    return request_get, calls


def _row(event_id, day, ratio, code="600460"):
    return {
        "ID": event_id,
        "SECURITY_CODE": code,
        "FREE_DATE": f"{day} 00:00:00",
        "FREE_SHARES": 1000.0,
        "FREE_RATIO": ratio,
    }


def _unit_evidence():
    return {
        "evidence_ref": "test-fixture:ratio-unit-contract",
        "evidence_sha256": "a" * 64,
        "unit": "percent",
        "field": "FREE_RATIO",
        "verified_by": "offline-test",
        "verified_at": "2026-12-15T00:00:00Z",
    }


def _allow_source_rights(monkeypatch):
    import data_store.unlock_schedule_repo as repo
    monkeypatch.setattr(repo, "require_source_rights", lambda *_args, **_kwargs: None)


def _read(conn, *, day="2026-12-14", cutoff=None, window_days=None):
    return read_unlock_schedule_window(
        "600460", as_of_date=day,
        observation_cutoff_at=cutoff or (datetime.now(timezone.utc) + timedelta(seconds=5)),
        window_days=window_days, conn=conn,
    )


def test_paginates_and_keeps_nearest_separate_from_largest_future_event(monkeypatch):
    _allow_source_rights(monkeypatch)
    conn = sqlite3.connect(":memory:")
    rows = [
        _row("expired", "2026-12-01", 99.0),
        _row("near-small", "2026-12-20", 0.5),
        _row("later-large", "2027-01-10", 12.0),
    ]
    fetch, calls = _provider(rows, page_size=1)
    saved = collect_unlock_schedule_eod(
        "600460", as_of_date="2026-12-14", page_size=1,
        ratio_unit="percent", ratio_unit_evidence=_unit_evidence(),
        request_get=fetch, conn=conn,
    )

    assert saved["status"] == "available"
    assert len(calls) == 3
    assert [int(call[1]["pageNumber"]) for call in calls] == [1, 2, 3]
    assert all(call[1]["filter"] == '(SECURITY_CODE="600460")' for call in calls)
    snapshot = _read(conn)
    assert snapshot["status"] == "available"
    assert snapshot["upcoming_count"] == 2
    assert snapshot["next_unlock_date"] == "2026-12-20"
    assert snapshot["next_unlock_ratio"] == 0.5
    assert snapshot["window_max_unlock_date"] == "2027-01-10"
    assert snapshot["window_max_unlock_ratio"] == 12.0
    assert snapshot["window_scope"] == "all_reported_future_schedule"
    conn.close()


def test_window_days_is_explicit_and_does_not_include_later_event(monkeypatch):
    _allow_source_rights(monkeypatch)
    conn = sqlite3.connect(":memory:")
    fetch, _ = _provider([
        _row("near-small", "2026-12-20", 0.5),
        _row("later-large", "2027-01-10", 12.0),
    ], page_size=2)
    collect_unlock_schedule_eod(
        "600460", as_of_date="2026-12-14", page_size=2,
        ratio_unit="percent", ratio_unit_evidence=_unit_evidence(),
        request_get=fetch, conn=conn,
    )
    snapshot = _read(conn, window_days=20)
    assert snapshot["upcoming_count"] == 1
    assert snapshot["window_max_unlock_ratio"] == 0.5
    assert snapshot["window_end"] == "2027-01-03"
    conn.close()


def test_unit_unknown_never_becomes_verified_empty_or_safe():
    conn = sqlite3.connect(":memory:")
    calls = []

    def request_get(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("unit contract must block before any provider request")

    saved = collect_unlock_schedule_eod(
        "600460", as_of_date="2026-12-14", request_get=request_get, conn=conn,
    )
    assert saved["status"] == "blocked_contract"
    assert saved["reason"] == "unlock_ratio_unit_contract_missing_or_unverified"
    assert saved["provider_requests"] == 0
    assert calls == []
    assert conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_unlock_schedule'"
    ).fetchone() is None
    conn.close()


def test_verified_empty_requires_complete_pagination_and_explicit_unit_contract(monkeypatch):
    _allow_source_rights(monkeypatch)
    conn = sqlite3.connect(":memory:")
    fetch, _ = _provider([], page_size=10)
    collect_unlock_schedule_eod(
        "600460", as_of_date="2026-12-14",
        ratio_unit="percent", ratio_unit_evidence=_unit_evidence(),
        request_get=fetch, conn=conn,
    )
    snapshot = _read(conn)
    assert snapshot["status"] == "available"
    assert snapshot["completeness_status"] == "verified_empty"
    assert snapshot["risk_status"] == "verified_empty"
    assert snapshot["events"] == []
    stale = _read(conn, day="2026-12-13")
    assert stale["status"] == "unavailable"
    assert stale["reason"] == "unlock_snapshot_missing_for_as_of_date"
    conn.close()


def test_snapshot_received_after_historical_cutoff_is_rejected(monkeypatch):
    _allow_source_rights(monkeypatch)
    conn = sqlite3.connect(":memory:")
    fetch, _ = _provider([_row("e1", "2026-12-20", 2.0)])
    saved = collect_unlock_schedule_eod(
        "600460", as_of_date="2026-12-14",
        ratio_unit="percent", ratio_unit_evidence=_unit_evidence(),
        request_get=fetch, conn=conn,
    )
    received = datetime.fromisoformat(saved["received_at"].replace("Z", "+00:00"))
    result = _read(conn, cutoff=received - timedelta(microseconds=1))
    assert result["status"] == "unavailable"
    assert result["reason"] == "unlock_snapshot_received_after_cutoff"
    conn.close()


def test_short_page_and_duplicate_or_wrong_code_rows_fail_without_persisting(monkeypatch):
    _allow_source_rights(monkeypatch)
    cases = [
        (
            [_row("e1", "2026-12-20", 2.0), _row("e2", "2026-12-21", 3.0)],
            lambda _page, body: {**body, "result": {**body["result"], "data": body["result"]["data"][:0]}},
            "pagination_page_row_count_mismatch",
        ),
        (
            [_row("e1", "2026-12-20", 2.0), _row("e1", "2026-12-20", 2.0)],
            None,
            "source_duplicate_rows",
        ),
        (
            [_row("e1", "2026-12-20", 2.0, code="600519")],
            None,
            "source_row_code_mismatch",
        ),
    ]
    for rows, mutate, reason in cases:
        conn = sqlite3.connect(":memory:")
        fetch, _ = _provider(rows, page_size=1, mutate=mutate)
        result = collect_unlock_schedule_eod(
            "600460", as_of_date="2026-12-14", page_size=1,
            ratio_unit="percent", ratio_unit_evidence=_unit_evidence(),
            request_get=fetch, conn=conn,
        )
        assert result["status"] == "unavailable"
        assert result["reason"] == reason
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_unlock_schedule'"
        ).fetchone()
        assert table is None
        conn.close()


def test_time_window_analyzer_uses_shared_pit_reader_and_keeps_60_day_scope(monkeypatch):
    from analysis.advanced_analysis import TimeWindowAnalyzer

    analyzer = TimeWindowAnalyzer()
    today = datetime.fromisoformat("2026-12-15")
    calls = []

    def reader(code, **kwargs):
        calls.append((code, kwargs))
        return {
            "status": "available",
            "completeness_status": "verified_upcoming",
            "as_of_date": "2026-12-15",
            "received_at": "2026-12-15T07:30:00Z",
            "observation_cutoff_at": "2026-12-15T07:31:00Z",
            "source_id": "eastmoney_rpt_lift_stage",
            "ratio_unit": "percent",
            "ratio_unit_evidence": "fixture-contract:percent",
            "events": [
                {"unlock_date": "2026-12-25", "unlock_ratio_pct": 1.0, "unlock_shares_raw": 100},
                {"unlock_date": "2027-01-05", "unlock_ratio_pct": 12.0, "unlock_shares_raw": 200},
            ],
            "upcoming_count": 2,
            "next_unlock_date": "2026-12-25",
            "next_unlock_ratio": 1.0,
            "window_max_unlock_date": "2027-01-05",
            "window_max_unlock_ratio": 12.0,
        }

    monkeypatch.setattr("data_store.unlock_schedule_repo.read_unlock_schedule_window", reader)
    result = analyzer._check_unlock_window(today, {
        "as_of": "2026-12-15",
        "observation_cutoff_at": "2026-12-15T07:31:00Z",
    }, stock_code="600460")
    assert result["status"] == "verified_upcoming"
    assert result["approaching"] is True
    assert result["next_unlock_date"] == "2026-12-25"
    # Existing <=30-day scoring sees the largest within that horizon, not a
    # later event outside the existing 30-day score window.
    assert result["unlock_date"] == "2027-01-05"
    assert result["days_until"] == 21
    assert result["unlock_ratio"] == 12.0
    assert result["window_max_unlock_ratio"] == 12.0
    assert calls[0][0] == "600460"
    assert calls[0][1]["window_days"] == 60
    assert calls[0][1]["observation_cutoff_at"] == "2026-12-15T07:31:00Z"


def test_time_window_analyzer_does_not_treat_unknown_schedule_as_safe(monkeypatch):
    from analysis.advanced_analysis import TimeWindowAnalyzer

    monkeypatch.setattr(
        "data_store.unlock_schedule_repo.read_unlock_schedule_window",
        lambda *_args, **_kwargs: {
            "status": "unverified", "completeness_status": "unverified_unit",
            "reason": "unverified_unit", "events": [],
        },
    )
    result = TimeWindowAnalyzer()._check_unlock_window(
        datetime.fromisoformat("2026-12-15"),
        {"as_of": "2026-12-15", "observation_cutoff_at": "2026-12-15T07:31:00Z"},
        stock_code="600460",
    )
    assert result["approaching"] is None
    assert result["status"] == "unavailable"
    assert result["reason"] == "unverified_unit"


def test_scheduled_collection_is_connected_but_blocked_without_rights_and_unit(monkeypatch):
    from types import SimpleNamespace
    from scripts import eod_collector_scheduler as scheduler

    monkeypatch.setattr(scheduler, "_completed_session_error", lambda *_args: None)
    monkeypatch.setattr(
        "data_store.source_rights_gate.check_source_rights",
        lambda *_args, **_kwargs: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_DATASET_UNKNOWN",
            source_id="eastmoney", dataset="unlock_schedule", purpose="current_review",
        ),
    )
    monkeypatch.setattr(
        "data_store.unlock_schedule_repo.registered_ratio_unit_contract",
        lambda: {"status": "blocked", "reason": "unlock_ratio_unit_contract_not_registered"},
    )
    monkeypatch.setattr(
        "data_store.unlock_schedule_repo.collect_unlock_schedule_eod",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("blocked scheduled collection must not call the provider")
        ),
    )

    result = scheduler._collect_unlock_schedule_eod(
        "20261214", [{"ts_code": "600460.SH"}],
    )
    assert result["status"] == "blocked"
    assert set(result["reason_codes"]) == {
        "SOURCE_RIGHTS_DATASET_UNKNOWN",
        "unlock_ratio_unit_contract_not_registered",
    }
    assert result["stocks_requested"] == 0
    assert result["provider_requests"] == 0
