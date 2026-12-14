from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from data_store.data_acquisition_adapter import _canonical_capital_flow_record
from data_store.schema import migrate


def _canonical_row(day="2026-12-08", *, main=294440921.0, super_large=279051380.0,
                   large=15389541.0, medium=-104297268.0, small=-190143651.0,
                   captured_at=None):
    raw = {
        "date": day,
        "code": "600460",
        "name": "士兰微",
        "net_amount": main,
        "super_large_net": super_large,
        "large_net": large,
        "medium_net": medium,
        "small_net": small,
    }
    return {
        "source_id": "eastmoney_efinance",
        "ts_code": "600460.SH",
        "trade_date": day,
        "name": "士兰微",
        "net_amount_cny": main,
        "super_large_net_cny": super_large,
        "large_net_cny": large,
        "medium_net_cny": medium,
        "small_net_cny": small,
        "method": "eastmoney_main_order_net",
        "flow_basis": "provider_order_size_net_proxy",
        "source_url": "https://data.eastmoney.com/zjlx/600460.html",
        "captured_at": captured_at or datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "provider_published_at": None,
        "raw_record": raw,
    }


def test_canonical_flow_keeps_cny_bucket_semantics():
    row = _canonical_capital_flow_record(_canonical_row())
    assert row["flow_metric"] == "provider_order_size_net_proxy"
    assert row["net_flow_amount_cny"] == pytest.approx(294440921.0)
    assert row["buy_super_large_net_cny"] == pytest.approx(279051380.0)
    assert row["buy_large_net_cny"] == pytest.approx(15389541.0)
    assert row["buy_medium_net_cny"] == pytest.approx(-104297268.0)
    assert row["buy_small_net_cny"] == pytest.approx(-190143651.0)


def test_order_size_archive_is_append_only_and_source_consistent(tmp_path, monkeypatch):
    from data_store import external_moneyflow_repo as repo
    from data_store import stock_universe
    from data_store import source_rights_gate

    conn = sqlite3.connect(str(tmp_path / "moneyflow.sqlite"), isolation_level=None)
    migrate(conn)
    monkeypatch.setattr(repo, "get_conn", lambda: conn)

    @contextmanager
    def readonly():
        yield conn

    monkeypatch.setattr(repo, "readonly_conn", readonly)
    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    canonical = _canonical_capital_flow_record(_canonical_row(
        captured_at=(now - timedelta(minutes=2)).isoformat(timespec="seconds"),
    ))
    first = repo.append_efinance_observations([canonical])
    repeated = repo.append_efinance_observations([canonical])
    revised = _canonical_capital_flow_record(_canonical_row(
        super_large=279051379.0, large=15389542.0,
        captured_at=(now - timedelta(minutes=1)).isoformat(timespec="seconds"),
    ))
    revised_outcome = repo.append_efinance_observations([revised])

    assert first["order_size"]["inserted"] == 1
    assert repeated["order_size"]["identical_existing"] == 1
    assert revised_outcome["order_size"]["inserted"] == 1
    assert revised_outcome["conflicts"] == []
    assert conn.execute("SELECT COUNT(*) FROM external_moneyflow_observation").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM external_moneyflow_order_size_observation").fetchone()[0] == 2
    observation = repo.get_eastmoney_order_size_observation("600460.SH", "2026-12-08")
    assert observation["data_as_of"] == "2026-12-08"
    assert observation["super_large_net_cny"] == pytest.approx(279051379.0)
    assert observation["formal_usable_for_prediction"] is False
    assert observation["investor_identity_observed"] is False
    quality = json.loads(observation["quality_json"])
    assert quality["status"] == "accepted_provider_order_size_proxy"
    conn.close()


