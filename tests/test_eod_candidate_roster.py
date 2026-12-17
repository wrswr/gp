"""The retired decision snapshot must never silently select a sample roster."""
from data_store import eod_control_state as state


def test_no_implicit_decision_fallback(monkeypatch):
    monkeypatch.delenv("EOD_INCLUDE_WATCHLIST", raising=False)
    monkeypatch.setattr(state, "read_expected_roster", lambda: [])
    rows, meta = state.resolve_expected_roster("20261112")
    assert rows == [] and meta["status"] == "waiting_for_explicit_roster"


def test_explicit_roster_still_filters_out_of_scope(monkeypatch):
    monkeypatch.setenv("EOD_INCLUDE_WATCHLIST", "0")
    monkeypatch.setattr(state, "read_expected_roster", lambda: [
        {"ts_code": "000001.SZ", "status": "active"},
        {"ts_code": "300001.SZ"}, {"ts_code":"600460.SH","name":"*ST测试"}])
    rows, meta = state.resolve_expected_roster("20261112")
    assert rows == [{"ts_code": "000001.SZ", "status": "active"}]
    assert meta["source"] == "manual_roster"
    assert meta["excluded_out_of_scope_count"] == 2
