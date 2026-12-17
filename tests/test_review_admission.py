"""Admission tests for the PIT 1-5 day data-driven review contract."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webui.services.stock_push_service import (
    SINGLE_REVIEW_ENTRYPOINT,
    StockPushService,
    _rank_cohort_digest,
    assess_result_row,
    assess_review_admission,
    normalize_security_identity_batch,
    summarize_identity_evidence_cutoff,
    trusted_review_mode_for_job,
)


def candidate(**overrides):
    eligible_codes = ["600460", *[f"600{index:03d}" for index in range(50)]]
    rank = {
        "status": "available", "scope": "same_model_same_anchor_cross_section",
        "pool_id": "sh_sz_mainboard_non_st", "rank_version": "kg-rank-v1",
        "as_of_date": "2026-12-04", "model_snapshot_id": "kg-snapshot-1",
        "security_code": "600460", "eligible_count": len(eligible_codes),
        "effective_count": len(eligible_codes), "eligible_codes": eligible_codes,
        "percentile": 82.0,
    }
    rank["cohort_id"] = _rank_cohort_digest(
        rank["pool_id"], rank["as_of_date"], rank["model_snapshot_id"],
        rank["rank_version"], eligible_codes,
    )
    row = {
        "code": "600460",
        "name": "士兰微",
        "identity_evidence": {
            "ts_code": "600460", "identity_as_of": "2026-12-04",
            "identity_status": "verified_non_st", "is_st": "0",
            "status_source": "tushare", "status_contract_id": "tushare-pro-stock-st-dated-v1",
            "status_evidence_sha256": "a" * 64,
            "status_available_at": "2026-12-04T16:00:00+08:00",
        },
        "market_observation_cutoff_at": "2026-12-04T17:00:00+08:00",
        "candidate_diagnostics": {
            "status": "candidate_only",
            "factor_model_score": {
                "status": "candidate_score_only", "model_snapshot_id": "kg-snapshot-1",
                "direction": "up", "raw_score": 0.42,
            },
            "cross_sectional_rank": rank,
            "validation_status": "validated_oos",
            "promotion_status": "approved",
            "promotion_approval_id": "approval-1",
        },
        "short_term_data_driven": {
            "input_data": {
                "status": "available", "source": "tencent",
                "adjustment_mode": "qfq", "basis_reference_status": "known",
                "basis_reference": "front_adjusted_as_of_2026-12-04",
                "adjustment_anchor_date": "2026-12-04",
                "verified_contract": True, "coverage_status": "complete",
                "bar_count": 486,
            },
            "action_summary": {"code": "favorable", "label": "历史信号偏强·研究观察"},
            "redline_gates": {"blocked": False, "items": [
                {"id": "short_heat_fade", "label": "短线热度", "status": "pass", "evidence_status": "verified", "detail": "已核验"},
                {"id": "liquidity_floor", "label": "流动性", "status": "pass", "evidence_status": "verified", "detail": "已核验"},
                {"id": "unlock_supply", "label": "解禁", "status": "pass", "evidence_status": "verified", "detail": "已核验"},
                {"id": "fundamental_mine", "label": "财务排雷", "status": "pass", "evidence_status": "verified", "detail": "已核验"},
            ]},
            "calibration": {
                "primary_horizon": "5d",
                "5d": {
                    "composite_percentile": 82.0,
                    "data_source": "tencent",
                    "walk_forward_oos": {
                        "validation_status": "walk_forward_pit_verified",
                        "oos_days": 60,
                        "oos_rank_ic": 0.12,
                        "spread_pct": 1.4,
                    },
                },
            },
        },
    }
    row.update(overrides)
    return row


class AdmissionTests(unittest.TestCase):
    def test_all_current_gates_allow_formally_validated_candidate(self):
        result = assess_review_admission(candidate(), review_mode="batch")
        self.assertTrue(result["eligible"])
        self.assertEqual(result["policy_version"], "kg-p0-t4-cross-sectional-admission-v2")
        self.assertTrue(all(result["checks"].values()))

    def test_legacy_scores_filters_coverage_and_evidence_do_not_change_admission(self):
        baseline = assess_review_admission(candidate(), review_mode="batch")
        changed_legacy = candidate(
            score=-999,
            decision_score=None,
            partial_score=100,
            rating="F",
            risk=100,
            coverage="0%",
            total_coverage_pct=0,
            original_filter_passed=False,
            evidence={"items": []},
        )
        changed_legacy["short_term_data_driven"]["action_summary"]["code"] = "risk_observation"
        changed_legacy["short_term_data_driven"]["calibration"]["5d"]["composite_percentile"] = 1.0
        changed = assess_review_admission(changed_legacy, review_mode="batch")
        self.assertEqual(changed["eligible"], baseline["eligible"])
        self.assertEqual(changed["reasons"], baseline["reasons"])

    def test_each_decision_gate_fails_closed(self):
        invalid = [
            {"code": "300001"},
            {"candidate_diagnostics": {}},
            {"short_term_data_driven": {"action_summary": {"code": "risk_observation"},
                "redline_gates": {"blocked": True, "items": [{"label": "停牌", "status": "block"}]}}},
            {"candidate_diagnostics": {"validation_status": "research_only"}},
        ]
        for changed in invalid:
            with self.subTest(changed=changed):
                result = assess_review_admission({**candidate(), **changed}, review_mode="batch")
                self.assertFalse(result["eligible"])
                self.assertTrue(result["reasons"])

    def test_nonfinite_cross_sectional_rank_fails_closed_and_single_requires_cohort_rank(self):
        for percentile in (None, float("nan"), float("inf"), -1, 101):
            with self.subTest(percentile=percentile):
                row = candidate()
                row["candidate_diagnostics"]["cross_sectional_rank"]["percentile"] = percentile
                self.assertFalse(assess_review_admission(row, review_mode="batch")["eligible"])
        # A row cannot grant itself the single-stock exemption.
        single_row = candidate()
        single_row["candidate_diagnostics"].pop("cross_sectional_rank", None)
        single_row["review_mode"] = "single"
        self.assertFalse(assess_review_admission(single_row)["eligible"])
        single_result = assess_review_admission(single_row, review_mode="single")
        self.assertFalse(single_result["checks"]["cross_sectional_rank"])
        self.assertFalse(single_result["eligible"])
        self.assertEqual(single_result["result_role"], "single_review_observation")
        self.assertIn("不进入推荐", single_result["label"])
        # Small-batch (< 20 stocks) with valid percentile above threshold is also allowed
        small_batch_row = candidate()
        small_rank = small_batch_row["candidate_diagnostics"]["cross_sectional_rank"]
        small_rank["eligible_codes"] = small_rank["eligible_codes"][:5]
        small_rank["eligible_count"] = 5
        small_rank["effective_count"] = 5
        small_rank["cohort_id"] = _rank_cohort_digest(
            small_rank["pool_id"], small_rank["as_of_date"], small_rank["model_snapshot_id"],
            small_rank["rank_version"], small_rank["eligible_codes"],
        )
        small_batch_result = assess_review_admission(small_batch_row, review_mode="batch")
        self.assertTrue(small_batch_result["checks"]["cross_sectional_rank"])
        self.assertTrue(small_batch_result["eligible"])

    def test_abstaining_candidate_is_not_promoted(self):
        row = candidate()
        row["candidate_diagnostics"]["factor_model_score"]["direction"] = "abstain"
        result = assess_review_admission(row, review_mode="batch")
        self.assertFalse(result["eligible"])
        self.assertFalse(result["direction_valid"])
        direction_detail = next(x for x in result["check_details"] if x["name"] == "candidate_direction")
        self.assertIn("弃权", direction_detail["reason"])

    def test_down_direction_blocked_from_long_admission(self):
        row = candidate()
        row["candidate_diagnostics"]["factor_model_score"]["direction"] = "down"
        result = assess_review_admission(row, review_mode="batch")
        self.assertTrue(result["direction_valid"])
        self.assertEqual(result["direction_status"], "down")
        self.assertFalse(result["checks"]["candidate_direction"])
        self.assertFalse(result["eligible"])
        direction_detail = next(x for x in result["check_details"] if x["name"] == "candidate_direction")
        self.assertIn("看空", direction_detail["reason"])

    def test_batch_rank_failure_or_missing_fails_closed(self):
        # 1) Explicit failure status in cross_sectional_rank must fail closed
        for bad_status in ("error", "failed", "timeout", "corrupted", "invalid"):
            with self.subTest(bad_status=bad_status):
                row = candidate()
                row["candidate_diagnostics"]["cross_sectional_rank"] = {
                    "status": bad_status,
                    "error": "rank_pipeline_error",
                }
                res = assess_review_admission(row, review_mode="batch")
                self.assertFalse(res["checks"]["cross_sectional_rank"])
                self.assertFalse(res["eligible"])

        # 2) Batch mode with missing rank must fail closed (never silently exempt)
        batch_missing = candidate(review_mode="batch")
        batch_missing["candidate_diagnostics"].pop("cross_sectional_rank", None)
        res_batch = assess_review_admission(batch_missing, review_mode="batch")
        self.assertFalse(res_batch["checks"]["cross_sectional_rank"])
        self.assertFalse(res_batch["eligible"])

        # 3) Explicit single-stock mode still requires a real same-pool rank
        single_ok = candidate(review_mode="single")
        single_ok["candidate_diagnostics"].pop("cross_sectional_rank", None)
        res_single = assess_review_admission(single_ok, review_mode="single")
        self.assertFalse(res_single["checks"]["cross_sectional_rank"])
        self.assertFalse(res_single["eligible"])

    def test_rank_error_flag_overrides_available_status_and_percentile(self):
        for mode in ("single", "batch"):
            with self.subTest(mode=mode):
                row = candidate()
                row["candidate_diagnostics"]["cross_sectional_rank"].update({
                    "status": "available", "percentile": 98.0,
                    "error": "partial_rank_write_failed",
                })
                result = assess_review_admission(row, review_mode=mode)
                self.assertFalse(result["checks"]["cross_sectional_rank"])
                self.assertFalse(result["eligible"])
                rank_detail = next(
                    item for item in result["check_details"]
                    if item["name"] == "cross_sectional_rank"
                )
                self.assertIn("partial_rank_write_failed", rank_detail["reason"])

        normal = candidate()
        result = assess_review_admission(normal, review_mode="batch")
        self.assertTrue(result["checks"]["cross_sectional_rank"])
        self.assertTrue(result["eligible"])

    def test_missing_conflicting_and_forged_review_modes_fail_closed(self):
        no_context = candidate()
        self.assertFalse(assess_review_admission(no_context)["eligible"])

        no_rank = candidate(review_mode="single")
        no_rank["candidate_diagnostics"].pop("cross_sectional_rank", None)
        self.assertFalse(assess_review_admission(no_rank, review_mode="batch")["eligible"])
        conflict = candidate(review_mode="batch")
        self.assertFalse(assess_review_admission(conflict, review_mode="single")["eligible"])

        forged_exemption = candidate(review_mode="single")
        forged_exemption["candidate_diagnostics"]["cross_sectional_rank"] = {
            "status": "single_stock_exempt", "reason": "caller supplied exemption",
        }
        self.assertFalse(assess_review_admission(forged_exemption, review_mode="batch")["eligible"])

    def test_explicit_single_job_context_is_server_owned_and_one_code_only(self):
        self.assertEqual(trusted_review_mode_for_job("batch_analysis", {
            "_admission_entrypoint": SINGLE_REVIEW_ENTRYPOINT,
            "stock_codes": ["600460"], "update_recommendations": True,
        }, job_id="single-job"), "single")
        self.assertEqual(trusted_review_mode_for_job("batch_analysis", {
            "_admission_entrypoint": SINGLE_REVIEW_ENTRYPOINT,
            "stock_codes": ["600460", "600699"], "update_recommendations": True,
        }, job_id="multi-job"), "batch")
        self.assertEqual(trusted_review_mode_for_job("stock_push_scan", {
            "_admission_entrypoint": SINGLE_REVIEW_ENTRYPOINT,
            "stock_codes": ["600460"], "update_recommendations": True,
        }, job_id="push-job"), "batch")
        self.assertEqual(trusted_review_mode_for_job("unknown", {}), "unknown")

    def test_redline_warning_is_visible_but_block_or_missing_state_fails(self):
        warning = candidate()
        warning["short_term_data_driven"]["redline_gates"] = {
            "blocked": False, "items": [
                {"id": "short_heat_fade", "label": "观察项", "status": "warn", "evidence_status": "verified", "detail": "已核验的普通提醒"},
                *candidate()["short_term_data_driven"]["redline_gates"]["items"][1:],
            ],
        }
        self.assertTrue(assess_review_admission(warning, review_mode="batch")["eligible"])

        contradictory = candidate()
        contradictory["short_term_data_driven"]["redline_gates"] = {
            "blocked": False, "items": [{"label": "硬红线", "status": "block"}],
        }
        self.assertFalse(assess_review_admission(contradictory, review_mode="batch")["eligible"])

        missing = candidate()
        missing["short_term_data_driven"].pop("redline_gates")
        self.assertFalse(assess_review_admission(missing, review_mode="batch")["eligible"])

    def test_each_missing_critical_evidence_item_blocks_without_blocking_verified_warn(self):
        required = {"short_heat_fade", "liquidity_floor", "unlock_supply", "fundamental_mine"}
        for missing_id in sorted(required):
            with self.subTest(missing_id=missing_id):
                row = candidate()
                gate = next(item for item in row["short_term_data_driven"]["redline_gates"]["items"]
                            if item["id"] == missing_id)
                gate["evidence_status"] = "missing"
                gate["status"] = "warn"
                result = assess_review_admission(row, review_mode="batch")
                self.assertFalse(result["eligible"])
                self.assertFalse(result["checks"]["redline"])
        row = candidate()
        gate = next(item for item in row["short_term_data_driven"]["redline_gates"]["items"]
                    if item["id"] == "fundamental_mine")
        gate.update({"status": "warn", "evidence_status": "verified", "detail": "有证据的财务风险提醒"})
        self.assertTrue(assess_review_admission(row, review_mode="batch")["eligible"])

    def test_missing_duplicate_and_unknown_required_gate_contracts_fail_closed(self):
        row = candidate()
        row["short_term_data_driven"]["redline_gates"]["items"].pop()
        self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["redline"])
        row = candidate()
        row["short_term_data_driven"]["redline_gates"]["items"].append(
            dict(row["short_term_data_driven"]["redline_gates"]["items"][0])
        )
        self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["redline"])
        row = candidate()
        row["short_term_data_driven"]["redline_gates"]["items"][0]["evidence_status"] = "unknown"
        self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["redline"])
        row = candidate()
        row["short_term_data_driven"]["redline_gates"]["items"].append(
            {"id": "unregistered_gate", "status": "pass", "evidence_status": "verified", "detail": "unknown"}
        )
        self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["redline"])

    def test_target_day_identity_evidence_is_required_and_cutoff_checked(self):
        row = candidate()
        row["identity_evidence"]["identity_as_of"] = "2026-12-03"
        self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["identity_evidence"])
        row = candidate()
        row["identity_evidence"]["identity_as_of"] = "20261204"
        self.assertTrue(assess_review_admission(row, review_mode="batch")["checks"]["identity_evidence"])
        row = candidate()
        row["identity_evidence"]["status_available_at"] = "2026-12-04T18:00:00+08:00"
        self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["identity_evidence"])
        row = candidate()
        row.pop("identity_evidence")
        self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["identity_evidence"])

    def test_identity_is_st_accepts_explicit_non_st_types_and_rejects_ambiguous_values(self):
        for raw_value in (False, 0, "0", "false", " FALSE "):
            with self.subTest(raw_value=raw_value):
                row = candidate()
                row["identity_evidence"]["is_st"] = raw_value
                result = assess_review_admission(row, review_mode="batch")
                self.assertTrue(result["checks"]["identity_evidence"])

        invalid_values = (None, "", "   ", True, 1, "1", "true", "no", 0.0, 2, [])
        for raw_value in invalid_values:
            with self.subTest(raw_value=raw_value):
                row = candidate()
                row["identity_evidence"]["is_st"] = raw_value
                result = assess_review_admission(row, review_mode="batch")
                self.assertFalse(result["checks"]["identity_evidence"])

        missing = candidate()
        missing["identity_evidence"].pop("is_st")
        self.assertFalse(
            assess_review_admission(missing, review_mode="batch")["checks"]["identity_evidence"]
        )

    def test_identity_alias_conflicts_fail_closed(self):
        conflicts = (
            {"identity_status": "verified_non_st", "status": "unknown"},
            {"source_id": "source-a", "status_source": "source-b"},
            {"source_contract_id": "contract-a", "status_contract_id": "contract-b"},
            {"received_at": "2026-12-04T16:00:00+08:00",
             "status_available_at": "2026-12-04T18:00:00+08:00"},
            {"ts_code": "600460.SH", "code": "600699"},
        )
        for conflict in conflicts:
            with self.subTest(conflict=conflict):
                row = candidate()
                row["identity_evidence"].update(conflict)
                self.assertFalse(
                    assess_review_admission(row, review_mode="batch")["checks"]["identity_evidence"]
                )

    def test_identity_source_contract_must_be_registered(self):
        for source, contract in (
            ("unknown_provider", "unknown-contract"),
            ("tushare", "unreviewed-contract"),
        ):
            with self.subTest(source=source, contract=contract):
                row = candidate()
                row["identity_evidence"]["status_source"] = source
                row["identity_evidence"]["status_contract_id"] = contract
                result = assess_review_admission(row, review_mode="batch")
                self.assertFalse(result["checks"]["identity_evidence"])

    def test_identity_batch_counts_only_non_st_records_available_before_freeze(self):
        valid = candidate()["identity_evidence"]
        late = dict(valid, status_available_at="2026-12-04T18:00:00+08:00")
        verified_st = dict(valid, identity_status="verified_st", is_st=True)
        summary = summarize_identity_evidence_cutoff(
            {"600460": valid, "600699": late, "600703": verified_st},
            expected_as_of="2026-12-04",
            cutoff_at="2026-12-04T17:00:00+08:00",
        )
        self.assertEqual(summary["cutoff_checked_record_count"], 3)
        self.assertEqual(summary["accepted_record_count"], 1)
        self.assertEqual(summary["accepted_codes"], ["600460"])
        self.assertEqual(summary["cutoff_rejected_count"], 2)

    def test_identity_adapter_batch_projection_preserves_only_unique_exact_day_evidence(self):
        base = {
            "ts_code": "600460.SH", "identity_as_of": "2026-12-14",
            "is_st": False, "identity_basis": "complete_dated_st_list_complement",
            "source_id": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
            "received_at": "2026-12-14T17:10:00+08:00", "response_sha256": "a" * 64,
        }
        evidence, summary = normalize_security_identity_batch(
            {"status": "ready", "records": [base]},
            requested_codes=["600460"], target_day="20261214",
        )
        self.assertEqual(summary["status"], "ready")
        self.assertEqual(summary["verified_non_st_count"], 1)
        self.assertEqual(evidence["600460"]["identity_status"], "verified_non_st")
        self.assertEqual(evidence["600460"]["status_evidence_sha256"], "a" * 64)

        duplicated, duplicate_summary = normalize_security_identity_batch(
            {"status": "ready", "records": [base, dict(base)]},
            requested_codes=["600460"], target_day="2026-12-14",
        )
        self.assertEqual(duplicated, {})
        self.assertEqual(duplicate_summary["conflict_count"], 1)

        wrong_day = dict(base, identity_as_of="2026-12-13")
        missing, missing_summary = normalize_security_identity_batch(
            {"status": "partial", "records": [wrong_day]},
            requested_codes=["600460", "600699"], target_day="2026-12-14",
        )
        self.assertEqual(missing, {})
        self.assertEqual(missing_summary["missing_count"], 2)

        invalid = dict(base, is_st=None)
        unavailable, invalid_summary = normalize_security_identity_batch(
            {"status": "ready", "records": [invalid]},
            requested_codes=["600460"], target_day="2026-12-14",
        )
        self.assertEqual(unavailable, {})
        self.assertEqual(invalid_summary["invalid_record_count"], 1)

        contradictory = dict(base, identity_status="verified_st")
        rejected, contradiction_summary = normalize_security_identity_batch(
            {"status": "ready", "records": [contradictory]},
            requested_codes=["600460"], target_day="2026-12-14",
        )
        self.assertEqual(rejected, {})
        self.assertEqual(contradiction_summary["contract_valid_record_count"], 0)

        failed_batch, failed_summary = normalize_security_identity_batch(
            {"status": "error", "records": [base]},
            requested_codes=["600460"], target_day="2026-12-14",
        )
        self.assertEqual(failed_batch, {})
        self.assertEqual(failed_summary["adapter_returned_record_count"], 1)
        self.assertEqual(failed_summary["contract_valid_record_count"], 0)
        self.assertEqual(failed_summary["status"], "unavailable")

        partial, partial_summary = normalize_security_identity_batch(
            {"status": "partial", "records": [base]},
            requested_codes=["600460", "600699"], target_day="2026-12-14",
        )
        self.assertEqual(set(partial), {"600460"})
        self.assertEqual(partial_summary["status"], "partial")
        self.assertEqual(partial_summary["contract_valid_record_count"], 1)
        self.assertEqual(partial_summary["missing_count"], 1)

        contradictory_bad_duplicate = dict(
            base, is_st="1", identity_status="verified_st", response_sha256=None,
        )
        duplicate_conflict, duplicate_conflict_summary = normalize_security_identity_batch(
            {"status": "ready", "records": [base, contradictory_bad_duplicate]},
            requested_codes=["600460"], target_day="2026-12-14",
        )
        self.assertEqual(duplicate_conflict, {})
        self.assertEqual(duplicate_conflict_summary["conflict_codes"], ["600460"])
        self.assertEqual(duplicate_conflict_summary["contract_valid_record_count"], 0)

    def test_identity_batch_keeps_codes_and_evidence_bound_per_stock(self):
        # Synthetic 51-code cohort fixture: mapping behavior only, not live roster validation.
        codes = ["600460", "600576", "000001", *[f"600{index:03d}" for index in range(100, 148)]]
        self.assertEqual(len(codes), 51)
        base = {
            "identity_as_of": "2026-12-14", "is_st": False,
            "identity_basis": "complete_dated_st_list_complement",
            "source_id": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
            "received_at": "2026-12-14T17:10:00+08:00",
        }
        records = []
        expected = {}
        for index, code in enumerate(codes, start=1):
            exchange = "SH" if code[0] in "69" else "SZ"
            digest = f"{index:064x}"
            expected[code] = digest
            records.append(dict(base, ts_code=f"{code}.{exchange}", code=code, response_sha256=digest))

        with patch("webui.services.stock_push_service._in_sh_sz_universe", return_value=True):
            reversed_evidence, reversed_summary = normalize_security_identity_batch(
                {"status": "ready", "records": list(reversed(records))},
                requested_codes=list(reversed(codes)), target_day="2026-12-14",
            )
            self.assertEqual(reversed_summary["status"], "ready")
            self.assertEqual(reversed_summary["contract_valid_record_count"], 51)
            self.assertEqual(set(reversed_evidence), set(codes))
            for code, evidence in reversed_evidence.items():
                exchange = "SH" if code[0] in "69" else "SZ"
                self.assertEqual(evidence["ts_code"], f"{code}.{exchange}")
                self.assertEqual(evidence["code"], code)
                self.assertEqual(evidence["status_evidence_sha256"], expected[code])
                self.assertEqual(evidence["status_source"], "tushare")
                self.assertEqual(evidence["status_available_at"], base["received_at"])

            # A malformed trailing row must not overwrite another stock's code or digest.
            with_trailing_invalid = [*records, {"ts_code": "invalid", "identity_as_of": "2026-12-14"}]
            evidence_with_invalid, invalid_summary = normalize_security_identity_batch(
                {"status": "ready", "records": with_trailing_invalid},
                requested_codes=codes, target_day="2026-12-14",
            )
            self.assertEqual(set(evidence_with_invalid), set(codes))
            self.assertEqual(invalid_summary["status"], "partial")
            for code, evidence in evidence_with_invalid.items():
                self.assertEqual(evidence["ts_code"][:6], code)
                self.assertEqual(evidence["status_evidence_sha256"], expected[code])

            # Conflicting aliases/exchanges invalidate implicated keys rather than being hidden by dict keys.
            mismatch = dict(records[0], code="600576.SH")
            mismatch_evidence, mismatch_summary = normalize_security_identity_batch(
                {"status": "ready", "records": [records[0], mismatch]},
                requested_codes=["600460", "600576"], target_day="2026-12-14",
            )
            self.assertEqual(mismatch_evidence, {})
            self.assertEqual(mismatch_summary["conflict_codes"], ["600460", "600576"])

            wrong_exchange = dict(records[0], ts_code="600460.SZ")
            exchange_evidence, exchange_summary = normalize_security_identity_batch(
                {"status": "ready", "records": [wrong_exchange]},
                requested_codes=["600460"], target_day="2026-12-14",
            )
            self.assertEqual(exchange_evidence, {})
            self.assertEqual(exchange_summary["conflict_codes"], ["600460"])

            duplicate = [records[0], dict(records[0], response_sha256=f"{99:064x}")]
            duplicate_evidence, duplicate_summary = normalize_security_identity_batch(
                {"status": "ready", "records": duplicate},
                requested_codes=["600460"], target_day="2026-12-14",
            )
            self.assertEqual(duplicate_evidence, {})
            self.assertEqual(duplicate_summary["conflict_codes"], ["600460"])

            partial, partial_summary = normalize_security_identity_batch(
                {"status": "partial", "records": [records[0]]},
                requested_codes=["600460", "600576"], target_day="2026-12-14",
            )
            self.assertEqual(set(partial), {"600460"})
            self.assertEqual(partial_summary["status"], "partial")
            self.assertEqual(partial_summary["missing_codes"], ["600576"])

    def test_rank_requires_matching_pool_manifest_model_date_and_security(self):
        mutations = [
            {"pool_id": ""}, {"rank_version": ""}, {"as_of_date": "2026-12-03"},
            {"model_snapshot_id": "other-model"}, {"security_code": "600699"},
            {"effective_count": 50}, {"eligible_count": 1},
            {"eligible_codes": ["600460"]}, {"cohort_id": "b" * 64},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                row = candidate()
                row["candidate_diagnostics"]["cross_sectional_rank"].update(mutation)
                self.assertFalse(assess_review_admission(row, review_mode="batch")["checks"]["cross_sectional_rank"])

    def test_stock_push_service_does_not_trust_row_single_exemption(self):
        row = candidate(review_mode="single")
        row["candidate_diagnostics"].pop("cross_sectional_rank", None)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            batch_service = StockPushService(root / "batch-config.json", root / "batch-state.json")
            batch_result = batch_service.promote_assessed(
                [row], batch_id="batch-job", force=True, review_mode="batch",
            )
            self.assertEqual(batch_result["qualified_count"], 0)

            single_service = StockPushService(root / "single-config.json", root / "single-state.json")
            single_result = single_service.promote_assessed(
                [row], batch_id="single-job", force=True, review_mode="single",
            )
            self.assertEqual(single_result["qualified_count"], 0)
            self.assertEqual(single_service.snapshot()["slot_count"], 0)
            self.assertEqual(single_service.snapshot()["pending"], [])

    def test_verified_non_pingan_qfq_source_is_admitted_by_contract_not_vendor_name(self):
        row = candidate()
        result = assess_review_admission(row, review_mode="batch")
        self.assertTrue(result["checks"]["qfq_source"])
        self.assertTrue(result["eligible"])

        row["short_term_data_driven"]["input_data"]["basis_reference_status"] = "unknown"
        blocked = assess_review_admission(row, review_mode="batch")
        self.assertFalse(blocked["checks"]["qfq_source"])
        self.assertFalse(blocked["eligible"])

    def test_result_row_adapter_and_recommendation_store_share_gate(self):
        self.assertTrue(assess_result_row(candidate(), review_mode="batch")["eligible"])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            service = StockPushService(root / "config.json", root / "state.json")
            result = service.promote_assessed(
                [candidate()], batch_id="batch-job", force=True, review_mode="batch",
            )
            self.assertEqual(result["slot_count"], 1)
            service.save_config({"min_rank_percentile": 90})
            self.assertEqual(service.snapshot()["items"], [])
            self.assertEqual(service.snapshot()["admission_hidden_count"], 1)
            self.assertEqual(service.promote_assessed(
                [candidate()], batch_id="batch-job-2", force=True, review_mode="batch",
            )["slot_count"], 0)

    def test_snapshot_rechecks_legacy_slots_and_does_not_trust_stale_qualified_count(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config_path, state_path = root / "config.json", root / "state.json"
            service = StockPushService(config_path, state_path)
            row = candidate()
            row["candidate_diagnostics"].pop("cross_sectional_rank", None)
            row.pop("identity_evidence", None)
            state_path.write_text(json.dumps({
                "slots": [row], "pending": [row], "fallback_items": [row],
                "last_scan_at": "2026-12-14 18:00:00", "last_scan_count": 51,
                "last_qualified_count": 1,
                "evidence_rule_version": "recommendation-evidence-count-v1",
            }), encoding="utf-8")
            snapshot = service.snapshot()
            self.assertEqual(snapshot["qualified_count"], 0)
            self.assertEqual(snapshot["slot_count"], 0)
            self.assertEqual(snapshot["pending"], [])
            self.assertEqual(snapshot["admission_hidden_count"], 2)
            self.assertEqual(len(snapshot["fallback_items"]), 1)


if __name__ == "__main__":
    unittest.main()

def test_nineteen_of_twenty_liquidity_observations_blocks_formal_but_keeps_observation():
    row = candidate()
    gate = next(item for item in row["short_term_data_driven"]["redline_gates"]["items"]
                if item["id"] == "liquidity_floor")
    gate.update({"status": "warn", "evidence_status": "missing",
                 "detail": "成交额已达底线，但换手率19/20日，保持待核验，不视为通过"})
    result = assess_review_admission(row, review_mode="batch")
    assert result["eligible"] is False
    assert result["checks"]["redline"] is False
    assert result["result_role"] == "research_or_blocked_candidate"
