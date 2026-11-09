from __future__ import annotations

import datetime as dt
import json

from scripts import intraday_forecast_monitor as monitor


def test_random_pool_is_frozen_before_provider_availability(monkeypatch):
    rows = [
        {"code": f"{i:06d}", "name": f"股票{i}", "industry": "行业", "price": 10.0}
        for i in range(1, 251)
    ]
    monkeypatch.setattr(monitor.MARKET_SERVICE, "fetch_market_cloud_stocks", lambda **_kw: rows)

    first, _ = monitor._select_stocks(200, dt.datetime(2026, 10, 23, 9, 30), 42)
    second, _ = monitor._select_stocks(200, dt.datetime(2026, 10, 23, 9, 30), 42)

    assert len(first) == 200
    assert first == second
    assert all(row["source"] == "not_fetched" for row in first)
    assert len({row["code"] for row in first}) == 200


def test_resumable_manifest_returns_original_pool(monkeypatch, tmp_path):
    monkeypatch.setattr(monitor, "RESULTS_DIR", tmp_path)
    path = monitor._manifest_path("2026-10-23", 42)
    original = {
        "monitor_date": "2026-10-23",
        "status": "running",
        "seed": 42,
        "stocks": [{"code": "000001", "name": "平安银行"}],
    }
    path.write_text(json.dumps(original), encoding="utf-8")

    restored = monitor._latest_resumable_manifest("2026-10-23")

    assert restored is not None
    assert restored[0] == path
    assert restored[1]["seed"] == 42
    assert restored[1]["stocks"] == original["stocks"]


def test_daily_process_lock_rejects_a_second_monitor(monkeypatch, tmp_path):
    monkeypatch.setattr(monitor, "RESULTS_DIR", tmp_path)
    with monitor._monitor_process_lock("2026-10-23"):
        try:
            with monitor._monitor_process_lock("2026-10-23"):
                assert False, "nested monitor unexpectedly acquired the lock"
        except RuntimeError as exc:
            assert "monitor_lock_busy" in str(exc)
    # OS locks are released even though the harmless lock file is retained.
    with monitor._monitor_process_lock("2026-10-23"):
        assert (tmp_path / "intraday_monitor_20261023.lock").exists()


def test_existing_lock_file_without_live_lock_is_reused(monkeypatch, tmp_path):
    monkeypatch.setattr(monitor, "RESULTS_DIR", tmp_path)
    path = tmp_path / "intraday_monitor_20261023.lock"
    path.write_text("stale metadata", encoding="utf-8")
    with monitor._monitor_process_lock("2026-10-23"):
        assert path.exists()
    assert '"pid": ' + str(__import__("os").getpid()) in path.read_text(encoding="utf-8")

