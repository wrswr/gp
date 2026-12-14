"""Frozen P1 input-contract acceptance cases (C01-C18).

These tests intentionally describe the approved contract before its producer is
implemented. Imports are deferred to the fixture so the old-source baseline can
still be collected and report a missing implementation as test failures rather
than a collection error.
"""
from __future__ import annotations

import copy
import importlib
import json
import math
import datetime as dt

import pytest


REQUEST_AT = "2026-10-27T10:00:00+08:00"


@pytest.fixture
def builder():
    try:
        module = importlib.import_module("analysis.quant_contracts")
    except ModuleNotFoundError as exc:
        if exc.name != "analysis.quant_contracts":
            raise
        pytest.fail("P1 implementation pending: analysis.quant_contracts is absent")
    function = getattr(module, "build_kline_input_contract", None)
    assert callable(function), "P1 must expose build_kline_input_contract(payload, *, request_at)"
    return function


@pytest.fixture(autouse=True)
def isolated_kline_cache_db(tmp_path, monkeypatch):
    """Prevent any provider-cache test in this module from touching a real DB."""
    from data_store import connection

    db_path = tmp_path / "kline-cache.sqlite"
    connection_key = str(db_path.resolve())
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(db_path))
    assert connection.db_path().resolve() == db_path.resolve()
    try:
        yield db_path
    finally:
        # Close only this fixture's connection. reset_for_testing() closes every
        # cached connection in the pytest process, which may include unrelated DBs.
        connections = getattr(connection._local, "connections", {})
        isolated_connection = connections.pop(connection_key, None)
        if isolated_connection is not None:
            isolated_connection.close()
        connection._schema_applied.discard(connection_key)


def _bar(day="2026-10-26", *, opened=10, high=11, low=9, close=10.5, **extra):
    return {
        "date": day, "open": opened, "high": high, "low": low, "close": close,
        "volume": 1000, "amount": 10500, **extra,
    }


def _payload(**changes):
    value = {
        "code": "600000", "period": "daily", "purpose": "historical_research",
        "source": "sina", "cache_status": "miss", "price_adjustment": "unknown",
        "received_at": "2026-10-26T15:01:03+08:00", "data_as_of": "2026-10-26",
        "data_stale": False, "available": True, "records": [_bar()],
        "range_coverage": {"coverage_status": "unknown", "complete": False},
    }
    value.update(changes)
    return value


def _build(builder, payload, request_at=REQUEST_AT):
    return builder(payload, request_at=request_at)


def _reason_text(contract):
    return json.dumps(contract, ensure_ascii=False, default=str).lower()


def _structured_reasons(contract):
    return json.dumps(
        {key: contract.get(key) for key in ("missing_fields", "reason_codes", "invalid_records", "errors")},
        ensure_ascii=False, default=str,
    ).lower()


def test_c01_versioned_contract_is_pure_and_keeps_original_payload(builder):
    payload = _payload()
    before = copy.deepcopy(payload)
    result = _build(builder, payload)

    assert result["schema_version"] == "lumo-quant-input-v1"
    assert payload == before
    assert result["code"] == "600000"
    assert result["frequency"] == "1d"
    assert result["purpose"] == "historical_research"


def test_c02_hash_ignores_request_time_but_tracks_market_input(builder):
    payload = _payload()
    first = _build(builder, payload, "2026-10-27T10:00:00+08:00")
    later_request = _build(builder, payload, "2026-10-27T10:05:00+08:00")
    changed_market = _build(builder, _payload(records=[_bar(close=10.6)]))

    assert first["input_hash"] == later_request["input_hash"]
    assert first["request_at"] != later_request["request_at"]
    assert first["input_hash"] != changed_market["input_hash"]


def test_c03_equivalent_daily_dates_and_numeric_encodings_hash_identically(builder):
    compact = _payload(records=[_bar("2026-10-26", opened=10, high=11, low=9, close=10.5)])
    expanded = _payload(records=[_bar(
        "2026-10-26T00:00:00", opened="10.0", high="11.00", low="9.000", close="10.50",
        volume="1000.0", amount="10500.00",
    )])

    compact_hash = _build(builder, compact)["input_hash"]
    assert compact_hash == _build(builder, expanded)["input_hash"]
    negative_zero = _build(builder, _payload(records=[_bar(opened=-0.0, low=-0.0)]))
    normalized_zero = _build(builder, _payload(records=[_bar(opened=0.0, low=0.0)]))
    assert negative_zero["input_hash"] == normalized_zero["input_hash"]
    ordered = _build(builder, _payload(records=[_bar("2026-10-24"), _bar("2026-10-26")]))
    reversed_rows = _build(builder, _payload(records=[_bar("2026-10-26"), _bar("2026-10-24")]))
    duplicate = _build(builder, _payload(records=[_bar("2026-10-24"), _bar("2026-10-26"), _bar("2026-10-26")]))
    assert ordered["input_hash"] != reversed_rows["input_hash"]
    assert ordered["input_hash"] != duplicate["input_hash"]


