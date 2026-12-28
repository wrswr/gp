"""Contract tests for turnover provenance; fixtures never represent market outcomes."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from analysis import market_turnover_gate as gate


EXPECTED = {"2026-12-25": "confirmed"}
NAMES = ["SSE", "SZSE", "BSE"]


def normalized_components(*, amounts=(10_000_000_000, 20_000_000_000, 30_000_000_000),
                          dates=("2026-12-25",) * 3, units=("CNY",) * 3,
                          verified=(True, True, True), timestamps=None):
    """Pure normalized-contract inputs used only to test status arithmetic."""
    return {
        name: {"amount": amounts[index], "trade_date": dates[index],
               "unit": units[index], "unit_verified": verified[index],
               **({"source_timestamp": timestamps[index]} if timestamps is not None else {})}
        for index, name in enumerate(NAMES)
    }


def test_three_verified_same_day_components_produce_only_contract_total():
    result = gate._status_snapshot(
        source="contract-test", transport_status="success", expected_components=NAMES,
        components=normalized_components(), expected_trade_dates=EXPECTED,
    )
    assert result["data_status"] == "complete"
    assert result["coverage_complete"] is True
    assert result["received_components"] == NAMES
    assert result["trade_date"] == "2026-12-25"
    assert result["turnover_trillion"] == 0.06


@pytest.mark.parametrize("missing", NAMES)
def test_two_of_three_is_partial_and_never_exposes_valid_total(missing):
    components = normalized_components()
    components.pop(missing)
    result = gate._status_snapshot(
        source="contract-test", transport_status="success", expected_components=NAMES,
        components=components, expected_trade_dates=EXPECTED,
    )
    assert result["data_status"] == "partial"
    assert result["coverage_complete"] is False
    assert result["turnover_trillion"] is None
    assert len(result["received_components"]) == 2


@pytest.mark.parametrize("dates", [
    ("2026-12-25", "2026-12-24", "2026-12-25"),
    (None, None, None),
])
def test_mismatched_or_missing_source_date_is_invalid(dates):
    result = gate._status_snapshot(
        source="contract-test", transport_status="success", expected_components=NAMES,
        components=normalized_components(dates=dates), expected_trade_dates=EXPECTED,
    )
    assert result["data_status"] == "invalid"
    assert result["coverage_complete"] is False
    assert result["turnover_trillion"] is None


def test_unverified_provider_unit_is_unknown_not_invalid_or_complete():
    result = gate._status_snapshot(
        source="provider-contract-not-reviewed", transport_status="success", expected_components=NAMES,
        components=normalized_components(verified=(False, False, False)),
        expected_trade_dates=EXPECTED,
    )
    assert result["data_status"] == "unverified"
    assert result["reason"] == "component_unit_contract_not_verified"
    assert result["coverage_complete"] is False and result["turnover_trillion"] is None


@pytest.mark.parametrize("amount", [0.0, -1.0, float("nan"), float("inf")])
def test_zero_negative_and_nonfinite_component_amounts_are_invalid(amount):
    components = normalized_components()
    components["BSE"]["amount"] = amount
    result = gate._status_snapshot(
        source="contract-test", transport_status="success", expected_components=NAMES,
        components=components, expected_trade_dates=EXPECTED,
    )
    assert result["data_status"] == "invalid"
    assert result["reason"] == "component_amount_not_positive_finite"
    assert result["turnover_trillion"] is None


def test_stale_and_calendar_provisional_dates_are_not_complete():
    stale = gate._status_snapshot(
        source="contract-test", transport_status="success", expected_components=NAMES,
        components=normalized_components(dates=("2026-12-24",) * 3),
        expected_trade_dates=EXPECTED,
    )
    assert stale["data_status"] == "stale"
    provisional = gate._status_snapshot(
        source="contract-test", transport_status="success", expected_components=NAMES,
        components=normalized_components(dates=("2026-12-26",) * 3),
        expected_trade_dates={"2026-12-26": "provisional"},
    )
    assert provisional["data_status"] == "partial"
    assert provisional["reason"] == "trade_date_calendar_provisional"


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


def test_http_200_empty_sina_and_tencent_bodies_are_unavailable(monkeypatch):
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_args, **_kwargs: Response(b""))
    monkeypatch.setattr(gate, "_expected_trade_dates", lambda: EXPECTED)
    for result in (gate._fetch_sina_index_turnover(), gate._fetch_tencent_index_turnover()):
        assert result["transport_status"] == "success"
        assert result["data_status"] == "unavailable"
        assert result["coverage_complete"] is False
        assert result["turnover_trillion"] is None


def test_sina_six_field_index_format_has_no_source_date_and_unit_stays_unverified(monkeypatch):
    import urllib.request

    # Format-only fixture based on documented s_ index payload shape: name,
    # price, change, pct, volume, amount. Values are deliberately synthetic
    # and are not interpreted as observed market data.
    body = "\n".join([
        'var hq_str_s_sh000001="SSE,1,0,0,1,100";',
        'var hq_str_s_sz399001="SZSE,1,0,0,1,200";',
        'var hq_str_s_bj899050="BSE,1,0,0,1,300";',
    ]).encode("gbk")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_args, **_kwargs: Response(body))
    monkeypatch.setattr(gate, "_expected_trade_dates", lambda: EXPECTED)
    result = gate._fetch_sina_index_turnover()
    assert result["transport_status"] == "success"
    assert result["received_components"] == NAMES
    assert result["trade_date"] is None
    assert result["data_status"] == "unverified"
    assert result["reason"] == "freshness_not_verified"
    assert result["coverage_complete"] is False
    assert result["turnover_trillion"] is None


def test_tencent_reads_timestamp_only_from_field_30_and_keeps_unit_unverified(monkeypatch):
    import urllib.request

    bodies = []
    for _ in NAMES:
        parts = [""] * 38
        parts[30] = "20261225150000"
        parts[37] = "100"
        bodies.append("~".join(parts))
    codes = ["sh000001", "sz399001", "bj899050"]
    body = "".join(f'v_{code}="{row}";\n' for code, row in zip(codes, bodies)).encode("gbk")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_args, **_kwargs: Response(body))
    monkeypatch.setattr(gate, "_expected_trade_dates", lambda: EXPECTED)
    result = gate._fetch_tencent_index_turnover()
    assert result["trade_date"] == "2026-12-25"
    assert result["received_components"] == NAMES
    assert result["data_status"] == "unverified"
    assert result["coverage_complete"] is False
    assert result["source_timestamp"] == "2026-12-25 15:00:00"


def test_tencent_same_day_early_snapshot_is_stale_after_close():
    result = gate._status_snapshot(
        source="tencent-contract", transport_status="success", expected_components=NAMES,
        components={name: {"amount": 100, "unit": "CNY_10K", "unit_verified": False,
                           "trade_date": "2026-12-25", "source_timestamp": "2026-12-25 09:31:00"}
                    for name in NAMES},
        expected_trade_dates=EXPECTED,
        source_timestamp_supported=True,
        now=datetime(2026, 12, 25, 15, 4, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert result["data_status"] == "stale"
    assert result["reason"] == "source_timestamp_stale"
    assert result["turnover_trillion"] is None


def test_tencent_daily_snapshot_before_close_is_stale_outside_session():
    result = gate._status_snapshot(
        source="tencent-contract", transport_status="success", expected_components=NAMES,
        components={name: {"amount": 100, "unit": "CNY_10K", "unit_verified": False,
                           "trade_date": "2026-12-25", "source_timestamp": "2026-12-25 14:59:00"}
                    for name in NAMES},
        expected_trade_dates=EXPECTED,
        source_timestamp_supported=True,
        now=datetime(2026, 12, 26, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert result["data_status"] == "stale"
    assert result["reason"] == "post_close_snapshot_not_final"


def test_supported_source_timestamp_is_required_for_each_received_component():
    result = gate._status_snapshot(
        source="tencent-contract", transport_status="success", expected_components=NAMES,
        components=normalized_components(
            verified=(False, False, False),
            timestamps=("2026-12-25 15:01:00", "2026-12-25 15:02:00", None),
        ),
        expected_trade_dates=EXPECTED, source_timestamp_supported=True,
        now=datetime(2026, 12, 25, 15, 4, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert result["data_status"] == "invalid"
    assert result["reason"] == "source_timestamp_missing"
    assert result["missing_timestamp_components"] == ["BSE"]
    assert result["component_timestamp_checks"]["BSE"] == {
        "status": "missing", "reason": "source_timestamp_missing",
    }


def test_supported_source_timestamp_rejects_one_component_from_wrong_date():
    result = gate._status_snapshot(
        source="tencent-contract", transport_status="success", expected_components=NAMES,
        components=normalized_components(
            verified=(False, False, False),
            timestamps=("2026-12-25 15:01:00", "2026-12-24 15:01:00", "2026-12-25 15:02:00"),
        ),
        expected_trade_dates=EXPECTED, source_timestamp_supported=True,
        now=datetime(2026, 12, 25, 15, 4, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert result["data_status"] == "invalid"
    assert result["reason"] == "source_timestamp_date_mismatch"
    assert result["component_timestamp_checks"]["SZSE"]["status"] == "invalid"


def test_supported_source_timestamp_rejects_future_component_during_and_after_close():
    for now, timestamps in (
        (datetime(2026, 12, 25, 15, 4, tzinfo=ZoneInfo("Asia/Shanghai")),
         ("2026-12-25 15:01:00", "2026-12-25 15:20:00", "2026-12-25 15:02:00")),
        (datetime(2026, 12, 25, 15, 10, tzinfo=ZoneInfo("Asia/Shanghai")),
         ("2026-12-25 15:01:00", "2026-12-25 15:20:00", "2026-12-25 15:02:00")),
    ):
        result = gate._status_snapshot(
            source="tencent-contract", transport_status="success", expected_components=NAMES,
            components=normalized_components(verified=(False, False, False), timestamps=timestamps),
            expected_trade_dates=EXPECTED, source_timestamp_supported=True, now=now,
        )
        assert result["data_status"] == "invalid"
        assert result["reason"] == "source_timestamp_in_future"
        assert result["component_timestamp_checks"]["SZSE"]["status"] == "invalid"


def test_supported_source_timestamp_rejects_one_stale_component():
    result = gate._status_snapshot(
        source="tencent-contract", transport_status="success", expected_components=NAMES,
        components=normalized_components(
            verified=(False, False, False),
            timestamps=("2026-12-25 14:59:00", "2026-12-25 15:00:00", "2026-12-25 15:01:00"),
        ),
        expected_trade_dates=EXPECTED, source_timestamp_supported=True,
        now=datetime(2026, 12, 25, 15, 10, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert result["data_status"] == "stale"
    assert result["reason"] == "post_close_snapshot_not_final"
    assert result["component_timestamp_checks"]["SSE"]["status"] == "stale"


def test_tencent_date_in_neighbor_field_does_not_count_as_source_timestamp(monkeypatch):
    import urllib.request

    rows = []
    for _ in NAMES:
        parts = [""] * 38
        parts[29] = "20261225150000"
        parts[37] = "100"
        rows.append("~".join(parts))
    body = "".join(f'v_{code}="{row}";\n' for code, row in zip(
        ["sh000001", "sz399001", "bj899050"], rows)).encode("gbk")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_args, **_kwargs: Response(body))
    monkeypatch.setattr(gate, "_expected_trade_dates", lambda: EXPECTED)
    result = gate._fetch_tencent_index_turnover()
    assert result["data_status"] == "invalid"
    assert result["reason"] == "component_parse_invalid"
    assert result["turnover_trillion"] is None


def test_local_sqlite_partial_rows_are_diagnostic_only(tmp_path, monkeypatch):
    import sqlite3

    db = tmp_path / "market.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE market_daily (trade_date TEXT, amount REAL)")
        conn.executemany("INSERT INTO market_daily VALUES (?, ?)", [
            ("20261225", 100_000_000_000), ("20261225", 200_000_000_000),
        ])
    monkeypatch.setattr(gate, "_db_path", lambda: db)
    monkeypatch.setattr(gate, "_expected_trade_dates", lambda: EXPECTED)
    result = gate._read_local_sqlite_turnover()
    assert result["transport_status"] == "success"
    assert result["data_status"] == "partial"
    assert result["coverage_complete"] is False
    assert result["turnover_trillion"] is None
    assert result["diagnostic_turnover_trillion"] is not None
    assert result["received_components"] == []
    assert result["observed_rows"] == 2


def test_online_source_priority_keeps_production_compatibility_and_shadow_separate(monkeypatch):
    monkeypatch.setattr(gate, "load_gate_config", lambda: {
        "enabled": True, "threshold_trillion": 1.5, "updated_at": None,
    })
    sina = {"source": "sina", "transport_status": "success", "data_status": "partial",
            "trade_date": "2026-12-25", "coverage_complete": False,
            "diagnostic_turnover_trillion": 1.70, "turnover_trillion": None,
            "expected_components": NAMES, "received_components": NAMES[:2], "reason": "missing_bse"}
    tencent = {"source": "tencent", "transport_status": "success", "data_status": "complete",
               "trade_date": "2026-12-25", "coverage_complete": True,
               "diagnostic_turnover_trillion": 1.40, "turnover_trillion": 1.40,
               "expected_components": NAMES, "received_components": NAMES, "reason": None}
    local = {"source": "sqlite_partial", "transport_status": "success", "data_status": "partial",
             "trade_date": "2026-12-25", "coverage_complete": False,
             "diagnostic_turnover_trillion": 1.40, "turnover_trillion": None,
             "expected_components": ["roster"], "received_components": ["rows:2"], "reason": "roster_unknown"}
    monkeypatch.setattr(gate, "_fetch_sina_index_turnover", lambda: sina)
    monkeypatch.setattr(gate, "_fetch_tencent_index_turnover", lambda: tencent)
    monkeypatch.setattr(gate, "_read_local_sqlite_turnover", lambda: (_ for _ in ()).throw(
        AssertionError("complete online snapshot must skip local SQLite")))
    result = gate.evaluate_market_turnover_gate(allow_online=True)
    assert result["source"] == "tencent"
    assert result["production_legacy_source"] == "sina"
    assert result["production_legacy_turnover_trillion"] == 1.70
    assert result["production_decision_source"] == "sina"
    assert result["production_decision_turnover_trillion"] == 1.70
    assert result["verified_source"] == "tencent"
    assert result["verified_turnover_trillion"] == 1.40
    assert result["gate_decision_basis"] == "legacy_compatibility_source_differs_from_verified"
    assert result["decision_comparison_text"] == "生产决策来源 sina：1.7 万亿 ≥ 1.50 万亿"
    assert result["allow_buy_recommendation"] is True
    assert result["is_depressed"] is False
    assert "来源不同" in result["summary"]
    assert result["formal_shadow"] == {
        "threshold_trillion": 1.50, "status": "fail", "allow_buy_recommendation": False,
    }
    assert [item["source"] for item in result["source_attempts"]] == ["sina", "tencent"]


def test_decision_comparison_keeps_1499_precision_and_skips_disabled_or_unknown(monkeypatch):
    monkeypatch.setattr(gate, "load_gate_config", lambda: {
        "enabled": True, "threshold_trillion": 1.5, "updated_at": None,
    })
    complete = {"source": "sina", "transport_status": "success", "data_status": "complete",
                "trade_date": "2026-12-25", "coverage_complete": True,
                "diagnostic_turnover_trillion": 1.499, "turnover_trillion": 1.499,
                "expected_components": NAMES, "received_components": NAMES, "reason": None}
    monkeypatch.setattr(gate, "_fetch_sina_index_turnover", lambda: complete)
    monkeypatch.setattr(gate, "_fetch_tencent_index_turnover", lambda: complete)
    monkeypatch.setattr(gate, "_read_local_sqlite_turnover", lambda: complete)
    result = gate.evaluate_market_turnover_gate(allow_online=True)
    assert result["is_depressed"] is True
    assert result["decision_comparison_text"] == "生产决策来源 sina：1.499 万亿 < 1.50 万亿"

    monkeypatch.setattr(gate, "load_gate_config", lambda: {
        "enabled": False, "threshold_trillion": 1.5, "updated_at": None,
    })
    disabled = gate.evaluate_market_turnover_gate(allow_online=True)
    assert disabled["decision_comparison_text"] == "闸门关闭（未作阈值比较）"

    monkeypatch.setattr(gate, "load_gate_config", lambda: {
        "enabled": True, "threshold_trillion": 1.5, "updated_at": None,
    })
    empty = {"source": "none", "transport_status": "failed", "data_status": "unavailable",
             "trade_date": None, "coverage_complete": False, "diagnostic_turnover_trillion": None,
             "turnover_trillion": None, "expected_components": NAMES, "received_components": [],
             "reason": "no_data"}
    monkeypatch.setattr(gate, "_fetch_sina_index_turnover", lambda: empty)
    monkeypatch.setattr(gate, "_fetch_tencent_index_turnover", lambda: empty)
    monkeypatch.setattr(gate, "_read_local_sqlite_turnover", lambda: empty)
    unknown = gate.evaluate_market_turnover_gate(allow_online=True)
    assert unknown["decision_comparison_text"] == "生产兼容决策输入未知（未作阈值比较）"


def test_turnover_ui_consumes_server_comparison_and_only_labels_explicit_verified_source():
    from pathlib import Path

    page = Path(__file__).resolve().parents[1] / "webui" / "templates" / "stock_analysis_home.html"
    text = page.read_text(encoding="utf-8")
    assert "turnoverGate?.decision_comparison_text" in text
    assert "g.decision_comparison_text" in text
    assert "g.verified_source\n                    ?" in text
    assert "g.is_depressed ? '<' : '≥'" not in text
    assert "今日有 ${todayCount} 项功能记录到手动或定时触发，详情见各项；触发不代表任务成功。" in text
    assert "今日暂无手动或定时触发记录。" in text


def test_incomplete_gate_success_false_still_uses_legacy_decision_and_downstream_ignores_success(monkeypatch):
    from analysis import forecast_track_service

    monkeypatch.setattr(gate, "load_gate_config", lambda: {
        "enabled": True, "threshold_trillion": 1.5, "updated_at": None,
    })
    partial = {"source": "sina", "transport_status": "success", "data_status": "partial",
               "trade_date": "2026-12-25", "coverage_complete": False,
               "diagnostic_turnover_trillion": 1.40, "turnover_trillion": None,
               "expected_components": NAMES, "received_components": NAMES[:2], "reason": "missing_bse"}
    monkeypatch.setattr(gate, "_fetch_sina_index_turnover", lambda: partial)
    monkeypatch.setattr(gate, "_fetch_tencent_index_turnover", lambda: {
        **partial, "source": "tencent", "diagnostic_turnover_trillion": None,
    })
    monkeypatch.setattr(gate, "_read_local_sqlite_turnover", lambda: partial)
    result = gate.evaluate_market_turnover_gate(allow_online=True)
    assert result["success"] is False
    assert result["is_depressed"] is True
    assert result["allow_buy_recommendation"] is False
    assert result["production_decision_source"] == "sina"
    assert result["production_decision_turnover_trillion"] == 1.40

    class EmptyConnection:
        def execute(self, _query):
            raise RuntimeError("optional research context table unavailable")

    gate_result = {"enabled": True, "success": True, "is_depressed": True,
                   "turnover_trillion": None, "production_decision_turnover_trillion": 1.40}
    monkeypatch.setattr(gate, "evaluate_market_turnover_gate", lambda **_kwargs: dict(gate_result))
    downstream_with_success = forecast_track_service._load_research_context(
        EmptyConnection(), "600000", "2026-12-25")
    gate_result["success"] = False
    downstream_without_success = forecast_track_service._load_research_context(
        EmptyConnection(), "600000", "2026-12-25")
    assert downstream_with_success == downstream_without_success
    assert downstream_with_success["market_depressed"] is True


def test_all_sources_unavailable_remains_production_compatibility_fail_open_but_unknown(monkeypatch):
    monkeypatch.setattr(gate, "load_gate_config", lambda: {
        "enabled": True, "threshold_trillion": 1.5, "updated_at": None,
    })
    empty = {"source": "none", "transport_status": "failed", "data_status": "unavailable",
             "trade_date": None, "coverage_complete": False, "diagnostic_turnover_trillion": None,
             "turnover_trillion": None, "expected_components": NAMES, "received_components": [],
             "reason": "connection_error"}
    monkeypatch.setattr(gate, "_fetch_sina_index_turnover", lambda: empty)
    monkeypatch.setattr(gate, "_fetch_tencent_index_turnover", lambda: empty)
    monkeypatch.setattr(gate, "_read_local_sqlite_turnover", lambda: empty)
    result = gate.evaluate_market_turnover_gate(allow_online=True)
    assert result["success"] is False
    assert result["data_status"] == "unavailable"
    assert result["formal_shadow"]["status"] == "unknown"
    # Preserve production fail-open behavior until a separately authorized
    # admission-rule change; data quality is still explicitly not ready.
    assert result["allow_buy_recommendation"] is True


@pytest.mark.parametrize("reported_success,data_status", [(True, "partial"), (False, "partial"), (False, "unverified")])
def test_watchdog_never_marks_noncomplete_turnover_source_healthy(monkeypatch, reported_success, data_status):
    from analysis import research_health_watchdog

    monkeypatch.setattr(gate, "evaluate_market_turnover_gate", lambda **_kwargs: {
        "success": reported_success, "data_status": data_status, "transport_status": "success",
        "coverage_complete": False, "turnover_trillion": None, "diagnostic_turnover_trillion": 1.8,
        "production_legacy_turnover_trillion": 1.8, "production_legacy_source": "sqlite_market_daily(2只)",
        "trade_date": "2026-12-25", "source": "sqlite_market_daily(2只)",
        "expected_components": ["verified_full_market_roster"], "received_components": [], "observed_rows": 2,
        "integrity_reason": "same_day_full_market_roster_not_proven", "source_attempts": [{"data_status": data_status}],
        "formal_shadow": {"status": "unknown"}, "gate_decision_basis": "legacy_compatibility_partial_or_unknown",
        "threshold_trillion": 1.5, "is_depressed": False, "regime": "市场活跃期",
    })
    result = research_health_watchdog._check_turnover_gate({})
    assert result["status"] == "warn"
    assert result["details"]["data_status"] == data_status
    assert result["details"]["source"] == "sqlite_market_daily(2只)"
    assert result["details"]["coverage_complete"] is False
    assert result["details"]["received_components"] == []
    assert result["details"]["observed_rows"] == 2
    assert result["details"]["integrity_reason"] == "same_day_full_market_roster_not_proven"
    assert result["details"]["decision_comparison_text"] is None
    assert result["details"]["source_attempts"] == [{"data_status": data_status}]
    assert result["details"]["production_legacy_turnover_trillion"] == 1.8
    assert result["details"]["formal_shadow"] == {"status": "unknown"}
    assert "生产准入仍按历史兼容规则运行" in result["summary"]


@pytest.mark.parametrize("amount,status,allowed", [
    (1.49, "fail", False), (1.50, "pass", True), (1.51, "pass", True),
])
def test_formal_shadow_uses_frozen_150t_independent_of_ui_threshold(monkeypatch, amount, status, allowed):
    complete = {"source": "verified-test-contract", "transport_status": "success", "data_status": "complete",
                "trade_date": "2026-12-25", "coverage_complete": True,
                "diagnostic_turnover_trillion": amount, "turnover_trillion": amount,
                "expected_components": NAMES, "received_components": NAMES, "reason": None}
    monkeypatch.setattr(gate, "load_gate_config", lambda: {
        "enabled": True, "threshold_trillion": 2.0, "updated_at": None,
    })
    monkeypatch.setattr(gate, "_fetch_sina_index_turnover", lambda: complete)
    monkeypatch.setattr(gate, "_fetch_tencent_index_turnover", lambda: complete)
    monkeypatch.setattr(gate, "_read_local_sqlite_turnover", lambda: complete)
    result = gate.evaluate_market_turnover_gate(allow_online=True)
    assert result["formal_shadow"]["threshold_trillion"] == 1.50
    assert result["formal_shadow"]["status"] == status
    assert result["formal_shadow"]["allow_buy_recommendation"] is allowed
    assert result["threshold_trillion"] == 2.0
    assert result["is_depressed"] is True

