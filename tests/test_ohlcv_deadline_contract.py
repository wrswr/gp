"""W1 cooperative total-deadline contract; no live providers are called."""
from __future__ import annotations

import sys
import time
import types

import pandas as pd
import pytest

from data_store import ohlcv_fetch


def _frame() -> pd.DataFrame:
    return pd.DataFrame({
        "timestamps": ["2026-10-26 00:00:00"],
        "open": [10.0], "high": [11.0], "low": [9.0], "close": [10.5],
        "volume": [100.0], "amount": [1000.0],
    })


def test_expired_deadline_starts_no_provider(monkeypatch):
    monkeypatch.setattr(ohlcv_fetch.time, "monotonic", lambda: 20.0)
    monkeypatch.setattr(
        ohlcv_fetch,
        "fetch_daily_eastmoney",
        lambda *args, **kwargs: pytest.fail("provider must not start after deadline"),
    )

    with pytest.raises(ohlcv_fetch.FetchDeadlineExceeded):
        ohlcv_fetch._fetch_daily_with_provenance(
            "000001", "20261026", "20261026", deadline_at=19.0,
        )


def test_provider_response_after_deadline_is_discarded_without_fallback(monkeypatch):
    now = [10.0]
    calls = []
    monkeypatch.setattr(ohlcv_fetch.time, "monotonic", lambda: now[0])

    def first_source(*args, **kwargs):
        calls.append("eastmoney")
        now[0] = 12.0
        return _frame()

    def forbidden_fallback(*args, **kwargs):
        calls.append("fallback")
        pytest.fail("deadline must stop the source chain")

    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_eastmoney", first_source)
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_tushare", forbidden_fallback)
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily_sina", forbidden_fallback)
    monkeypatch.setattr(ohlcv_fetch, "fetch_efinance_ohlcv", forbidden_fallback)

    with pytest.raises(ohlcv_fetch.FetchDeadlineExceeded):
        ohlcv_fetch._fetch_daily_with_provenance(
            "000001", "20261026", "20261026", deadline_at=11.0,
        )
    assert calls == ["eastmoney"]


def test_current_review_deadline_does_not_persist_or_return_stale_rows(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(ohlcv_fetch.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ohlcv_fetch, "_daily_canonical_source", lambda _code: "eastmoney")
    monkeypatch.setattr(
        ohlcv_fetch.ohlcv_repo,
        "load_dataframe",
        lambda *_args, **_kwargs: pd.DataFrame(columns=ohlcv_fetch._CANON),
    )
    monkeypatch.setattr(ohlcv_fetch, "_daily_calendar_days", lambda *_args: (["20261026"], True))
    monkeypatch.setattr(ohlcv_fetch, "source_is_allowed", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        ohlcv_fetch,
        "_fetch_daily_with_provenance",
        lambda *args, **kwargs: (now.__setitem__(0, 101.0) or _frame(), {"source": "eastmoney"}),
    )
    import data_store.data_coverage_repo as coverage_repo
    monkeypatch.setattr(
        coverage_repo,
        "record_observation_and_merge",
        lambda **kwargs: pytest.fail("expired provider result must not be persisted"),
    )

    with pytest.raises(ohlcv_fetch.DailyRangeUnavailableError, match="总截止时间已到"):
        ohlcv_fetch.ensure_daily_with_meta(
            "000001", "2026-10-26", "2026-10-26", purpose="current_review",
            total_timeout_seconds=0.5,
        )


def test_deadline_during_persistence_rolls_back_observation_and_canonical_rows(tmp_path, monkeypatch):
    from data_store import connection as conn_mod
    from data_store import ohlcv_repo

    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "deadline-persist.sqlite"))
    conn_mod.reset_for_testing()
    now = [100.0]
    monkeypatch.setattr(ohlcv_fetch.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ohlcv_fetch, "_daily_canonical_source", lambda _code: "eastmoney")
    monkeypatch.setattr(ohlcv_fetch, "_daily_calendar_days", lambda *_args: (["20261026"], True))
    monkeypatch.setattr(ohlcv_fetch, "source_is_allowed", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        ohlcv_fetch,
        "_fetch_daily_with_provenance",
        lambda *_args, **_kwargs: (_frame(), {
            "source": "eastmoney",
            "adjustment_contract": {
                "provider": "eastmoney", "adjustment_mode": "raw",
                "basis_reference_status": "known", "basis_reference": "unadjusted",
            },
            "requested_start": "20261026", "requested_end": "20261026",
        }),
    )
    from data_store import data_coverage_repo
    original_record = data_coverage_repo.record_observation_and_merge

    def delayed_record(**kwargs):
        original_before_commit = kwargs["before_commit"]

        def cross_deadline():
            now[0] = 102.0  # Simulate SQLite work crossing the request deadline.
            original_before_commit()

        kwargs["before_commit"] = cross_deadline
        return original_record(**kwargs)

    monkeypatch.setattr(data_coverage_repo, "record_observation_and_merge", delayed_record)
    with pytest.raises(ohlcv_fetch.DailyRangeUnavailableError, match="事务已回滚"):
        ohlcv_fetch.ensure_daily_with_meta(
            "000001", "2026-10-26", "2026-10-26", purpose="current_review",
            total_timeout_seconds=1.0,
        )

    conn = conn_mod.get_conn()
    assert conn.execute("SELECT COUNT(*) FROM ohlcv_observation_batch").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM ohlcv").fetchone()[0] == 0
    conn_mod.reset_for_testing()