def test_c04_source_and_adjustment_are_hash_inputs_and_unknown_is_not_guessed(builder):
    base = _build(builder, _payload())
    other_source = _build(builder, _payload(source="efinance"))
    known_adjustment = _build(builder, _payload(price_adjustment="qfq"))
    unknown_adjustment = _build(builder, _payload(price_adjustment=None))
    stale_decoration = _build(builder, _payload(
        source="sina:stale-cache", cache_source="sina", cache_status="stale_fallback", data_stale=True,
    ))

    assert len({base["input_hash"], other_source["input_hash"], known_adjustment["input_hash"]}) == 3
    assert stale_decoration["input_hash"] == base["input_hash"]
    assert stale_decoration["analysis_allowed"] is False
    assert unknown_adjustment["price_adjustment"] == "unknown"


def test_c05_missing_or_naive_received_at_is_null_not_request_time(builder):
    missing = _build(builder, _payload(received_at=None))
    naive = _build(builder, _payload(received_at="2026-10-26T15:01:03"))
    local_fallback = _build(builder, _payload(
        source="local:1d_600000.csv", cache_source="local", cache_status="local_fallback",
        received_at="2026-10-27T10:00:00+08:00", data_stale=True,
    ))

    assert missing["received_at"] is None
    assert naive["received_at"] is None
    assert local_fallback["received_at"] is None
    assert missing["received_at"] != missing["request_at"]
    assert naive["received_at"] != naive["request_at"]
    assert "received_at_unavailable_for_local_file" in _reason_text(local_fallback)
    for result in (missing, naive):
        reasons = _structured_reasons(result)
        assert "received_at" in reasons
        assert any(term in reasons for term in ("missing", "invalid", "timezone", "unavailable", "时区", "缺失"))


def test_c06_daily_bar_keeps_date_granularity_and_future_bar_is_not_admitted(builder):
    daily = _build(builder, _payload())
    future = _build(builder, _payload(records=[_bar("2026-10-28")], data_as_of=None))

    assert daily["last_bar_at"] == "2026-10-26"
    assert future["analysis_allowed"] is False
    assert future["data_status"] != "available"
    assert "future" in _reason_text(future) or "request" in _reason_text(future)


def test_c07_unavailable_input_has_no_records_and_cannot_be_analyzed(builder):
    result = _build(builder, _payload(
        available=False, records=[], source="none", data_stale=True,
        cache_status="miss", received_at=None,
    ))

    assert result["record_count"] == 0
    assert result["valid_record_count"] == 0
    assert result["data_status"] == "unavailable"
    assert result["analysis_allowed"] is False


def test_c07_boolean_source_policy_block_does_not_guess_the_rejection_cause(builder):
    result = _build(builder, _payload(
        purpose="current_review", available=False, records=[], source="none",
        permission_state="unknown_or_denied", gap_status="blocked_source_rights",
    ))

    assert result["analysis_allowed"] is False
    reasons = _structured_reasons(result)
    assert any(term in reasons for term in ("unspecified", "unknown", "not_provided", "未提供", "未知"))
    text = _reason_text(result)
    assert "401" not in text and "403" not in text


def test_c08_stale_history_display_does_not_qualify_as_fresh_current_input(builder):
    display = _build(builder, _payload(
        purpose="display_history", source="sina:stale-cache", cache_status="stale_fallback",
        data_stale=True, available=True,
    ))
    current = _build(builder, _payload(
        purpose="current_review", source="sina:stale-cache", cache_status="stale_fallback",
        data_stale=True, available=False,
    ))

    assert display["purpose"] == "display_history"
    assert display["data_status"] == "available"
    assert display["analysis_allowed"] is False
    assert current["purpose"] == "current_review"
    assert current["analysis_allowed"] is False
    assert "stale" in _reason_text(current)


def test_c09_existing_rights_and_timeline_blocks_are_preserved(builder):
    rights = _build(builder, _payload(
        purpose="current_review", available=False, records=[], source="none",
        permission_state="unknown_or_denied", gap_status="blocked_source_rights",
    ))
    timeline = _build(builder, _payload(
        purpose="current_review", available=False, records=[], source="none",
        permission_state="unknown", gap_status="unknown_expected_timeline",
    ))

    assert rights["analysis_allowed"] is False
    assert timeline["analysis_allowed"] is False
    assert "blocked_source_rights" in _reason_text(rights)
    assert "unknown_expected_timeline" in _reason_text(timeline)