def test_order_size_latest_invalid_hash_does_not_fall_back_to_older_valid(tmp_path, monkeypatch):
    from data_store import external_moneyflow_repo as repo
    from data_store import stock_universe

    conn = sqlite3.connect(str(tmp_path / "moneyflow.sqlite"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    monkeypatch.setattr(repo, "get_conn", lambda: conn)
    monkeypatch.setattr(repo, "sqlite_write_scope", lambda *args, **kwargs: __import__("contextlib").nullcontext())
    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args, **_kwargs: True)
    older = datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(minutes=2)
    newer = datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(minutes=1)
    repo.append_efinance_observations([_canonical_capital_flow_record(_canonical_row(
        captured_at=older.isoformat(timespec="seconds"),
    ))])
    repo.append_efinance_observations([_canonical_capital_flow_record(_canonical_row(
        super_large=279051379.0, large=15389542.0,
        captured_at=newer.isoformat(timespec="seconds"),
    ))])
    conn.execute(
        "UPDATE external_moneyflow_order_size_observation SET raw_row_sha256=? WHERE captured_at=?",
        ("f" * 64, newer.isoformat(timespec="seconds")),
    )
    versions = [dict(row) for row in conn.execute(
        "SELECT * FROM external_moneyflow_order_size_observation ORDER BY captured_at"
    )]

    result = repo.evaluate_eastmoney_order_size_versions(versions, as_of=datetime.now(ZoneInfo("Asia/Shanghai")))

    assert result["history_qualified"] is True
    assert result["latest_usable"] is False
    assert "raw_row_hash_mismatch" in result["latest_reason_codes"]
    conn.close()


def test_same_capture_time_different_bucket_versions_are_ambiguous(tmp_path, monkeypatch):
    from data_store import external_moneyflow_repo as repo
    from data_store import stock_universe

    conn = sqlite3.connect(str(tmp_path / "moneyflow.sqlite"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    monkeypatch.setattr(repo, "get_conn", lambda: conn)
    monkeypatch.setattr(repo, "sqlite_write_scope", lambda *args, **kwargs: __import__("contextlib").nullcontext())
    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args, **_kwargs: True)
    captured = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    repo.append_efinance_observations([_canonical_capital_flow_record(_canonical_row(
        captured_at=captured,
    ))])
    repo.append_efinance_observations([_canonical_capital_flow_record(_canonical_row(
        super_large=279051379.0, large=15389542.0, captured_at=captured,
    ))])
    versions = [dict(row) for row in conn.execute(
        "SELECT * FROM external_moneyflow_order_size_observation"
    )]

    result = repo.evaluate_eastmoney_order_size_versions(versions, as_of=datetime.now(ZoneInfo("Asia/Shanghai")))

    assert result["history_qualified"] is True
    assert result["latest_usable"] is False
    assert result["latest_capture_ambiguous"] is True
    assert result["latest_reason_codes"] == ["latest_capture_timestamp_ambiguous"]
    conn.close()


def test_five_day_flow_keeps_daily_rows_but_suppresses_mixed_method_total(tmp_path, monkeypatch):
    from data_store import external_moneyflow_repo as repo
    from data_store import official_calendar, source_rights_gate, stock_universe

    conn = sqlite3.connect(str(tmp_path / "moneyflow.sqlite"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    monkeypatch.setattr(repo, "get_conn", lambda: conn)

    @contextmanager
    def readonly():
        yield conn

    monkeypatch.setattr(repo, "readonly_conn", readonly)
    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(source_rights_gate, "require_source_rights", lambda *_args, **_kwargs: None)
    days = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
    monkeypatch.setattr(official_calendar, "calendar_rows", lambda *_args: (
        [(day.replace("-", ""), 1) for day in days], {"version": "test"},
    ))
    captured = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    rows = []
    for day in days[:-1]:
        row = _canonical_row(day, main=-10_000_000.0, super_large=None,
                             large=None, medium=None, small=None, captured_at=captured)
        row["method"] = row["flow_basis"] = "eastmoney_main_order_net"
        rows.append(_canonical_capital_flow_record(row))
    final = _canonical_row(days[-1], captured_at=captured)
    final["method"] = final["flow_basis"] = "provider_order_size_net_proxy"
    rows.append(_canonical_capital_flow_record(final))
    repo.append_efinance_observations(rows)

    result = repo.get_eastmoney_current_review_window("600460.SH", days[-1], days=5)

    assert result["data_status"] == "partial"
    assert result["value"] is None
    assert result["reason_codes"] == ["moneyflow_method_changed_aggregate_suppressed"]
    assert [row["trade_date"] for row in result["daily_records"]] == days
    assert len(result["method_variants"]) == 2
    assert result["formal_usable_for_prediction"] is False
    conn.close()


def test_missing_bucket_is_not_zero_filled(tmp_path, monkeypatch):
    from data_store import external_moneyflow_repo as repo
    from data_store import stock_universe

    conn = sqlite3.connect(str(tmp_path / "moneyflow.sqlite"), isolation_level=None)
    migrate(conn)
    monkeypatch.setattr(repo, "get_conn", lambda: conn)
    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args, **_kwargs: True)
    row = _canonical_capital_flow_record(_canonical_row(super_large=None))
    outcome = repo.append_efinance_order_size_observations([row])
    assert outcome["inserted"] == 0
    assert outcome["rejected"] == 1
    assert conn.execute("SELECT COUNT(*) FROM external_moneyflow_order_size_observation").fetchone()[0] == 0
    conn.close()


def _pingan_partial(day="2026-12-04"):
    return pd.DataFrame([{
        "trade_date": day, "source": "pingan_terminal", "buy_lg_amount": 15389.541,
        "buy_elg_amount": None, "buy_md_amount": -10429.7268, "buy_sm_amount": -19014.3651,
        "source_url": "file://pingan-export.csv",
    }])


def test_newer_complete_eastmoney_row_replaces_older_pingan_partial(monkeypatch):
    from analysis.advanced_analysis import CapitalFlowAnalyzer

    analyzer = CapitalFlowAnalyzer()
    monkeypatch.setattr(analyzer, "_fetch_db_moneyflow", lambda *args, **kwargs: _pingan_partial())
    monkeypatch.setattr(analyzer, "_fetch_tushare_moneyflow", lambda *args, **kwargs: None)
    monkeypatch.setattr(analyzer, "_fetch_eastmoney_capital_flow", lambda *args, **kwargs: {
        "main_net_inflow": 294440921.0, "super_large_net": 279051380.0,
        "large_net": 15389541.0, "medium_net": -104297268.0, "small_net": -190143651.0,
        "data_as_of": "2026-12-08", "data_source": "eastmoney_efinance",
        "order_size_basis": "provider_order_size_net_proxy", "available": True,
    })
    result = analyzer._analyze_order_sizes("600460", pd.DataFrame(), as_of="2026-12-08")
    assert result["data_source"] == "eastmoney_efinance"
    assert result["data_as_of"] == "2026-12-08"
    assert result["super_large_net"] == pytest.approx(279051380.0)


def test_newer_pingan_partial_is_not_filled_from_older_eastmoney(monkeypatch):
    from analysis.advanced_analysis import CapitalFlowAnalyzer
    import data_store.market_data_service as market_data_service

    analyzer = CapitalFlowAnalyzer()
    monkeypatch.setattr(analyzer, "_fetch_db_moneyflow", lambda *args, **kwargs: _pingan_partial("2026-12-08"))
    monkeypatch.setattr(analyzer, "_fetch_tushare_moneyflow", lambda *args, **kwargs: None)
    monkeypatch.setattr(analyzer, "_fetch_eastmoney_capital_flow", lambda *args, **kwargs: {
        "main_net_inflow": 100.0, "super_large_net": 75.0, "large_net": 25.0,
        "medium_net": -50.0, "small_net": -50.0, "data_as_of": "2026-12-04",
        "data_source": "eastmoney_efinance", "available": True,
    })
    monkeypatch.setattr(market_data_service, "acquire_dataset", lambda *args, **kwargs: {"records": []})
    result = analyzer._analyze_order_sizes("600460", pd.DataFrame(), as_of="2026-12-08")
    assert result["data_source"] == "pingan_terminal"
    assert result["data_as_of"] == "2026-12-08"
    assert result["super_large_net"] is None
    assert result["large_net"] == pytest.approx(153895410.0)


def test_eastmoney_adapter_canonicalizes_four_provider_buckets(monkeypatch):
    from data_store import eastmoney_flow_history_adapter as adapter_module
    from data_store import stock_universe

    monkeypatch.setattr(stock_universe, "is_current_stock_universe_member", lambda *_args, **_kwargs: True)
    # The adapter resolves the fetch function lazily from efinance_fallback.
    import data_store.efinance_fallback as fallback

    monkeypatch.setattr(fallback, "fetch_efinance_moneyflow_history", lambda *_args, **_kwargs: pd.DataFrame([{
        "date": "2026-12-08", "code": "600460", "name": "士兰微",
        "net_amount": 294440921.0, "super_large_net": 279051380.0,
        "large_net": 15389541.0, "medium_net": -104297268.0,
        "small_net": -190143651.0, "pct_change": 10.02, "close": 24.49,
    }]))
    batch = adapter_module.EastmoneyFlowHistoryAdapter().acquire(
        "capital_flow", {"code": "600460", "trade_date": "2026-12-08"}
    )
    assert batch.status == "ready"
    row = _canonical_capital_flow_record(batch.records[0])
    assert row["buy_super_large_net_cny"] == pytest.approx(279051380.0)
    assert row["buy_large_net_cny"] == pytest.approx(15389541.0)
    assert row["flow_basis"] == "provider_order_size_net_proxy"


def test_capital_flow_signals_do_not_claim_investor_identity(monkeypatch):
    from analysis.advanced_analysis import CapitalFlowAnalyzer

    analyzer = CapitalFlowAnalyzer()
    monkeypatch.setattr(analyzer, "_review_as_of_date", lambda _data: "2026-12-08")
    monkeypatch.setattr(analyzer, "_analyze_order_sizes", lambda *_args, **_kwargs: {
        "available": True,
        "main_net_inflow": 294440921.0,
        "main_flow_basis": "eastmoney_main_order_net",
        "order_size_basis": "provider_order_size_net_proxy",
        "main_turnover": 100.0,
        "retail_turnover": 20.0,
        "data_source": "eastmoney_efinance",
        "data_as_of": "2026-12-08",
    })
    monkeypatch.setattr(analyzer, "_analyze_main_force_continuity", lambda *_args, **_kwargs: {
        "available": True, "consecutive_inflow_days": 5, "consecutive_outflow_days": 0,
    })

    result = analyzer.analyze("600460", pd.DataFrame(index=range(5)))
    joined = " ".join(result["signals"])
    assert "订单规模分类资金流代理大幅净流入2.94亿" in joined
    assert "连续5日订单规模分类资金流代理净流入" in joined
    assert "大/超大单分类成交额代理占比偏高(83%)" in joined
    assert "主力" not in joined
    assert "散户" not in joined
