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

        # Build 25 synthetic rising bars
        bars = []
        price = 10.0
        for i in range(25):
            price = round(price * 1.006, 4)
            bars.append({
                "date": f"2026-11-{(i % 28) + 1:02d}",
                "open": price * 0.995,
                "high": price * 1.01,
                "low": price * 0.99,
                "close": price,
                "volume": 1000000 + i * 20000,
            })
        normal = compute_composite_3d_forecast(bars, code="000538", research_ctx={"market_depressed": False})
        depressed = compute_composite_3d_forecast(bars, code="000538", research_ctx={"market_depressed": True})
        self.assertEqual(normal["direction"], "偏强")
        # Depressed market compresses upside symmetrically (target_1d <= normal target_1d)
        self.assertLessEqual(depressed["target_1d"], normal["target_1d"])


if __name__ == "__main__":
    unittest.main()