def test_c09_unknown_timeline_or_completeness_never_passes_current_review(builder):
    complete_coverage = {
        "timeline_trusted": True, "coverage_status": "complete", "complete": True,
        "persisted": True, "latest_refreshed": True,
    }
    valid_current = _payload(
        purpose="current_review", available=True, data_stale=False,
        range_coverage=complete_coverage, range_fill_persisted=True,
        range_latest_refreshed=True,
    )
    assert _build(builder, valid_current)["analysis_allowed"] is True

    untrusted_timeline = copy.deepcopy(valid_current)
    untrusted_timeline["range_coverage"]["timeline_trusted"] = False
    unknown_coverage = copy.deepcopy(valid_current)
    unknown_coverage["range_coverage"].update(coverage_status="unknown", complete=False)
    for blocked in (untrusted_timeline, unknown_coverage):
        result = _build(builder, blocked)
        assert result["completeness"] == "unknown"
        assert result["analysis_allowed"] is False


@pytest.mark.parametrize("request_at", [None, "2026-10-27T10:00:00"])
def test_c09_current_review_requires_valid_timezone_aware_request_time(builder, request_at):
    payload = _payload(
        purpose="current_review", available=True, data_stale=False,
        range_coverage={
            "timeline_trusted": True, "coverage_status": "complete", "complete": True,
            "persisted": True, "latest_refreshed": True,
        },
        range_fill_persisted=True, range_latest_refreshed=True,
    )
    result = _build(builder, payload, request_at)
    assert result["request_at"] is None
    assert result["analysis_allowed"] is False


def test_c10_nonfinite_nonpositive_and_boolean_prices_are_invalid(builder):
    rows = [
        _bar(close=float("nan")),
        _bar(close=float("inf")),
        _bar(opened=0, high=1, low=0, close=0.5),
        _bar(opened=True, high=11, low=9, close=10.5),
    ]
    result = _build(builder, _payload(records=rows))

    assert result["record_count"] == 4
    assert result["valid_record_count"] == 0
    assert result["data_status"] == "invalid"
    assert result["analysis_allowed"] is False
    json.dumps(result, allow_nan=False)


def test_c11_invalid_time_and_inconsistent_ohlc_are_reported(builder):
    rows = [
        _bar("not-a-time"),
        _bar("2026-10-26", opened=12, high=11, low=9, close=10),
        _bar("2026-10-26", opened=10, high=11, low=10.8, close=10.5),
    ]
    result = _build(builder, _payload(records=rows))

    assert result["record_count"] == 3
    assert result["valid_record_count"] == 0
    assert result["analysis_allowed"] is False
    assert _reason_text(result)


def test_c12_conflicting_duplicates_and_out_of_order_rows_cannot_claim_complete(builder):
    rows = [
        _bar("2026-10-26", close=10.5),
        _bar("2026-10-26", close=10.8),
        _bar("2026-10-24", close=10.2),
    ]
    result = _build(builder, _payload(
        records=rows, range_coverage={"coverage_status": "complete", "complete": True},
    ))

    assert result["record_count"] == 3
    assert result["completeness"] != "complete"
    assert result["duplicate_count"] == 1
    assert result["conflicting_duplicate_count"] == 1
    assert result["out_of_order_count"] == 1
    assert result["analysis_allowed"] is False
    assert _reason_text(result)


def test_c12_identical_duplicate_is_counted_and_blocks_analysis(builder):
    row = _bar("2026-10-26")
    result = _build(builder, _payload(records=[row, copy.deepcopy(row)]))
    assert result["record_count"] == 2
    assert result["valid_record_count"] == 2
    assert result["duplicate_count"] == 1
    assert result["conflicting_duplicate_count"] == 0
    assert result["analysis_allowed"] is False


def test_c13_optional_volume_and_amount_do_not_become_fake_zero_or_vwap(builder):
    missing = _build(builder, _payload(records=[_bar(volume=None, amount=None)]))
    absent_row = _bar()
    absent_row.pop("volume")
    absent_row.pop("amount")
    absent = _build(builder, _payload(records=[absent_row]))
    all_zero = _build(builder, _payload(records=[_bar(volume=0, amount=0)]))

    assert missing["valid_record_count"] == 1
    optional_reasons = _structured_reasons(missing)
    assert "volume" in optional_reasons and "amount" in optional_reasons
    assert absent["valid_record_count"] == 1
    assert absent["missing_optional_fields"] == ["amount", "volume"]
    assert all_zero["valid_record_count"] == 1
    assert "vwap" not in all_zero


def test_c14_unknown_completeness_is_separate_from_row_validity(builder):
    result = _build(builder, _payload(
        purpose="display_history", range_coverage=None,
    ))

    assert result["completeness"] == "unknown"
    assert result["data_status"] == "available"
    assert result["record_count"] == result["valid_record_count"] == 1


