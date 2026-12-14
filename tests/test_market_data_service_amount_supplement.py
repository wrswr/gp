from __future__ import annotations

import pandas as pd

from data_store import daily_market_data_service
from data_store.market_data_service import supplement_kline_amount


def test_amount_supplement_reads_partial_local_range_once(monkeypatch):
    contract = {
        "source": "sina",
        "provider": "sina",
        "adjustment_mode": "raw",
        "basis_reference_status": "known",
        "basis_reference": "unadjusted",
    }
    calls = []

    def local(code, start, end, purpose):
        calls.append((code, start, end, purpose))
        return (
            pd.DataFrame([{
                "timestamps": "2026-10-30",
                "open": 10.0,
                "high": 11.0,
                "low": 9.5,
                "close": 10.5,
                "volume": 1000,
                "amount": 10500.0,
            }]),
            ["20261030", "20261102"],
            contract,
        )

    monkeypatch.setattr(daily_market_data_service, "_local", local)

    records = [
        {"date": "2026-10-30", "open": 10.0, "high": 11.0, "low": 9.5,
         "close": 10.5, "volume": 1000, "amount": None},
        {"date": "2026-11-02", "open": 12.0, "high": 12.5, "low": 11.5,
         "close": 12.0, "volume": 2000, "amount": None},
    ]

    result, status = supplement_kline_amount(
        records,
        "600460",
        purpose="display_history",
        cutoff_at="2026-11-03T10:00:00+08:00",
    )

    assert calls == [("600460", "2026-10-30", "2026-11-02", "display_history")]
    assert result[0]["amount"] == 10500.0
    assert result[1]["amount"] is None
    assert status["requested"] == 2
    assert status["filled"] == 1
    assert status["unresolved"] == 1
    assert status["status"] == "partial"


def test_daily_amount_supplement_uses_one_interval_query_for_500_missing_days(monkeypatch):
    from data_store import connection

    class Cursor:
        def fetchall(self):
            return []

    class Connection:
        def __init__(self):
            self.calls = []

        def execute(self, sql, params):
            self.calls.append((sql, params))
            return Cursor()

    conn = Connection()
    monkeypatch.setattr(connection, "get_conn", lambda: conn)
    dates = pd.date_range("2024-10-01", periods=500, freq="D").strftime("%Y-%m-%d")
    frame = pd.DataFrame({
        "timestamps": dates,
        "open": [10.0] * 500,
        "high": [11.0] * 500,
        "low": [9.0] * 500,
        "close": [10.5] * 500,
        "volume": [1000] * 500,
        "amount": [None] * 500,
    })

    status = daily_market_data_service._supplement_missing_amount(
        frame, "600460", purpose="display_history", cutoff_at="2026-11-17T10:00:00+08:00"
    )

    assert len(conn.calls) == 1
    assert "o.ts>=? AND o.ts<?" in conn.calls[0][0]
    assert status["requested"] == 500
    assert status["filled"] == 0
    assert status["unresolved"] == 500


def test_daily_amount_supplement_reuses_rights_decision_by_source(monkeypatch):
    import json
    from data_store import connection, source_rights_gate

    contract = {
        "source": "sina",
        "adjustment_mode": "raw",
        "basis_reference_status": "known",
        "basis_reference": "unadjusted",
    }
    dates = ["2026-11-02", "2026-11-03", "2026-11-04"]
    candidates = [
        (f"{day} 00:00:00", f"batch-{i}", "sina", json.dumps(contract),
         "raw-contract", f"sha-{i}", "2026-11-05T00:00:00+00:00",
         10.0, 11.0, 9.0, 10.5, 1000.0, 10500.0)
        for i, day in enumerate(dates)
    ]

    class Cursor:
        def fetchall(self):
            return candidates

    class Connection:
        def execute(self, sql, params):
            return Cursor()

    calls = []
    monkeypatch.setattr(connection, "get_conn", lambda: Connection())
    monkeypatch.setattr(
        source_rights_gate, "require_source_rights",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    frame = pd.DataFrame({
        "timestamps": dates,
        "open": [10.0] * 3,
        "high": [11.0] * 3,
        "low": [9.0] * 3,
        "close": [10.5] * 3,
        "volume": [1000.0] * 3,
        "amount": [None] * 3,
    })

    status = daily_market_data_service._supplement_missing_amount(
        frame, "600460", purpose="display_history", cutoff_at="2026-11-06T10:00:00+08:00"
    )

    assert len(calls) == 1
    assert status["requested"] == 3
    assert status["filled"] == 3
    assert status["unresolved"] == 0
    assert frame["amount"].tolist() == [10500.0] * 3
