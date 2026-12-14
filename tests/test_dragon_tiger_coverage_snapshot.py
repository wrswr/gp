from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from analysis.panel.features import extract_features
from analysis.panel.indicators import build_indicators
from analysis.stock_analysis_suite import StockAnalysisSuite
from data_store import dragon_tiger_coverage_repo


def _verified_empty_result():
    return {
        "data_status": "verified_empty",
        "has_records": False,
        "records": [],
        "query_start": "2026-11-20",
        "query_end": "2026-12-04",
        "retrieved_at": "2026-12-06T16:30:00+08:00",
        "provider_status": [
            {"source_id": "eastmoney_lhb", "status": "empty",
             "metadata": {"query_complete": True, "provider_rows": 952}},
            {"source_id": "sina_lhb", "status": "error",
             "metadata": {"query_complete": False, "failed_sessions": {"2026-12-04": "TimeoutError"}}},
        ],
    }


def test_coverage_repo_distinguishes_verified_empty_from_failed_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "coverage.sqlite"))
    saved = dragon_tiger_coverage_repo.save_query_result("600460", _verified_empty_result())
    assert saved["status"] == "verified_empty"
    assert saved["source_ids"] == ["eastmoney_lhb"]

    loaded = dragon_tiger_coverage_repo.get_for_review_day("600460", "2026-12-04")
    assert loaded["status"] == "verified_empty"
    assert loaded["query_complete"] == 1
    assert loaded["provider_status"][1]["status"] == "error"

    failed = _verified_empty_result()
    failed["data_status"] = "unavailable"
    failed["provider_status"] = [{"source_id": "sina_lhb", "status": "error",
                                   "metadata": {"query_complete": False}}]
    failed["query_end"] = "2026-12-03"
    rejected = dragon_tiger_coverage_repo.save_query_result("600460", failed)
    assert rejected["status"] == "unavailable"
    loaded_failure = dragon_tiger_coverage_repo.get_for_review_day("600460", "2026-12-03")
    assert loaded_failure["status"] == "unavailable"
    assert loaded_failure["query_complete"] == 0


def test_stock_suite_uses_local_verified_empty_coverage(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "coverage.sqlite"))
    dragon_tiger_coverage_repo.save_query_result("600460", _verified_empty_result())

    class EmptyProvider:
        def get(self, code, allow_fetch=False):
            return SimpleNamespace(data_status="unavailable", last_updated=None,
                                   reason="本地快照暂无龙虎榜记录", data=None)

    suite = StockAnalysisSuite.__new__(StockAnalysisSuite)
    suite._inst_providers = {"lhb": EmptyProvider()}
    suite._auto_fetch = False
    suite._expected_latest_trading_day = lambda: date(2026, 12, 4)

    section = suite._collect_main_force_deep("600460")
    assert section["dragon_tiger"]["data_status"] == "verified_empty"
    assert section["dragon_tiger"]["source_ids"] == ["eastmoney_lhb"]
    assert "完整窗口已由适配器核验未上榜" in section["reason"]


def test_panel_shows_verified_empty_lhb_without_fabricated_seat_values():
    sections = {"main_force_deep": {"dragon_tiger": {
        "data_status": "verified_empty", "has_records": False,
        "source_ids": ["eastmoney_lhb"], "query_start": "2026-11-20",
        "query_end": "2026-12-04", "provider_status": _verified_empty_result()["provider_status"],
    }}}
    features = extract_features({}, sections)
    indicator = next(item for item in build_indicators(features) if item["key"] == "lhb_seat")
    assert indicator["data_status"] == "verified_empty"
    assert "完整榜单确认未上榜" in indicator["value_text"]
    assert features["quant_seat_appearances"] is None
    assert features["lhb_net_inst_buy"] is None