def test_c15_all_reachable_nonempty_service_payload_exits_attach_contract(builder, monkeypatch):
    from webui.services import capture_kline_service as service_module
    from webui.services.capture_kline_service import StockKlineService
    from data_store import kline_range_contract
    from data_store.kline_range_contract import RangeProviderCapability, TrustedBarTimeline

    rows = [_bar("2026-10-24"), _bar("2026-10-26", close=10.6)]
    monkeypatch.setattr(service_module, "analyze_operations", lambda *_a, **_k: {})
    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda _request: True)

    timeline = TrustedBarTimeline(("2026-10-27 10:00:00",), "trusted_test_calendar", "v1", True)
    complete = {
        "range_coverage": {"complete": True, "coverage_status": "complete", "timeline_trusted": True,
                           "persisted": True, "latest_refreshed": True},
        "range_fill_persisted": True, "range_latest_refreshed": True,
        "cache_status": "miss", "received_at": "2026-10-27T10:01:03+08:00", "data_stale": False,
    }

    def configured(*, sina_rows=(), sina_meta=None, sina_error=None,
                   efinance_rows=(), efinance_meta=None, local_rows=(),
                   local_source="test.csv", purpose="display_history",
                   timeline_enabled=False, cap="sina", policy=True):
        def policy_fn(request):
            if callable(policy):
                return policy(request)
            return policy

        capability = None
        if cap == "sina":
            capability = RangeProviderCapability(
                source="sina", periods=("5m",), supports_time_range=True,
                supports_pagination=True, max_page_bars=100, contract_version="v1",
            )
        elif cap == "efinance":
            capability = RangeProviderCapability(
                source="efinance", periods=("5m",), supports_time_range=True,
                supports_pagination=True, max_page_bars=100, contract_version="v1",
            )
        elif cap == "incomplete":
            capability = RangeProviderCapability(
                source="sina", periods=("5m",), supports_time_range=False,
                supports_pagination=False, max_page_bars=0, contract_version="v1",
            )
        service = StockKlineService(
            "unused", source_policy=policy_fn,
            bar_timeline_provider=(lambda *_a: timeline) if timeline_enabled else None,
            range_provider_capability=capability,
            range_fetcher=lambda *_a, **_kw: [],
        )
        service._trusted_bar_timeline = (
            (lambda *_a, **_kw: timeline) if timeline_enabled else (lambda *_a, **_kw: None)
        )
        service._fetch_sina_kline_cached = lambda *_a, **_kw: (
            copy.deepcopy(list(sina_rows)), dict(sina_meta or {}),
        ) if not sina_error else (_raise(sina_error))
        service._fetch_efinance_kline_cached = lambda *_a, **_kw: (
            copy.deepcopy(list(efinance_rows)), dict(efinance_meta or {"cache_status": "miss"}),
        )
        service.load_local_kline = lambda *_a, **_kw: (copy.deepcopy(list(local_rows)), local_source if local_rows else None)
        service._pattern_payload = lambda *_a, **_k: {}
        service._range_metadata = lambda _rows, meta, _limit, **_kw: {
            "received_at": meta.get("received_at"),
            "data_stale": bool(meta.get("data_stale")),
            "cache_status": meta.get("cache_status"),
            "cache_source": meta.get("cache_source"),
            "range_coverage": meta.get("range_coverage", {
                "timeline_trusted": timeline_enabled,
                "coverage_status": "unknown", "complete": False,
                "persisted": False, "latest_refreshed": False,
            }),
            "range_fill_persisted": meta.get("range_fill_persisted", False),
            "range_latest_refreshed": meta.get("range_latest_refreshed", False),
        }
        service._overlay_realtime = lambda *_a, **_kw: None
        return service

    def _raise(message):
        raise RuntimeError(message)

    cases = [
        ("display_sina_fresh", configured(sina_rows=rows, sina_meta={"cache_status": "miss", "received_at": "2026-10-27T10:01:03+08:00"})),
        ("display_efinance_fresh", configured(efinance_rows=rows, efinance_meta={"cache_status": "miss", "received_at": "2026-10-27T10:01:03+08:00"})),
        ("display_sina_stale", configured(sina_rows=rows, sina_meta={"cache_status": "stale_fallback", "cache_source": "sina", "data_stale": True})),
        ("display_efinance_stale", configured(efinance_rows=rows, efinance_meta={"cache_status": "stale_fallback", "cache_source": "efinance", "data_stale": True})),
        ("display_local_fallback", configured(local_rows=rows)),
        ("display_sina_error", configured(sina_error="fixture error")),
        ("display_all_sources_blocked", configured(policy=False)),
        ("display_ordinary_miss", configured()),
        ("current_missing_timeline", configured(purpose="current_review")),
        ("current_missing_capability", configured(purpose="current_review", timeline_enabled=True, cap=None)),
        ("current_incomplete_capability", configured(purpose="current_review", timeline_enabled=True, cap="incomplete")),
        ("current_rights_block", configured(purpose="current_review", timeline_enabled=True, policy=False)),
        ("current_sina_fresh", configured(purpose="current_review", timeline_enabled=True, cap="sina", sina_rows=rows, sina_meta=complete)),
        ("current_efinance_fresh", configured(purpose="current_review", timeline_enabled=True, cap="efinance", efinance_rows=rows, efinance_meta=complete)),
        ("current_no_online_rows", configured(purpose="current_review", timeline_enabled=True)),
        ("current_sina_stale", configured(purpose="current_review", timeline_enabled=True, cap="sina", sina_rows=rows, sina_meta={"cache_status": "stale_fallback", "received_at": "2026-10-26T10:00:00+08:00", "data_stale": True})),
        ("current_efinance_stale", configured(purpose="current_review", timeline_enabled=True, cap="efinance", efinance_rows=rows, efinance_meta={"cache_status": "stale_fallback", "received_at": "2026-10-26T10:00:00+08:00", "data_stale": True})),
    ]
    for label, service in cases:
        payload, error = service.get_payload("600000", period="5m" if label.startswith("current_") else "daily", purpose="current_review" if label.startswith("current_") else "display_history")
        assert error is None, label
        assert payload is not None, label
        assert payload["input_contract"]["schema_version"] == "lumo-quant-input-v1", label
        assert payload["input_contract"]["code"] == "600000", label
        assert payload["input_contract"]["purpose"] == ("current_review" if label.startswith("current_") else "display_history"), label
        if label in {"current_sina_fresh", "current_efinance_fresh"}:
            assert payload["input_contract"]["analysis_allowed"] is True, label
        if label.startswith("current_") and label not in {"current_sina_fresh", "current_efinance_fresh"}:
            assert payload["input_contract"]["analysis_allowed"] is False, label

    # Static source mapping: current-review local fallback is unreachable because
    # the no-online-rows return precedes the local-file lookup in _get_payload_impl.


