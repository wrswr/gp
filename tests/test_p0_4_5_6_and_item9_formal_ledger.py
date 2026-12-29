"""Acceptance tests for Phase-3: P0-4, P0-5, P0-6, and Item 9 in formal_validation_ledger.py."""
from __future__ import annotations

import unittest

from analysis.formal_validation_ledger import (
    FORMAL_SPEC,
    _validate_candidate,
    evaluate_formal_decision_metrics,
    summarize_equal_weight_benchmarks_v2,
    validate_rules_snapshot_template,
)


def _valid_scored_candidate(code: str = "000538", **overrides) -> dict:
    base = {
        "code": code,
        "candidate_state": "scored",
        "raw_score": 78.5,
        "evidence_refs": {
            "identity_ref": "id-1",
            "identity_sha256": "a" * 64,
            "qfq_snapshot_ref": "qfq-1",
            "qfq_payload_sha256": "b" * 64,
            "input_batch_id": "batch-1",
            "input_received_at": "2026-12-28T16:00:00+08:00",
            "adjustment_contract_id": "qfq-v1",
            "adjustment_anchor_date": "2026-12-28",
            "input_payload_sha256": "c" * 64,
            "anchor_bar_ref": "bar-1",
        },
        "risk_reasons": [],
        "pre_gate_status": "pass",
        "pre_gate_source": "formal",
        "post_gate_status": "pass",
        "post_gate_amount_trillion": 1.65,
        "post_gate_source": "tushare_index_daily",
        "post_gate_trade_date": "2026-12-28",
        "post_gate_payload_sha256": "d" * 64,
        "market_gate_status": "pass",
        "admission_status": "pass",
    }
    base.update(overrides)
    return base


class TestP0Phase3(unittest.TestCase):
    def test_p0_4_unscored_cannot_pass_and_market_gate_admission_derivation(self):
        # Unscored candidate attempting post_gate_status="pass" MUST be rejected
        bad_unscored = _valid_scored_candidate(candidate_state="missing_input", risk_reasons=["missing_qfq"])
        _, blockers = _validate_candidate(bad_unscored)
        self.assertIn("unscored_candidate_cannot_pass_post_gate", blockers)

        # Conflicting post_gate_status vs market_gate ^ admission MUST be rejected
        bad_conflict = _valid_scored_candidate(market_gate_status="pass", admission_status="fail", post_gate_status="pass")
        _, blockers2 = _validate_candidate(bad_conflict)
        self.assertIn("post_gate_conflicts_with_market_gate_and_admission", blockers2)

        # Consistent scored pass -> 0 blockers
        good = _valid_scored_candidate()
        row, blockers3 = _validate_candidate(good)
        self.assertEqual(blockers3, [])
        self.assertIsNotNone(row)

    def test_p0_5_decision_metrics_thresholds_bootstrap_ci_and_rejected_groups(self):
        self.assertEqual(
            FORMAL_SPEC["primary_excess_definition"],
            "net_return_30bps_minus_equal_weight_gross_benchmark",
        )
        # 50 signal days x 2 trades = 100 filled trades with +0.80% excess each -> PASS
        trades = [
            {
                "signal_date": f"2027-01-{(i % 25) + 1:02d}" if i < 25 else f"2027-02-{(i % 25) + 1:02d}",
                "primary_net_minus_gross_benchmark_30bps": 0.008,
                "net_return_30bps": 0.010,
            }
            for i in range(50)
            for _ in range(2)
        ]
        rejected = [
            {"group": "pre_gate_passed_post_rejected", "primary_net_minus_gross_benchmark_30bps": -0.005},
            {"group": "admission_rejected", "primary_net_minus_gross_benchmark_30bps": -0.012},
        ]
        res = evaluate_formal_decision_metrics(
            trades=trades,
            rejected_group_trades=rejected,
            mine_audit_count=100,
            mine_miss_count=1,
            not_filled_count=10,
            bootstrap_resamples=200,
        )
        self.assertEqual(res["decision"], "pass")
        self.assertAlmostEqual(res["mean_trade_excess"], 0.008)
        self.assertGreater(res["excess_bootstrap_ci_95"]["low"], 0.0)
        self.assertEqual(res["criteria_checks"]["mean_trade_excess_at_least_0_40_pct"]["status"], "met")
        self.assertEqual(res["criteria_checks"]["max_drawdown_at_most_8_pct"]["status"], "met")
        self.assertEqual(res["criteria_checks"]["mine_miss_rate_at_most_2_pct"]["status"], "met")
        self.assertEqual(res["criteria_checks"]["not_filled_rate_at_most_25_percent"]["status"], "met")
        self.assertEqual(res["rejected_group_comparison"]["pre_gate_passed_post_rejected"]["count"], 1)
        self.assertAlmostEqual(res["rejected_group_comparison"]["admission_rejected"]["mean_excess"], -0.012)

        # Insufficient sample size -> MUST be "unproven", never "pass"
        small = evaluate_formal_decision_metrics(
            trades=trades[:10], mine_audit_count=10, mine_miss_count=0, not_filled_count=0,
        )
        self.assertEqual(small["decision"], "unproven")

    def test_p0_6_rules_snapshot_fixed_template(self):
        missing = validate_rules_snapshot_template({"weights": {"a": 1}})
        self.assertIn("rules_snapshot_missing:gate_config", missing)
        self.assertIn("rules_snapshot_missing:thresholds", missing)
        self.assertIn("rules_snapshot_missing:eligible_pool_rule", missing)
        ok = validate_rules_snapshot_template({
            "gate_config": {"threshold": 1.5},
            "weights": {"pv": 1.0},
            "thresholds": {"admit": 70},
            "eligible_pool_rule": "mainboard_non_st",
        })
        self.assertEqual(ok, [])

    def test_item9_benchmark_disclosed_exclusion_and_limit_up_symmetry(self):
        res = summarize_equal_weight_benchmarks_v2(
            frozen_codes=["000538", "600699", "601800", "002269"],
            primary_member_returns={"000538": 0.02, "600699": 0.04, "601800": 0.10},
            secondary_csi_return=0.01,
            secondary_source_ref="tushare_index_daily:000985.CSI",
            secondary_payload_sha256="e" * 64,
            strategy_gross_return=0.05,
            limit_up_unfillable_members={"601800"},
            excluded_member_reasons={"002269": "suspended"},
            min_coverage_ratio=0.50,
        )
        # 601800 excluded symmetrically (limit-up unfillable), 002269 excluded (missing/suspended)
        # Remaining 2 members: (0.02 + 0.04) / 2 = 0.03
        self.assertEqual(res["primary_status"], "available")
        self.assertEqual(res["primary_included_member_count"], 2)
        self.assertEqual(res["primary_excluded_member_count"], 2)
        self.assertAlmostEqual(res["primary_return"], 0.03)
        # Primary excess = net (0.05 - 0.003 = 0.047) - gross benchmark (0.03) = 0.017
        self.assertAlmostEqual(res["primary_net_minus_gross_benchmark_30bps"], 0.017)
        self.assertEqual(res["secondary_benchmark_contract"]["index_code"], "000985.CSI")


if __name__ == "__main__":
    unittest.main()
