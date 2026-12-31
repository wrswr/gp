"""Integration tests verifying all P0 production wirings & regression fixes."""
import unittest
from unittest.mock import patch


class TestP0WiringAndRegressionFixes(unittest.TestCase):
    def test_1_data_acquisition_adapter_not_short_circuited(self):
        from data_store.data_acquisition_adapter import (
            DataAcquisitionAdapter,
            get_default_acquisition_adapter,
        )
        adapter = get_default_acquisition_adapter()
        self.assertIsInstance(adapter, DataAcquisitionAdapter)
        self.assertTrue(hasattr(adapter, "acquire"))

    def test_2_catalyst_fail_closed_when_strength_missing_or_negated(self):
        from analysis.overnight_catalyst_service import parse_catalyst_payload_for_code

        # Missing strength must fail closed (status="unknown", boost=0.0), NOT default to "中" (1.5%)
        res_missing = parse_catalyst_payload_for_code(
            {"matches": [{"code": "000538", "impact": "利好"}]},
            "000538",
        )
        self.assertEqual(res_missing["status"], "unknown")
        self.assertEqual(res_missing["catalyst_boost"], 0.0)
        self.assertEqual(res_missing["warning"], "catalyst_strength_missing_or_invalid")

        # Negated impact "非利好" must not trigger positive boost
        res_negated = parse_catalyst_payload_for_code(
            {"matches": [{"code": "000538", "impact": "非利好", "strength": "强"}]},
            "000538",
        )
        self.assertEqual(res_negated["catalyst_boost"], 0.0)

    def test_3_registration_blockers_rejects_empty_rules_snapshot(self):
        from analysis.formal_validation_ledger import registration_blockers

        blockers = registration_blockers({"rules_snapshot": {"x": 1}})
        self.assertTrue(any("rules_snapshot_missing" in b for b in blockers), blockers)

    def test_4_summarize_equal_weight_benchmarks_delegates_to_v2(self):
        from analysis.formal_validation_ledger import summarize_equal_weight_benchmarks

        out = summarize_equal_weight_benchmarks(
            frozen_codes=["000538", "600031", "600519", "000001", "601318"],
            primary_member_returns={"000538": 0.02, "600519": 0.01, "000001": 0.03, "601318": 0.02},
            secondary_csi_return=None,
            secondary_source_ref=None,
            secondary_payload_sha256=None,
            strategy_gross_return=0.03,
        )
        self.assertIn("benchmark_v2", out)
        self.assertEqual(out["primary_status"], "available")
        self.assertEqual(out["missing_primary_members"], ["600031"])

    def test_5_turnover_gate_fails_closed_when_missing(self):
        from analysis import market_turnover_gate as mtg

        empty_snap = {
            "source": "unavailable",
            "transport_status": "failed",
            "data_status": "unavailable",
            "unit": "unverified",
            "expected_components": ["SSE", "SZSE"],
            "received_components": [],
            "coverage_complete": False,
        }
        with patch.object(mtg, "load_gate_config", return_value={"enabled": True, "threshold_trillion": 1.50}), \
             patch.object(mtg, "_read_local_sqlite_turnover", return_value=empty_snap):
            res = mtg.evaluate_market_turnover_gate(allow_online=False)
        self.assertFalse(res["allow_buy_recommendation"])
        self.assertTrue(res["is_depressed"])
        self.assertEqual(res["gate_decision_basis"], "fail_closed_missing_value")

    def test_6_step1_direction_decoupled_from_atr_and_step2_catalyst_decoupled(self):
        from analysis.forecast_track_service import compute_composite_3d_forecast

        # Step 1 counterexample: two stocks with identical mild upward structure, ATR ~1% vs ~3%
        # Both must be able to reach the exact same direction based on dimensionless score (not blocked by low ATR)
        def _make_bars(daily_range_pct: float, daily_step: float = 1.003, vol_end: int = 700000):
            bars = []
            price = 10.0
            for i in range(25):
                price = round(price * (0.997 if i < 15 else daily_step), 4)
                bars.append({
                    "date": f"2026-11-{(i % 28) + 1:02d}",
                    "open": price * (1.0 - daily_range_pct * 0.3),
                    "high": price * (1.0 + daily_range_pct * 0.5),
                    "low": price * (1.0 - daily_range_pct * 0.5),
                    "close": price,
                    "volume": 1200000 if i < 20 else vol_end,
                })
            return bars

        low_atr = compute_composite_3d_forecast(
            _make_bars(0.010), code="000538",
            research_ctx={"catalyst_status": "matched", "catalyst_boost": 0.025, "catalyst_headline": "重大利好", "external_status": "missing"},
        )
        # Low-ATR stock (~1%) is no longer mathematically blocked from reaching 偏强
        self.assertEqual(low_atr["direction"], "偏强")
        # Step 2: catalyst is decoupled event layer (in_direction_formula=False)
        self.assertFalse(low_atr["catalyst_event"]["in_direction_formula"])
        self.assertEqual(low_atr["catalyst_event"]["state"], "matched")
        self.assertIn("重大利好", low_atr["summary"])
        # Step 7: missing external must say 未核验, never fill 中性
        self.assertIn("未核验", low_atr["external_environment"]["label"])
        # Step 9: formula_version hash present
        self.assertIn("#", low_atr["formula_version"])

        # Step 2 price-in check: >6% prior-day surge + positive catalyst triggers price_in_warning
        surge_bars = _make_bars(0.020)
        surge_bars[-1]["close"] = round(surge_bars[-2]["close"] * 1.095, 4)
        surge_fc = compute_composite_3d_forecast(
            surge_bars, code="600460",
            research_ctx={"catalyst_status": "matched", "catalyst_boost": 0.025, "catalyst_headline": "利好落地"},
        )
        self.assertIsNotNone(surge_fc["catalyst_event"]["price_in_warning"])
        self.assertIn("price-in", surge_fc["catalyst_event"]["price_in_warning"])

    def test_7_catalyst_strength_short_bars_risk_blocked_and_fail_closed_admission(self):
        from analysis.overnight_catalyst_service import normalize_catalyst_strength, parse_catalyst_payload_for_code
        from analysis.forecast_track_service import compute_composite_3d_forecast
        from webui.services.stock_push_service import assess_review_admission

        # Compound Chinese strength parsing
        self.assertEqual(normalize_catalyst_strength("强"), "强")
        self.assertEqual(normalize_catalyst_strength("中强"), "中")
        self.assertEqual(normalize_catalyst_strength("偏强"), "中")
        self.assertEqual(normalize_catalyst_strength("中性偏弱"), "弱")
        self.assertEqual(normalize_catalyst_strength("偏弱"), "弱")
        self.assertIsNone(normalize_catalyst_strength(""))

        parsed = parse_catalyst_payload_for_code(
            {"matches": [{"code": "600460", "impact": "利好", "strength": "中强", "catalyst": "半导体景气", "logic": "产能满载"}]},
            "600460",
        )
        self.assertEqual(parsed["catalyst_strength"], "中")
        self.assertEqual(parsed["catalyst_headline"], "半导体景气")
        self.assertEqual(parsed["catalyst_logic"], "产能满载")

        # Unmatched code in valid payload -> scanned_none (3-state distinction)
        none_parsed = parse_catalyst_payload_for_code({"matches": []}, "600519")
        self.assertEqual(none_parsed["status"], "scanned_none")

        # <15 bars must return rsi14_wilder=None (no fake 50.0)
        short_bars = [
            {"date": f"2026-12-{i+1:02d}", "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0, "volume": 100000}
            for i in range(10)
        ]
        short_fc = compute_composite_3d_forecast(short_bars, code="600519")
        self.assertIsNone(short_fc["rsi14_wilder"])
        self.assertIn("样本不足", short_fc["summary"])

        # Consecutive limit-down minefield stock -> risk_gate blocked & direction == "高危回避"
        crash_bars = []
        p = 10.0
        for i in range(20):
            if i >= 17:
                p = round(p * 0.90, 4)
            crash_bars.append({"date": f"2026-12-{i+1:02d}", "open": p, "high": p * 1.01, "low": p * 0.99, "close": p, "volume": 500000})
        crash_fc = compute_composite_3d_forecast(crash_bars, code="002269")
        self.assertEqual(crash_fc["risk_gate"]["level"], "blocked")
        self.assertEqual(crash_fc["direction"], "高危回避")

        # Step 3 FAIL-CLOSED: missing mine_sweeper and market_turnover_gate MUST fail checks
        missing_qual = assess_review_admission({"code": "000538", "name": "云南白药"}, review_mode="batch")
        self.assertFalse(missing_qual["eligible"])
        self.assertFalse(missing_qual["checks"]["mine_sweeper"])
        self.assertFalse(missing_qual["checks"]["market_turnover_gate"])

        # Step 3 + Step 4: blocked mine_sweeper + depressed market -> official_verdict.tier == "blocked"
        qual = assess_review_admission(
            {
                "code": "000538",
                "name": "云南白药",
                "forecast_direction": "偏强",
                "mine_sweeper": {"blocked": True, "severity": "blocked", "blocked_reasons": ["立案调查黑名单"]},
                "market_turnover_gate": {"allow_buy": False, "is_depressed": True, "reason": "1.25万亿低于红线"},
            },
            review_mode="batch",
        )
        self.assertFalse(qual["eligible"])
        self.assertFalse(qual["checks"]["mine_sweeper"])
        self.assertFalse(qual["checks"]["market_turnover_gate"])
        self.assertEqual(qual["official_verdict"]["tier"], "blocked")
        self.assertEqual(qual["official_verdict"]["direction_display"], "高危回避")

    def test_8_round21_to_29_fuzz_suspended_nonwatchlist_catalyst_and_atr_band(self):
        import math
        from analysis.forecast_track_service import compute_composite_3d_forecast
        from analysis.overnight_catalyst_service import parse_catalyst_payload_for_code

        # Zero-volume flat suspended stock must NOT be rewarded as 偏强
        flat_bars = [
            {"date": f"2026-11-{(i % 28) + 1:02d}", "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "volume": 0.0}
            for i in range(25)
        ]
        flat_fc = compute_composite_3d_forecast(flat_bars, code="600519")
        self.assertEqual(flat_fc["direction"], "震荡")

        # NaN volume must never produce NaN outputs
        nan_bars = [
            {"date": f"2026-11-{(i % 28) + 1:02d}", "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0, "volume": float("nan")}
            for i in range(25)
        ]
        nan_fc = compute_composite_3d_forecast(nan_bars, code="600519")
        self.assertTrue(math.isfinite(nan_fc["target_1d"]))
        self.assertLessEqual(nan_fc["support_price"], min(nan_fc["anchor_close"], nan_fc["target_1d"]))
        self.assertGreaterEqual(nan_fc["resistance_price"], max(nan_fc["anchor_close"], nan_fc["target_1d"]))

        # Stock outside scanned_codes must be unverified (never scanned_none)
        unv = parse_catalyst_payload_for_code({"matches": [], "scanned_codes": ["600519", "000538"]}, "600793")
        self.assertEqual(unv["status"], "unverified")

    def test_9_round31_to_38_ohlcv_sanitization_timezone_and_static_hygiene(self):
        import math
        from datetime import timedelta
        from pathlib import Path
        from analysis.forecast_track_service import _cn_now as ft_cn_now, compute_composite_3d_forecast
        from webui.services.market_intelligence import _cn_now as mi_cn_now

        # 1. Explicit Asia/Shanghai (+08:00) timezone awareness
        self.assertEqual(ft_cn_now().utcoffset(), timedelta(hours=8))
        self.assertEqual(mi_cn_now().utcoffset(), timedelta(hours=8))

        # 2. Corrupted OHLCV invariants (zero/neg/nan close, inf high, zero low, inverted H/L)
        base = [{"date": f"2026-11-{i+1:02d}", "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.0, "volume": 100000.0} for i in range(25)]
        corrupted = [
            [dict(b, high=9.0, low=11.0) for b in base],
            [dict(b, close=0.0 if i == 10 else 10.0) for i, b in enumerate(base)],
            [dict(b, close=-5.0 if i == 12 else 10.0) for i, b in enumerate(base)],
            [dict(b, high=float("inf") if i == 24 else 10.5) for i, b in enumerate(base)],
            [dict(b, close=float("nan") if i == 20 else 10.0) for i, b in enumerate(base)],
            [dict(b, low=0.0 if i == 24 else 9.5) for i, b in enumerate(base)],
        ]
        for bars in corrupted:
            fc = compute_composite_3d_forecast(bars, code="000001")
            for k in ("target_1d", "target_2d", "target_3d", "support_price", "resistance_price"):
                self.assertTrue(math.isfinite(fc[k]), f"{k} not finite")
            self.assertLessEqual(fc["resistance_price"], 15.0)
            self.assertGreaterEqual(fc["support_price"], 5.0)

        # 3. Security & dead-code hygiene invariants
        repo = Path(__file__).resolve().parents[1]
        self.assertNotIn("verify=False", (repo / "analysis" / "investor_sentiment.py").read_text(encoding="utf-8"))
        self.assertNotIn('target="_blank" rel="noreferrer"', (repo / "webui" / "templates" / "stock_analysis_home.html").read_text(encoding="utf-8"))
        robyn_src = (repo / "webui" / "robyn_app.py").read_text(encoding="utf-8")
        for retired in ("/api/command-center/overview", "/api/paper/account", "/api/paper/positions", "/api/paper/order\""):
            self.assertNotIn(retired, robyn_src)
        for orphan in ("webui/static/lumo_desktop.css", "webui/services/portfolio_auth.py"):
            self.assertFalse((repo / orphan).exists())

    def test_10_round71_to_79_quant_fuzz_unsorted_dedup_and_fail_closed(self):
        import math
        from analysis.forecast_track_service import compute_composite_3d_forecast
        from analysis.overnight_catalyst_service import parse_catalyst_payload_for_code
        from webui.services.stock_push_service import assess_review_admission

        # 1. Reverse-chronological bars must be sorted ascending -> anchor is latest date
        bars_desc = [
            {"date": f"2026-11-{25 - i:02d}", "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.0 + i * 0.1, "volume": 100000.0}
            for i in range(25)
        ]
        fc_desc = compute_composite_3d_forecast(bars_desc, code="600519")
        self.assertEqual(fc_desc["anchor_date"], "2026-11-25")

        # 2. Duplicate date bars must be deduplicated cleanly
        bars_dup = [{"date": "2026-11-01", "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.0, "volume": 100000.0}] * 25
        fc_dup = compute_composite_3d_forecast(bars_dup, code="600519")
        self.assertTrue(math.isfinite(fc_dup["target_1d"]))
        self.assertEqual(fc_dup["direction"], "震荡")

        # 3. All-NaN bars raise clean ValueError
        with self.assertRaises(ValueError):
            compute_composite_3d_forecast([{"date": "2026-11-01", "close": float("nan")}], code="600519")

        # 4. Corrupt non-dict gates & None item fail-closed without crashing
        self.assertFalse(assess_review_admission(None, review_mode="batch")["eligible"])
        self.assertFalse(assess_review_admission({"code": "600519", "mine_sweeper": "bad", "market_turnover_gate": 123}, review_mode="batch")["eligible"])

        # 5. Malformed catalyst payloads fail-closed without crashing
        for payload in (None, {"matches": "bad", "scanned_codes": ["600519"]}, {"matches": [None, 123], "scanned_codes": ["600519"]}):
            res = parse_catalyst_payload_for_code(payload, "600519")
            self.assertIn("status", res)

    def test_11_round91_to_180_full_hygiene_and_security_gates(self):
        import re
        from datetime import timedelta
        from pathlib import Path
        from data_store.sentiment_repo import _cn_now as sr_cn_now
        from webui.services.background_jobs import _cn_now as bj_cn_now

        # 1. Explicit Asia/Shanghai (+08:00) in swept data_store & webui/services
        self.assertEqual(sr_cn_now().utcoffset(), timedelta(hours=8))
        self.assertEqual(bj_cn_now().utcoffset(), timedelta(hours=8))

        # 2. Zero bare `except:` across analysis/, data_store/, webui/
        repo = Path(__file__).resolve().parents[1]
        bare_hits = []
        for root in ("analysis", "data_store", "webui"):
            for p in (repo / root).rglob("*.py"):
                txt = p.read_text(encoding="utf-8", errors="ignore")
                if re.search(r"^[ \t]*except\s*:\s*$", txt, re.M):
                    bare_hits.append(str(p.relative_to(repo)))
        self.assertEqual(bare_hits, [], f"Bare except found: {bare_hits}")

        # 3. ui_static_audit passes all 36 gates
        from scripts.ui_static_audit import run_audit
        audit = run_audit()
        self.assertTrue(audit["pass"], f"Audit failed: {audit['failed_semantic_checks']}")
        self.assertGreaterEqual(len(audit["semantic_checks"]), 36)

    def test_12_round191_to_370_dead_code_tz_and_ci_gates(self):
        from datetime import timedelta
        from pathlib import Path
        from data_store.schema import _cn_now as schema_cn_now
        from analysis.investor_sentiment import _cn_now as sent_cn_now

        self.assertEqual(schema_cn_now().utcoffset(), timedelta(hours=8))
        self.assertEqual(sent_cn_now().utcoffset(), timedelta(hours=8))

        repo = Path(__file__).resolve().parents[1]
        core_src = (repo / "webui" / "core.py").read_text(encoding="utf-8")
        for dead_fn in ("def resolve_desktop_page(", "def _run_capital_backfill_job(", "def _run_pattern_backtest_job("):
            self.assertNotIn(dead_fn, core_src)
        home_src = (repo / "webui" / "templates" / "stock_analysis_home.html").read_text(encoding="utf-8")
        for dead_js in ("function buildSixDayComparison(", "function batchAnalysisStatusSummary(", "function observeDashboardMarketRefresh("):
            self.assertNotIn(dead_js, home_src)


if __name__ == "__main__":
    unittest.main()
