from __future__ import annotations

from data_store.eod_collector import collect_eod_snapshot
from webui.services import capture_kline_service as capture_module
from webui.services.capture_kline_service import StockKlineService
import datetime as dt


def test_capture_service_uses_daily_snapshot_before_provider(monkeypatch, tmp_path):
    root = tmp_path / "snapshots"
    collect_eod_snapshot(
        anchor_date="2026-11-10",
        batch_cutoff_at="2026-11-10T08:00:00Z",
        expected_roster=[{
            "ts_code": "600460.SH", "status": "active",
            "status_available_at": "2026-11-10T07:00:00Z",
        }],
        fetch_daily=lambda day: [{
            "ts_code": "600460.SH", "trade_date": day,
            "open": 10, "high": 11, "low": 9, "close": 10.5,
            "vol": 100, "amount": 1050,
        }],
        output_root=root,
        source_id="synthetic",
        source_contract_id="synthetic-daily-v1",
        source_revision="test-1",
        adjustment_version="none",
        code_version="test",
        permission_status="verified",
    )
    monkeypatch.setenv("EOD_OUTPUT_ROOT", str(root))
    service = StockKlineService(tmp_path / "legacy")
    monkeypatch.setattr(
        service, "_fetch_sina_kline_cached",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("provider must not run")),
    )
    payload, error = service.get_payload("600460", period="daily", purpose="historical_research")
    assert error is None
    assert payload is not None
    assert payload["source"] == "eod_snapshot"
    assert payload["records"][0]["close"] == 10.5
    assert payload["input_contract"]["source"] == "eod_snapshot"


def test_current_review_uses_ready_daily_snapshot_without_online_fallback(monkeypatch, tmp_path):
    today = dt.date.today()
    records = []
    for offset in range(29, -1, -1):
        day = today - dt.timedelta(days=offset)
        close = 10.0 + (29 - offset) * 0.01
        records.append({
            "date": day.isoformat(), "open": close, "high": close + 0.1,
            "low": close - 0.1, "close": close, "volume": 100.0,
            "amount": 1000.0, "pct_chg": 0.1,
        })
    monkeypatch.setattr(capture_module, "read_daily_snapshot_history", lambda *args, **kwargs: {
        "records": records, "source": "eod_snapshot", "source_id": "eod_snapshot",
        "snapshot_ids": ["snapshot-1"], "manifest_count": 30,
        "manifest_statuses": ["ready"], "formal_usable_for_prediction": True,
        "provenance_status": "daily_snapshot_ready", "data_as_of": today.isoformat(),
        "invalid_rows": 0, "read_only": True,
    })
    service = StockKlineService(tmp_path / "legacy")
    monkeypatch.setattr(service, "_fetch_sina_kline_cached", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("online provider must not run")))
    payload, error = service.get_payload("600460", period="daily", purpose="current_review")
    assert error is None
    assert payload is not None
    assert payload["source"] == "eod_snapshot"
    assert payload["available"] is True
    assert payload["range_coverage"]["complete"] is True
    assert payload["records"][-1]["date"] == today.isoformat()