def test_range_coverage_round_trips_without_changing_bar_payload_or_ttl():
    from data_store import kline_cache_repo
    from data_store.connection import get_conn

    bars = [_bar("2026-10-26")]
    provenance = {"2026-10-26": "batch-sina-1"}
    original = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": bars, "provenance_by_timestamp": provenance,
        "range_coverage": {"complete": True, "legacy_inline": True},
    }
    kline_cache_repo.set_("600000", "5", original, source="sina")
    main_key = kline_cache_repo._cache_key("600000", "5", "sina")
    before = get_conn().execute(
        "SELECT payload, updated_at, ttl_seconds FROM kv_cache WHERE namespace=? AND key=?",
        (kline_cache_repo._NAMESPACE, main_key),
    ).fetchone()
    coverage = {
        "timeline_trusted": True, "coverage_status": "complete", "complete": True,
        "persisted": True, "coverage_record_persisted": True,
    }

    kline_cache_repo.set_range_coverage(
        "600000", "5", coverage, source="sina", expected_payload=original,
    )

    read_payload, read_at = kline_cache_repo.get("600000", "5", source="sina")
    after = get_conn().execute(
        "SELECT payload, updated_at, ttl_seconds FROM kv_cache WHERE namespace=? AND key=?",
        (kline_cache_repo._NAMESPACE, main_key),
    ).fetchone()
    assert kline_cache_repo.get_range_coverage("600000", "5", source="sina") == coverage
    assert read_payload["range_coverage"] == coverage
    assert read_payload["records"] == bars
    assert read_payload["provenance_by_timestamp"] == provenance
    assert read_at is not None
    assert tuple(before) == tuple(after)
    assert after["ttl_seconds"] == 0
    raw = json.loads(after["payload"])
    assert raw == original