def test_transport_timeout_is_capped_to_remaining_budget(monkeypatch):
    monkeypatch.setattr(ohlcv_fetch.time, "monotonic", lambda: 104.0)
    assert ohlcv_fetch._bounded_timeout(109.0, 15.0) == 5.0
    with pytest.raises(ohlcv_fetch.FetchDeadlineExceeded):
        ohlcv_fetch._bounded_timeout(103.0, 15.0)


def test_eastmoney_does_not_start_urllib_fallback_after_deadline(monkeypatch):
    from data_store import source_rights_gate

    now = [10.0]
    curl_calls = []
    urllib_calls = []
    monkeypatch.setattr(ohlcv_fetch.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *args, **kwargs: None)

    def curl_get(*_args, **kwargs):
        curl_calls.append(kwargs["timeout"])
        now[0] = 12.0
        raise TimeoutError("mock curl timeout")

    curl_module = types.ModuleType("curl_cffi.requests")
    curl_module.get = curl_get
    package = types.ModuleType("curl_cffi")
    package.requests = curl_module
    monkeypatch.setitem(sys.modules, "curl_cffi", package)
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", curl_module)

    class Opener:
        def open(self, *_args, **_kwargs):
            urllib_calls.append(True)
            pytest.fail("urllib fallback must not start after the total deadline")

    urllib_module = types.ModuleType("urllib.request")
    urllib_module.Request = lambda *args, **kwargs: object()
    urllib_module.ProxyHandler = lambda *_args, **_kwargs: object()
    urllib_module.build_opener = lambda *_args, **_kwargs: Opener()
    monkeypatch.setitem(sys.modules, "urllib.request", urllib_module)

    # The helper returns None after the in-flight curl call fails; the outer
    # provider-chain deadline check then terminates the request without fallback.
    assert ohlcv_fetch._http_get_json({}, deadline_at=11.0) is None
    assert curl_calls == [1.0]
    assert urllib_calls == []


def test_late_efinance_worker_result_is_not_cached(monkeypatch):
    from data_store import efinance_fallback
    from data_store import source_rights_gate

    done = __import__("threading").Event()
    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *args, **kwargs: None)
    key = ("000001", "20261026", "20261026", 101, "current_review")
    with efinance_fallback._cache_lock:
        efinance_fallback._cache.pop(key, None)
        efinance_fallback._failures.pop(key, None)

    def slow_fetch(*_args, **_kwargs):
        time.sleep(0.08)
        done.set()
        return _frame()

    monkeypatch.setattr(efinance_fallback, "_fetch_sync", slow_fetch)
    deadline_at = time.monotonic() + 0.02
    result = efinance_fallback.fetch_efinance_ohlcv(
        "000001", "20261026", "20261026", purpose="current_review", deadline_at=deadline_at,
    )
    assert result.empty
    assert done.wait(0.5), "mock in-flight worker should finish for cleanup"
    with efinance_fallback._cache_lock:
        assert key not in efinance_fallback._cache


def test_efinance_transport_uses_remaining_budget_and_refuses_late_call(monkeypatch):
    from data_store import efinance_fallback

    calls = []

    class FakeSession:
        def request(self, method, url, *args, **kwargs):
            calls.append(kwargs.get("timeout"))
            return "response"

        def mount(self, *_args, **_kwargs):
            pass

    fake_session = FakeSession()
    efinance_package = types.ModuleType("efinance")
    shared_module = types.ModuleType("efinance.shared")
    shared_module.session = fake_session
    efinance_package.shared = shared_module
    monkeypatch.setitem(sys.modules, "efinance", efinance_package)
    monkeypatch.setitem(sys.modules, "efinance.shared", shared_module)
    monkeypatch.setattr(efinance_fallback, "_session_is_bounded", False)
    monkeypatch.setattr(efinance_fallback.time, "monotonic", lambda: 100.0)

    efinance_fallback._bound_efinance_http()
    monkeypatch.setattr(efinance_fallback._request_context, "deadline_at", 103.0, raising=False)
    assert fake_session.request("GET", "https://example.invalid") == "response"
    assert calls == [(3.0, 3.0)]

    monkeypatch.setattr(efinance_fallback.time, "monotonic", lambda: 104.0)
    with pytest.raises(TimeoutError, match="before efinance HTTP call"):
        fake_session.request("GET", "https://example.invalid")
    assert calls == [(3.0, 3.0)]

