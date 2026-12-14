from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from analysis import review_risk_scenarios


def test_risk_scenarios_use_local_verified_qfq_snapshot(monkeypatch):
    from data_store import calendar_repo, daily_market_data_service

    anchor = "2026-12-07"
    open_days = pd.bdate_range(end=anchor, periods=260).date.tolist()
    monkeypatch.setattr(calendar_repo, "open_days", lambda: open_days)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, 13, 0, tzinfo=tz or ZoneInfo("Asia/Shanghai"))

    monkeypatch.setattr(review_risk_scenarios, "datetime", FrozenDateTime)
    requested = open_days[-251:]
    frame = pd.DataFrame({
        "timestamps": [pd.Timestamp(day) for day in requested],
        "close": np.linspace(10.0, 20.0, len(requested)),
    })
    metadata = {
        "source": "eastmoney",
        "data_as_of": anchor,
        "online_observed": False,
        "coverage_status": "complete",
        "adjustment_contract": {
            "source": "eastmoney",
            "adjustment_mode": "qfq",
            "basis_reference_status": "known",
            "parameters": {
                "adjustment_anchor_date": anchor,
                "included_completed_session": anchor,
            },
            "_observation_batches": [{"batch_id": "verified-local-batch"}],
        },
    }
    calls = []

    def fake_get_daily(code, start, end, **kwargs):
        calls.append((code, start, end, kwargs))
        return frame, metadata

    monkeypatch.setattr(daily_market_data_service, "get_daily", fake_get_daily)

    result = review_risk_scenarios.load_review_risk_scenarios("600460")

    assert result["status"] == "available"
    assert result["anchor_trade_date"] == anchor
    assert result["input_provenance"]["snapshot_policy"] == "local_read_only_verified_qfq"
    assert result["input_provenance"]["observation_batches"][0]["batch_id"] == "verified-local-batch"
    assert set(result["horizons"]) == {"3", "5"}
    assert calls[0][3]["allow_fetch"] is False
    assert calls[0][3]["required_adjustment_mode"] == "qfq"


def test_risk_scenarios_reject_wrong_qfq_anchor(monkeypatch):
    from data_store import calendar_repo, daily_market_data_service

    anchor = "2026-12-07"
    open_days = pd.bdate_range(end=anchor, periods=260).date.tolist()
    monkeypatch.setattr(calendar_repo, "open_days", lambda: open_days)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, 13, 0, tzinfo=tz or ZoneInfo("Asia/Shanghai"))

    monkeypatch.setattr(review_risk_scenarios, "datetime", FrozenDateTime)
    frame = pd.DataFrame({"timestamps": [pd.Timestamp(day) for day in open_days[-251:]],
                          "close": np.linspace(10.0, 20.0, 251)})
    metadata = {
        "source": "eastmoney",
        "data_as_of": anchor,
        "online_observed": False,
        "adjustment_contract": {
            "source": "eastmoney", "adjustment_mode": "qfq",
            "basis_reference_status": "known",
            "parameters": {"adjustment_anchor_date": "2026-12-04",
                           "included_completed_session": "2026-12-04"},
        },
    }
    monkeypatch.setattr(daily_market_data_service, "get_daily", lambda *a, **k: (frame, metadata))

    result = review_risk_scenarios.load_review_risk_scenarios("600460")

    assert result["status"] == "unavailable"
    assert result["reason"] == "local_qfq_anchor_contract_invalid"


def test_risk_scenarios_use_previous_verified_session_while_current_eod_is_pending(monkeypatch):
    from data_store import calendar_repo, daily_market_data_service

    official_anchor = "2026-12-09"
    open_days = pd.bdate_range(end=official_anchor, periods=260).date.tolist()
    previous_session = open_days[-2].isoformat()
    monkeypatch.setattr(calendar_repo, "open_days", lambda: open_days)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 9, 15, 46, tzinfo=tz or ZoneInfo("Asia/Shanghai"))

    monkeypatch.setattr(review_risk_scenarios, "datetime", FrozenDateTime)
    frame_days = open_days[-251:-1]
    frame = pd.DataFrame({
        "timestamps": [pd.Timestamp(day) for day in frame_days],
        "close": np.linspace(10.0, 20.0, len(frame_days)),
    })
    metadata = {
        "source": "tencent",
        "data_as_of": previous_session,
        "online_observed": False,
        "coverage_status": "complete",
        "adjustment_contract": {
            "source": "tencent",
            "adjustment_mode": "qfq",
            "basis_reference_status": "known",
            "parameters": {
                "adjustment_anchor_date": previous_session,
                "included_completed_session": previous_session,
            },
            "_observation_batches": [{"batch_id": "verified-previous-session-batch"}],
        },
    }
    calls = []

    def fake_get_daily(code, start, end, **kwargs):
        calls.append((code, start, end, kwargs))
        return frame, metadata

    monkeypatch.setattr(daily_market_data_service, "get_daily", fake_get_daily)

    result = review_risk_scenarios.load_review_risk_scenarios("600460")

    assert result["status"] == "available"
    assert result["anchor_trade_date"] == previous_session
    assert result["expected_anchor_trade_date"] == official_anchor
    assert result["freshness_status"] == "stale"
    assert result["data_lag_sessions"] == 1
    assert result["reason"] == "latest_completed_session_not_yet_in_local_snapshot"
    assert result["input_provenance"]["snapshot_policy"] == "local_read_only_verified_qfq"
    assert calls[0][2] == official_anchor
    assert calls[0][3]["allow_fetch"] is False