def test_new_bar_payload_invalidates_old_coverage_then_range_fill_stores_new_coverage():
    from data_store import kline_cache_repo

    old_rows = [_bar("2026-10-26", close=10.5)]
    new_rows = [_bar("2026-10-27", close=11.2)]
    old_payload = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": old_rows, "provenance_by_timestamp": {"2026-10-26": "old-batch"},
        "range_coverage": {"complete": True, "contract_version": "old"},
    }
    old_coverage = {
        "complete": True, "coverage_status": "complete", "contract_version": "old",
    }
    kline_cache_repo.set_("600000", "5", old_payload, source="sina")
    kline_cache_repo.set_range_coverage(
        "600000", "5", old_coverage, source="sina", expected_payload=old_payload,
    )
    assert kline_cache_repo.get("600000", "5", "sina")[0]["range_coverage"]["contract_version"] == "old"

    new_payload = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": new_rows, "provenance_by_timestamp": {"2026-10-27": "new-batch"},
        "range_coverage": {"complete": True, "contract_version": "old"},
    }
    kline_cache_repo.set_("600000", "5", new_payload, source="sina")
    after_bar_refresh, _ = kline_cache_repo.get("600000", "5", "sina")

    assert after_bar_refresh["records"] == new_rows
    assert after_bar_refresh["provenance_by_timestamp"] == {"2026-10-27": "new-batch"}
    assert "range_coverage" not in after_bar_refresh
    assert kline_cache_repo.get_range_coverage("600000", "5", "sina") is None

    # Range-fill commits bars first and writes coverage only for those new bars.
    new_coverage = {
        "complete": True, "coverage_status": "complete", "contract_version": "new",
    }
    kline_cache_repo.set_range_coverage(
        "600000", "5", new_coverage, source="sina", expected_payload=new_payload,
    )
    after_range_fill, _ = kline_cache_repo.get("600000", "5", "sina")
    assert after_range_fill["range_coverage"]["contract_version"] == "new"


def test_failed_bar_update_rolls_back_coverage_invalidation(monkeypatch):
    from data_store import kline_cache_repo

    old_payload = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": [_bar("2026-10-26")],
        "provenance_by_timestamp": {"2026-10-26": "stable-batch"},
    }
    coverage = {"complete": True, "coverage_status": "complete"}
    kline_cache_repo.set_("600000", "5", old_payload, source="sina")
    kline_cache_repo.set_range_coverage(
        "600000", "5", coverage, source="sina", expected_payload=old_payload,
    )
    real_set = kline_cache_repo.kv_repo.set_
    bar_key = kline_cache_repo._cache_key("600000", "5", "sina")

    def fail_bar_write(namespace, key, payload, ttl_seconds=0):
        if namespace == kline_cache_repo._NAMESPACE and key == bar_key:
            raise OSError("isolated bar-cache write failure")
        return real_set(namespace, key, payload, ttl_seconds=ttl_seconds)

    monkeypatch.setattr(kline_cache_repo.kv_repo, "set_", fail_bar_write)
    with pytest.raises(OSError, match="isolated bar-cache write failure"):
        kline_cache_repo.set_(
            "600000", "5", {**old_payload, "records": [_bar("2026-10-27")]}, source="sina",
        )

    cached, _ = kline_cache_repo.get("600000", "5", "sina")
    assert cached["records"] == old_payload["records"]
    assert kline_cache_repo.get_range_coverage("600000", "5", "sina")["complete"] is True


def test_stale_range_fill_coverage_cannot_attach_after_newer_bar_update():
    from data_store import kline_cache_repo

    bars_a = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": [_bar("2026-10-26", close=10.5)],
        "provenance_by_timestamp": {"2026-10-26": "batch-a"},
    }
    bars_b = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": [_bar("2026-10-27", close=11.2)],
        "provenance_by_timestamp": {"2026-10-27": "batch-b"},
        "range_coverage": {"complete": True, "contract_version": "stale-inline-a"},
    }
    coverage_a = {
        "complete": True, "coverage_status": "complete", "contract_version": "a",
    }

    # Interleave A's range-fill with B's ordinary refresh before A writes coverage.
    kline_cache_repo.set_("600000", "5", bars_a, source="sina")
    kline_cache_repo.set_("600000", "5", bars_b, source="sina")
    with pytest.raises(RuntimeError, match="payload revision no longer matches"):
        kline_cache_repo.set_range_coverage(
            "600000", "5", coverage_a, source="sina", expected_payload=bars_a,
        )

    assert coverage_a["complete"] is False
    assert coverage_a["coverage_record_persisted"] is False
    cached_b, _ = kline_cache_repo.get("600000", "5", "sina")
    assert cached_b["records"] == bars_b["records"]
    assert cached_b["provenance_by_timestamp"] == bars_b["provenance_by_timestamp"]
    assert "range_coverage" not in cached_b
    assert kline_cache_repo.get_range_coverage("600000", "5", "sina") is None


def test_get_rejects_coverage_bound_to_a_different_payload_revision():
    from data_store import kline_cache_repo, kv_repo

    bars_a = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": [_bar("2026-10-26", close=10.5)],
        "provenance_by_timestamp": {"2026-10-26": "batch-a"},
    }
    bars_b = {
        "schema_version": 1, "source": "sina", "interval": "5",
        "records": [_bar("2026-10-27", close=11.2)],
        "provenance_by_timestamp": {"2026-10-27": "batch-b"},
    }
    kline_cache_repo.set_("600000", "5", bars_a, source="sina")
    kline_cache_repo.set_range_coverage(
        "600000", "5", {"complete": True, "coverage_status": "complete"},
        source="sina", expected_payload=bars_a,
    )

    # Simulate a stale row surviving outside the repository's normal set_ path.
    kv_repo.set_(
        kline_cache_repo._NAMESPACE,
        kline_cache_repo._cache_key("600000", "5", "sina"),
        bars_b,
        ttl_seconds=0,
    )
    cached_b, _ = kline_cache_repo.get("600000", "5", "sina")

    assert cached_b["records"] == bars_b["records"]
    assert "range_coverage" not in cached_b
    assert kline_cache_repo.get_range_coverage(
        "600000", "5", "sina", expected_payload=bars_b,
    ) is None


