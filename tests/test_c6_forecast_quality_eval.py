import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from research.c6_forecast_quality_eval import ForecastEvaluationError, evaluate_frozen_run


def run_with(rows):
    return {"date": "2026-01-02", "model_version": "fixture-v1",
            "status": "accepted", "effect_status": "confirmed",
            "confirmation_window_verified": True,
            "sample": [{"code": "000001"}], "snapshots": rows}


def snap(anchor, evaluations, code="000001"):
    return {"code": code, "anchor_at": anchor, "evaluation": evaluations}


class ForecastQualityEvalTests(unittest.TestCase):
    def test_evaluator_cannot_promote_caller_declared_acceptance(self):
        result = evaluate_frozen_run(run_with([
            snap("10:00", {"15": {"status": "scored", "predicted_pct": 1.0, "actual_pct": 1.5}}),
        ]), ("15",))
        self.assertEqual(result["status"], "exploratory_metrics_only")
        self.assertEqual(result["effect_status"], "not_confirmed")
        self.assertEqual(result["acceptance_status"], "not_accepted")
        self.assertFalse(result["claims_real_lumo_effect"])
        self.assertFalse(result["source_authenticity_verified"])
        self.assertFalse(result["confirmation_window_verified"])

    def test_recomputes_forecast_and_zero_baseline_metrics(self):
        run = run_with([
            snap("10:00", {"15": {"status": "scored", "predicted_pct": 1.0, "actual_pct": 2.0}}),
            snap("10:05", {"15": {"status": "scored", "predicted_pct": -1.0, "actual_pct": -2.0}}),
        ])
        result = evaluate_frozen_run(run, ("15",))['horizons']['15']
        self.assertEqual(result['requested_denominator'], 2)
        self.assertEqual(result['scored_denominator'], 2)
        self.assertEqual(result['mae_pp'], 1.0)
        self.assertEqual(result['rmse_pp'], 1.0)
        self.assertEqual(result['zero_return_baseline_mae_pp'], 2.0)
        self.assertEqual(result['zero_return_baseline_rmse_pp'], 2.0)
        self.assertEqual(result['directional_accuracy_nonzero_only'], 1.0)

    def test_preserves_missing_immature_and_outside_denominator(self):
        run = run_with([
            snap("10:00", {"15": {"status": "scored", "predicted_pct": 1.0, "actual_pct": 1.5}}),
            snap("10:05", {"15": {"status": "not_mature"}}),
            snap("10:10", {}),
            snap("10:15", {"15": {"status": "outside_session"}}),
        ])
        result = evaluate_frozen_run(run, ("15",))['horizons']['15']
        self.assertEqual(result['requested_denominator'], 4)
        self.assertEqual(result['scored_denominator'], 1)
        self.assertEqual(result['state_counts'], {
            'missing_horizon_record': 1, 'not_mature': 1, 'outside_session': 1, 'scored': 1})
        self.assertEqual(result['coverage'], 0.25)

    def test_requested_slots_keep_absent_forecast_snapshots_in_denominator(self):
        run = run_with([
            snap("10:00", {"15": {"status": "scored", "predicted_pct": 1.0, "actual_pct": 1.5}}),
            snap("10:05", {"15": {"status": "not_mature"}}),
        ])
        run["requested_slots"] = [
            {"code": "000001", "anchor_at": "10:00"},
            {"code": "000001", "anchor_at": "10:05"},
            {"code": "000001", "anchor_at": "10:10"},
        ]
        result = evaluate_frozen_run(run, ("15",))
        horizon = result["horizons"]["15"]
        self.assertEqual(result["requested_snapshot_denominator"], 3)
        self.assertEqual(result["provided_snapshot_count"], 2)
        self.assertEqual(result["missing_snapshot_count"], 1)
        self.assertEqual(result["requested_slot_contract_status"], "caller_declared")
        self.assertEqual(horizon["requested_denominator"], 3)
        self.assertEqual(horizon["scored_denominator"], 1)
        self.assertEqual(horizon["state_counts"]["forecast_snapshot_missing"], 1)
        self.assertAlmostEqual(horizon["coverage"], 1 / 3)

    def test_rejects_snapshot_not_in_requested_slots(self):
        run = run_with([snap("10:00", {"15": {"status": "not_mature"}})])
        run["requested_slots"] = [{"code": "000001", "anchor_at": "10:05"}]
        with self.assertRaisesRegex(ForecastEvaluationError,
                                    "snapshot_outside_requested_slots"):
            evaluate_frozen_run(run, ("15",))

    def test_rejects_duplicate_requested_slots(self):
        run = run_with([snap("10:00", {"15": {"status": "not_mature"}})])
        slot = {"code": "000001", "anchor_at": "10:00"}
        run["requested_slots"] = [slot, slot]
        with self.assertRaisesRegex(ForecastEvaluationError,
                                    "requested_slot_key_duplicate"):
            evaluate_frozen_run(run, ("15",))

    def test_legacy_evaluation_marks_denominator_completeness_unknown(self):
        result = evaluate_frozen_run(run_with([
            snap("10:00", {"15": {"status": "not_mature"}}),
        ]), ("15",))
        self.assertEqual(result["requested_slot_contract_status"], "not_provided")
        self.assertIsNone(result["missing_snapshot_count"])

    def test_nonfinite_scored_labels_are_retained_as_excluded(self):
        run = run_with([snap("10:00", {"15": {"status": "scored", "predicted_pct": float('nan'), "actual_pct": 1.0}})])
        result = evaluate_frozen_run(run, ("15",))['horizons']['15']
        self.assertEqual(result['requested_denominator'], 1)
        self.assertEqual(result['scored_denominator'], 0)
        self.assertEqual(result['state_counts'], {'predicted_pct_not_finite': 1})
        self.assertIsNone(result['mae_pp'])

    def test_rejects_duplicate_snapshot_identity(self):
        row = snap("10:00", {"15": {"status": "not_mature"}})
        with self.assertRaisesRegex(ForecastEvaluationError, 'snapshot_key_duplicate'):
            evaluate_frozen_run(run_with([row, row]), ("15",))

    def test_rejects_stock_outside_frozen_sample(self):
        with self.assertRaisesRegex(ForecastEvaluationError, 'outside_sample'):
            evaluate_frozen_run(run_with([snap("10:00", {"15": {"status": "not_mature"}}, "999999")]), ("15",))

    def test_rejects_duplicate_or_invalid_horizons(self):
        run = run_with([snap("10:00", {"15": {"status": "not_mature"}})])
        with self.assertRaisesRegex(ForecastEvaluationError, 'horizons_invalid'):
            evaluate_frozen_run(run, ("15", "15"))
        with self.assertRaisesRegex(ForecastEvaluationError, 'horizons_invalid'):
            evaluate_frozen_run(run, ("bad",))

    def test_does_not_claim_uncertainty_from_single_date(self):
        run = run_with([snap("10:00", {"15": {"status": "scored", "predicted_pct": 0.5, "actual_pct": 0.25}})])
        result = evaluate_frozen_run(run, ("15",))['horizons']['15']
        self.assertIsNone(result['uncertainty_estimate'])
        self.assertIn('multiple independent forecast dates', result['uncertainty_note'])

    def test_cli_refuses_to_overwrite_existing_evidence(self):
        project_root = Path(__file__).resolve().parents[1]
        cli = project_root / 'scripts' / 'research_c6_forecast_quality_eval.py'
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / 'input.json'
            output_path = Path(tmp) / 'existing.json'
            input_path.write_text(json.dumps(run_with([snap('10:00', {'15': {'status': 'not_mature'}})])), encoding='utf-8')
            output_path.write_text('keep-me', encoding='utf-8')
            proc = subprocess.run([sys.executable, str(cli), '--input', str(input_path), '--output', str(output_path)],
                                  capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('output already exists', proc.stderr)
            self.assertEqual(output_path.read_text(encoding='utf-8'), 'keep-me')

    def test_cli_labels_metric_recomputation_as_not_accepted(self):
        project_root = Path(__file__).resolve().parents[1]
        cli = project_root / 'scripts' / 'research_c6_forecast_quality_eval.py'
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / 'input.json'
            output_path = Path(tmp) / 'result.json'
            input_path.write_text(json.dumps(run_with([
                snap('10:00', {'15': {'status': 'scored', 'predicted_pct': 0.5, 'actual_pct': 0.25}}),
            ])), encoding='utf-8')
            proc = subprocess.run([sys.executable, str(cli), '--input', str(input_path), '--output', str(output_path)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('F4_METRICS_RECOMPUTED_NOT_ACCEPTED', proc.stdout)
            self.assertNotIn('F4_REEVALUATION_PASS', proc.stdout)
            result = json.loads(output_path.read_text(encoding='utf-8'))
            self.assertEqual(result['effect_status'], 'not_confirmed')
            self.assertEqual(result['acceptance_status'], 'not_accepted')
            self.assertFalse(result['claims_real_lumo_effect'])


if __name__ == '__main__':
    unittest.main()
