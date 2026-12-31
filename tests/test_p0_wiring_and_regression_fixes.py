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

    def test_6_five_pillar_dedup_ret5_and_symmetric_compression(self):
        from analysis.forecast_track_service import compute_composite_3d_forecast

        # Build 25 synthetic low-vol steady bars + positive catalyst to test symmetric depression compression
        bars = []
        price = 10.0
        for i in range(25):
            # Mild pullback then stabilization (low vol, shrinking volume)
            delta = 0.998 if i < 15 else 1.003
            price = round(price * delta, 4)
            bars.append({
                "date": f"2026-11-{(i % 28) + 1:02d}",
                "open": price * 0.996,
                "high": price * 1.008,
                "low": price * 0.992,
                "close": price,
                "volume": 1200000 if i < 20 else 800000,
            })
        normal = compute_composite_3d_forecast(
            bars, code="000538",
            research_ctx={"market_depressed": False, "catalyst_boost": 0.015, "catalyst_status": "ok", "catalyst_headline": "行业景气回升"},
        )
        depressed = compute_composite_3d_forecast(
            bars, code="000538",
            research_ctx={"market_depressed": True, "catalyst_boost": 0.015, "catalyst_status": "ok", "catalyst_headline": "行业景气回升"},
        )
        self.assertEqual(normal["direction"], "偏强")
        # Depressed market compresses upside symmetrically (target_1d <= normal target_1d)
        self.assertLessEqual(depressed["target_1d"], normal["target_1d"])
        self.assertIn("行业景气回升", normal["summary"])

    def test_7_catalyst_strength_short_bars_risk_blocked_and_admission_gates(self):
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

        # Admission gate hard-wires mine_sweeper & market_turnover_gate (allow_buy=False)
        qual = assess_review_admission(
            {
                "code": "000538",
                "name": "云南白药",
                "mine_sweeper": {"blocked": True, "reason": "立案调查黑名单"},
                "market_turnover_gate": {"allow_buy": False, "is_depressed": True, "reason": "1.25万亿低于红线"},
            },
            review_mode="batch",
        )
        self.assertFalse(qual["eligible"])
        self.assertFalse(qual["checks"]["mine_sweeper"])
        self.assertFalse(qual["checks"]["market_turnover_gate"])


if __name__ == "__main__":
    unittest.main()