def test_range_coverage_isolated_by_source_normalized_code_and_interval():
    from data_store import kline_cache_repo

    entries = [
        ("600000", "5", "sina", {"tag": "sina"}),
        ("600000", "5", "efinance", {"tag": "efinance"}),
        ("000001", "5", "sina", {"tag": "other-code"}),
        ("600000", "15", "sina", {"tag": "other-interval"}),
    ]
    for code, interval, source, coverage in entries:
        kline_cache_repo.set_range_coverage(code, interval, coverage, source=source)

    assert kline_cache_repo.get_range_coverage("600000", "5", "sina") == {
        "tag": "sina", "coverage_record_persisted": True,
    }
    assert kline_cache_repo.get_range_coverage("600000", "5", "efinance") == {
        "tag": "efinance", "coverage_record_persisted": True,
    }
    assert kline_cache_repo.get_range_coverage("1", " 5 ", "SINA") == {
        "tag": "other-code", "coverage_record_persisted": True,
    }
    assert kline_cache_repo.get_range_coverage("600000", "15", "sina") == {
        "tag": "other-interval", "coverage_record_persisted": True,
    }


def test_blocked_current_review_persists_unknown_coverage_without_claiming_data():
    from data_store import kline_cache_repo
    from webui.services.capture_kline_service import StockKlineService

    payload, error = StockKlineService("unused").get_payload(
        "600000", period="5m", purpose="current_review",
    )

    assert error is None
    assert payload["available"] is False
    assert payload["range_coverage"]["coverage_status"] == "unknown"
    assert payload["range_coverage"]["complete"] is False
    assert payload["range_coverage"]["persisted"] is False
    assert payload["range_coverage"]["coverage_record_persisted"] is True
    stored = kline_cache_repo.get_range_coverage("600000", "5", source="none")
    assert stored == payload["range_coverage"]


def test_range_coverage_write_failure_is_fail_closed_and_legacy_inline_is_not_trusted(monkeypatch):
    from data_store import kline_cache_repo, kv_repo, kline_range_contract
    from data_store.kline_range_contract import RangeProviderCapability, TrustedBarTimeline
    from webui.services.capture_kline_service import StockKlineService

    timeline = TrustedBarTimeline(
        ("2026-10-27 10:00:00",), "trusted_test_calendar", "v1", True,
        as_of="2026-10-27 10:00:00",
    )
    capability = RangeProviderCapability(
        source="sina", periods=("5m",), supports_time_range=True,
        supports_pagination=True, max_page_bars=10, contract_version="v1",
    )
    service = StockKlineService(
        "unused", source_policy=lambda _request: True,
        bar_timeline_provider=lambda *_a: timeline,
        range_provider_capability=capability,
        range_fetcher=lambda **_kwargs: [
            _bar("2026-10-27 10:00:00", close=10.5),
        ],
    )
    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda _request: True)
    monkeypatch.setattr(service, "_record_kline_fetch", lambda *_a, **_k: {
        "fetch_status": "success", "persisted": True, "batch_id": "isolated-test-batch",
    })
    real_kv_set = kv_repo.set_

    def fail_only_coverage_write(namespace, key, payload, ttl_seconds=0):
        if str(key).startswith("range_coverage:"):
            raise OSError("isolated coverage-store failure")
        return real_kv_set(namespace, key, payload, ttl_seconds=ttl_seconds)

    monkeypatch.setattr(kv_repo, "set_", fail_only_coverage_write)
    result, error = service.get_payload(
        "600000", period="5m", purpose="current_review",
    )

    assert error is None
    assert result["available"] is False
    assert result["range_coverage"]["complete"] is False
    assert result["range_coverage"]["coverage_status"] == "incomplete"
    assert result["range_coverage"]["coverage_record_persisted"] is False
    assert result["range_coverage"]["persisted"] is False
    assert result["range_fill_persisted"] is False
    cached, _ = kline_cache_repo.get("600000", "5", source="sina")
    assert cached is not None
    assert "range_coverage" not in cached


def test_c16_existing_payload_fields_and_invalid_code_tuple_protocol_remain_compatible(monkeypatch):
    from webui.services.capture_kline_service import StockKlineService

    service = StockKlineService("unused")
    payload, error = service.get_payload("not-a-stock-code")

    assert payload is None
    assert error == "Invalid stock code"


def test_c17_current_review_rights_gate_precedes_realtime_quote_overlay(monkeypatch):
    from data_store import kline_range_contract
    from webui.services.capture_kline_service import StockKlineService

    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda _request: False)
    service = StockKlineService(
        "unused",
        bar_timeline_provider=lambda *_: kline_range_contract.TrustedBarTimeline(
            ("2026-10-27 10:00:00",), "trusted_test_calendar", "v1", True
        ),
        range_provider_capability=kline_range_contract.RangeProviderCapability(
            source="sina", periods=("5m",), supports_time_range=True,
            supports_pagination=True, max_page_bars=100, contract_version="v1",
        ),
        range_fetcher=lambda *_a, **_k: [],
    )
    quote_calls = []
    service.set_quote_provider(lambda codes: quote_calls.append(codes) or {})
    payload, error = service.get_payload("600000", period="5m", purpose="current_review")

    assert error is None
    assert payload["available"] is False
    assert payload["records"] == []
    assert quote_calls == []
    assert payload["input_contract"]["schema_version"] == "lumo-quant-input-v1"
    assert payload["input_contract"]["analysis_allowed"] is False


def test_c17_daily_quote_overlay_is_hashed_as_returned_bars_not_quote_metadata(builder, monkeypatch):
    from data_store import kline_range_contract
    from webui.services import capture_kline_service as service_module
    from webui.services.capture_kline_service import StockKlineService

    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda _request: True)
    monkeypatch.setattr(service_module, "analyze_operations", lambda *_a, **_k: {})
    real_date = dt.date

    class FrozenDate(real_date):
        @classmethod
        def today(cls):
            return cls(2026, 10, 27)

    monkeypatch.setattr(service_module.datetime, "date", FrozenDate)
    today = FrozenDate(2026, 10, 27).isoformat()
    raw_rows = [_bar(today, close=10.2)]
    service = StockKlineService("unused", source_policy=lambda _request: True)
    service._trusted_bar_timeline = lambda *_a, **_k: None
    service._fetch_sina_kline_cached = lambda *_a, **_k: (
        copy.deepcopy(raw_rows),
        {"cache_status": "miss", "received_at": "2026-10-27T10:01:00+08:00", "data_stale": False},
    )
    service._fetch_efinance_kline_cached = lambda *_a, **_k: ([], {"cache_status": "miss"})
    service._pattern_payload = lambda *_a, **_k: []
    service._range_metadata = lambda _rows, meta, _limit, **_kw: {
        "received_at": meta.get("received_at"), "data_stale": False,
        "cache_status": meta.get("cache_status"),
    }
    service.set_quote_provider(lambda _codes: {
        "600000": {"price": 10.8, "change_pct": 4.0, "change_amount": 0.4, "name": "test"},
    })

    payload, error = service.get_payload("600000", period="daily", purpose="display_history")

    assert error is None and payload is not None
    assert payload["records"][-1]["close"] == 10.8
    assert payload["quote"]["applied"] is True
    contract = payload["input_contract"]
    rebuilt = _build(builder, payload, contract["request_at"])
    assert contract["input_hash"] == rebuilt["input_hash"]
    payload["quote_updated_at"] = "2099-01-01T00:00:00"
    metadata_only_change = _build(builder, payload, contract["request_at"])
    assert metadata_only_change["input_hash"] == contract["input_hash"]
    changed_record = copy.deepcopy(payload)
    changed_record["records"][-1]["close"] = 10.9
    assert _build(builder, changed_record, contract["request_at"])["input_hash"] != contract["input_hash"]


def test_c18_counts_are_consistent_and_contract_is_strict_json(builder):
    multi_error = {
        "date": "not-a-date", "open": None, "high": 0, "low": 0,
        "close": float("nan"),
    }
    payload = _payload(records=[_bar(), multi_error, _bar("2026-10-27", close=math.nan), None])
    result = _build(builder, payload)

    assert result["record_count"] == len(payload["records"])
    assert result["valid_record_count"] == 1
    assert result["invalid_record_count"] == 3
    assert result["invalid_record_count"] == result["record_count"] - result["valid_record_count"]
    reasons = result["row_reason_counts"]
    assert reasons["invalid_timestamp"] == 1
    assert reasons["invalid_open"] == 1
    assert reasons["invalid_high"] == 1
    assert reasons["record_not_object"] == 1
    assert result["data_status"] == "available_with_gaps"
    missing_records = _build(builder, _payload(records=None))
    assert missing_records["record_count"] is None
    assert "records_missing_or_invalid_type" in missing_records["reason_codes"]
    json.dumps(result, ensure_ascii=False, allow_nan=False)
