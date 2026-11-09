from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from data_store.daily_forecast_repo import DailyForecastRepository, NAMESPACE, sha256_json
from research.c6_f5_archive_evaluator import (
    _ArchiveEvaluationSpool,
    evaluate_archive_repository,
)


def _snapshot(code="600000.SH", request_id="req-1", *, calendar_confirmed=True,
              model_ref=None):
    target_dates = ["2026-11-04", "2026-11-05", "2026-11-06"]
    code = code.split(".", 1)[0]
    model_ref = model_ref or {
        "model_id": "B0", "version": "daily-close-b0-v1",
        "formula_version": "daily-close-b0-v1",
    }
    target_contract = {
        "version": "close-session-return-v1",
        "return_definition": "C[t+h]/C[t]-1",
        "horizons_sessions": [1, 2, 3],
        "target_dates": target_dates if calendar_confirmed else [None, None, None],
        "target_resolution": "confirmed" if calendar_confirmed else "unconfirmed",
        "calendar_ref": ({"exchange": "SSE", "source": "fixture",
                          "version": "fixture-v1", "as_of": "2026-11-03T08:00:00+08:00",
                          "covered_from": "2026-11-03", "covered_through": "2026-11-06",
                          "open_dates": ["2026-11-03", *target_dates], "complete": True}
                         if calendar_confirmed else None),
    }
    input_ref = {
        "schema_version": "lumo-quant-input-v1", "frequency": "1d",
        "input_hash": "a" * 64, "record_count": 21,
        "source": "fixture", "price_adjustment": "qfq",
        "last_bar_at": "2026-11-03", "data_as_of": "2026-11-03",
    }
    identity = {
        "namespace": NAMESPACE, "request_id": request_id, "code": code,
        "exchange": "SSE", "origin_mode": "prospective",
        "anchor_date": "2026-11-03", "input_ref": input_ref,
        "model_ref": model_ref, "target_contract": target_contract,
    }
    identity_hash = sha256_json(identity)
    snapshot = {
        "schema_version": NAMESPACE,
        "request_id": request_id,
        "forecast_id": "dfv1-" + identity_hash,
        "identity_hash": identity_hash,
        "code": code,
        "exchange": "SSE",
        "origin_mode": "prospective",
        "generated_at": "2026-11-03T09:00:00+08:00",
        "analysis_as_of": "2026-11-03T08:59:00+08:00",
        "data_status": "available",
        "anchor": {"date": "2026-11-03", "price": 10.0},
        "input_ref": input_ref,
        "input_evidence_ref": {
            "decision_cutoff": "2026-11-03T08:59:00+08:00",
            "source_received_at": "2026-11-03T08:58:00+08:00",
            "source_sha256": "c" * 64,
            "feature_sha256": "d" * 64,
            "adjustment_definition_sha256": "e" * 64,
            "target_calendar_sha256": "f" * 64,
            "persisted_range_input_sha256": "1" * 64,
            "p1_input_contract_sha256": "2" * 64,
        },
        "model_ref": model_ref,
        "target_definition_version": "close-session-return-v1",
        "target_contract": target_contract,
        "horizon_results": [
            {"horizon_sessions": h, "target_date": day,
             "target_resolution": "confirmed" if calendar_confirmed else "unconfirmed",
             "point_return": 0.1 * h, "point_price": 10.0 * (1 + 0.1 * h),
             "availability": "available", "reason_codes": [], "label_state": "pending"}
            for h, day in enumerate(target_contract["target_dates"], start=1)
        ],
    }
    snapshot["content_hash"] = sha256_json(snapshot)
    return snapshot


def _mature_label_event(forecast, *, horizon=1, event_id="mature-h1",
                        actual_close=11.0,
                        source_observed_at="2026-11-04T16:00:00+08:00",
                        recorded_at="2026-11-04T17:00:00+08:00", tradestatus=None):
    target_date = forecast["horizon_results"][horizon - 1]["target_date"]
    source = {
        "source": "fixture", "version": "fixture-v1",
        "observed_at": source_observed_at, "complete": True,
        "source_complete_through_date": target_date,
        "code": forecast["code"], "exchange": "SSE",
        "price_adjustment": "qfq", "sha256": "b" * 64,
    }
    if tradestatus is not None:
        source["tradestatus"] = tradestatus
    return {
        "label_event_id": event_id,
        "horizon_sessions": horizon,
        "target_date": target_date,
        "label_state": "mature",
        "actual_close": actual_close,
        "recorded_at": recorded_at,
        "source": source,
    }


def _refresh_content_hash(forecast):
    forecast.pop("content_hash", None)
    forecast["content_hash"] = sha256_json(forecast)
    return forecast


class C6F5ArchiveEvaluatorTests(unittest.TestCase):
    def test_model_group_identity_does_not_merge_delimiter_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            refs = (
                {"model_id": "A@B", "version": "C"},
                {"model_id": "A", "version": "B@C"},
            )
            slots = []
            for index, model_ref in enumerate(refs):
                forecast = _snapshot(request_id=f"model-collision-{index}",
                                     model_ref=model_ref)
                repo.create_snapshot(forecast)
                slots.append({
                    "model_id": model_ref["model_id"],
                    "model_version": model_ref["version"],
                    "code": "600000",
                    "anchor_date": "2026-11-03",
                })

            result = evaluate_archive_repository(repo, requested_slots=slots)

        identities = {(row["model_id"], row["model_version"])
                      for row in result["models"]}
        self.assertEqual(identities, {("A@B", "C"), ("A", "B@C")})
        self.assertEqual([row["requested_forecast_denominator"]
                          for row in result["models"]], [1, 1])
        self.assertEqual([row["forecast_count"] for row in result["models"]], [1, 1])

    def test_archive_spool_is_disk_backed_bounded_and_detects_duplicate_slots(self):
        spool = _ArchiveEvaluationSpool()
        database_path = Path(spool.connection.execute("PRAGMA database_list").fetchone()[2])
        try:
            self.assertTrue(database_path.is_file())
            self.assertEqual(spool.connection.execute("PRAGMA cache_size").fetchone()[0], -8192)
            self.assertTrue(spool.add_observed_slot("B0@v1", "600000.SH", "2026-11-03"))
            self.assertFalse(spool.add_observed_slot("B0@v1", "600000.SH", "2026-11-03"))
            spool.add_security("B0@v1", "600000.SH")
            spool.add_rank_row("B0@v1", "1", "2026-11-03", "600000.SH", 0.1, 0.2,
                               "2026-11-04")
            spool.commit()
            self.assertEqual(spool.observed_slot_count("B0@v1"), 1)
            self.assertEqual(spool.security_count("B0@v1"), 1)
            self.assertEqual(spool.rank_rows("B0@v1", "1", "2026-11-03"),
                             [("600000.SH", 0.1, 0.2, "2026-11-04")])
        finally:
            spool.close()
        self.assertFalse(database_path.exists())

    def test_cli_writes_hash_bound_not_accepted_report_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            root.mkdir()
            output = Path(tmp) / "report.json"
            cli = Path(__file__).resolve().parents[1] / "scripts" / "research_c6_f5_archive_eval.py"
            proc = subprocess.run([sys.executable, str(cli), "--archive-root", str(root),
                                   "--output", str(output)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("F5_ARCHIVE_METRICS_WRITTEN_NOT_ACCEPTED", proc.stdout)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["effect_status"], "not_confirmed")
            self.assertEqual(result["acceptance_status"], "not_accepted")
            self.assertEqual(result["requested_forecast_denominator"], 0)
            retry = subprocess.run([sys.executable, str(cli), "--archive-root", str(root),
                                    "--output", str(output)], capture_output=True, text=True)
            self.assertNotEqual(retry.returncode, 0)
            self.assertIn("output already exists", retry.stderr)

    def test_cli_accepts_requested_slot_manifest_and_counts_missing_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "archive"
            root.mkdir()
            schedule = Path(tmp) / "requested.json"
            schedule.write_text(json.dumps({
                "schema_version": "lumo-c6-f5-requested-slots-v1",
                "requested_slots": [{
                    "model_id": "B0", "model_version": "daily-close-b0-v1",
                    "code": "600000", "anchor_date": "2026-11-03",
                }],
            }), encoding="utf-8")
            output = Path(tmp) / "report.json"
            cli = Path(__file__).resolve().parents[1] / "scripts" / "research_c6_f5_archive_eval.py"
            proc = subprocess.run([sys.executable, str(cli), "--archive-root", str(root),
                                   "--requested-slots", str(schedule), "--output", str(output)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["requested_forecast_denominator"], 1)
            self.assertEqual(result["provided_forecast_count"], 0)
            self.assertEqual(result["missing_forecast_count"], 1)
            self.assertEqual(result["requested_slot_contract_status"], "caller_declared")
            self.assertEqual(result["models"][0]["horizons"]["1"]["state_counts"],
                             {"forecast_snapshot_missing": 1})

    def test_read_only_evaluation_keeps_pending_horizons_in_full_denominator(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            forecast = _snapshot()
            repo.create_snapshot(forecast)
            repo.append_label_event(forecast["forecast_id"], _mature_label_event(forecast))

            result = evaluate_archive_repository(repo)

            self.assertEqual(result["requested_forecast_denominator"], 1)
            self.assertEqual(result["status"], "exploratory_archive_metrics_only")
            self.assertEqual(result["effect_status"], "not_confirmed")
            self.assertEqual(result["acceptance_status"], "not_accepted")
            self.assertFalse(result["claims_real_lumo_effect"])
            self.assertEqual(result["models"][0]["forecast_count"], 1)
            horizons = result["models"][0]["horizons"]
            self.assertEqual(horizons["1"]["requested_denominator"], 1)
            self.assertEqual(horizons["1"]["scored_denominator"], 1)
            self.assertAlmostEqual(horizons["1"]["mae_pp"], 0.0)
            self.assertEqual(horizons["2"]["state_counts"], {"pending": 1})
            self.assertEqual(horizons["3"]["state_counts"], {"pending": 1})

    def test_prediction_and_label_close_time_boundaries(self):
        for generated, complete, expected, received in (
            ("06:59:59", "07:00:00", "scored", None),
            ("07:00:00", "07:00:00", "forecast_generated_at_or_after_target_close", None),
            ("07:00:01", "07:00:00", "forecast_generated_at_or_after_target_close", None),
            ("06:59:59", "06:59:59", "label_maturity_timing_unverified", None),
            ("06:59:59", "07:00:00", "input_received_after_decision_cutoff", "06:01:00"),
        ):
            with self.subTest(generated=generated, complete=complete), tempfile.TemporaryDirectory() as tmp:
                repo = DailyForecastRepository(tmp)
                forecast = _snapshot()
                forecast["generated_at"] = f"2026-11-04T{generated}+00:00"
                if received is not None:
                    forecast["input_evidence_ref"] = {
                        "decision_cutoff": "2026-11-04T06:00:00+00:00",
                        "source_received_at": f"2026-11-04T{received}+00:00",
                    }
                _refresh_content_hash(forecast)
                repo.create_snapshot(forecast)
                repo.append_label_event(forecast["forecast_id"], _mature_label_event(
                    forecast,
                    source_observed_at=f"2026-11-04T{complete}+00:00",
                    recorded_at="2026-11-04T09:00:00+00:00",
                ))
                result = evaluate_archive_repository(repo)["models"][0]["horizons"]["1"]
                self.assertEqual(result["requested_denominator"], 1)
                self.assertEqual(result["scored_denominator"], int(expected == "scored"))
                self.assertEqual(result["state_counts"], {expected: 1})

    def test_missing_or_inconsistent_input_evidence_stays_in_denominator_unscored(self):
        cases = (
            ("missing_evidence", lambda forecast: forecast.pop("input_evidence_ref"),
             "input_evidence_timing_unverified"),
            ("missing_received_at", lambda forecast: forecast["input_evidence_ref"].pop("source_received_at"),
             "input_evidence_timing_unverified"),
            ("analysis_cutoff_mismatch", lambda forecast: forecast.__setitem__(
                "analysis_as_of", "2026-11-03T08:58:00+08:00"),
             "analysis_as_of_decision_cutoff_mismatch"),
            ("generation_equals_cutoff", lambda forecast: forecast.__setitem__(
                "generated_at", "2026-11-03T08:59:00+08:00"),
             "forecast_not_generated_after_decision_cutoff"),
            ("missing_source_hash", lambda forecast: forecast["input_evidence_ref"].__setitem__(
                "source_sha256", "not-a-sha256"),
             "input_evidence_hash_missing"),
        )
        for name, mutate, expected_state in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                repo = DailyForecastRepository(tmp)
                forecast = _snapshot(request_id=f"missing-evidence-{name}")
                mutate(forecast)
                _refresh_content_hash(forecast)
                repo.create_snapshot(forecast)
                repo.append_label_event(forecast["forecast_id"], _mature_label_event(forecast))

                horizon = evaluate_archive_repository(repo)["models"][0]["horizons"]["1"]
                self.assertEqual(horizon["requested_denominator"], 1)
                self.assertEqual(horizon["scored_denominator"], 0)
                self.assertEqual(horizon["state_counts"], {expected_state: 1})

    def test_suspended_close_stays_in_denominator_without_scoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            forecast = _snapshot()
            repo.create_snapshot(forecast)
            repo.append_label_event(forecast["forecast_id"], _mature_label_event(
                forecast, event_id="suspended-h1", tradestatus=0))

            horizon = evaluate_archive_repository(repo)["models"][0]["horizons"]["1"]
            self.assertEqual(horizon["requested_denominator"], 1)
            self.assertEqual(horizon["scored_denominator"], 0)
            self.assertEqual(horizon["state_counts"], {"label_endpoint_not_traded": 1})

    def test_requested_slots_keep_missing_daily_forecasts_in_all_horizon_denominators(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            repo.create_snapshot(_snapshot())
            slots = [
                {"model_id": "B0", "model_version": "daily-close-b0-v1",
                 "code": "600000", "anchor_date": "2026-11-03"},
                {"model_id": "B0", "model_version": "daily-close-b0-v1",
                 "code": "600000", "anchor_date": "2026-11-04"},
            ]
            result = evaluate_archive_repository(repo, requested_slots=slots)
        self.assertEqual(result["requested_forecast_denominator"], 2)
        self.assertEqual(result["provided_forecast_count"], 1)
        self.assertEqual(result["missing_forecast_count"], 1)
        self.assertEqual(result["requested_slot_contract_status"], "caller_declared")
        self.assertEqual(len(result["requested_slots_sha256"]), 64)
        group = result["models"][0]
        self.assertEqual(group["requested_forecast_denominator"], 2)
        self.assertEqual(group["missing_forecast_count"], 1)
        for horizon in ("1", "2", "3"):
            self.assertEqual(group["horizons"][horizon]["requested_denominator"], 2)
            self.assertEqual(group["horizons"][horizon]["state_counts"]["forecast_snapshot_missing"], 1)

    def test_requested_complete_daily_cross_section_emits_rank_ic_but_not_effect_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            slots = []
            for index in range(10):
                code = f"{600000 + index:06d}.SH"
                forecast = _snapshot(code=code, request_id=f"rank-{index}")
                for horizon_row in forecast["horizon_results"]:
                    horizon_row["point_return"] = index / 100.0
                    horizon_row["point_price"] = 10.0 * (1.0 + index / 100.0)
                _refresh_content_hash(forecast)
                repo.create_snapshot(forecast)
                slots.append({"model_id": "B0", "model_version": "daily-close-b0-v1",
                              "code": forecast["code"], "anchor_date": "2026-11-03"})
                for horizon in (1, 2, 3):
                    target_date = forecast["horizon_results"][horizon - 1]["target_date"]
                    repo.append_label_event(forecast["forecast_id"], _mature_label_event(
                        forecast, horizon=horizon, event_id=f"mature-h{horizon}",
                        actual_close=10.0 * (1.0 + index / 200.0),
                        source_observed_at=f"{target_date}T16:00:00+08:00",
                        recorded_at=f"{target_date}T17:00:00+08:00",
                    ))

            result = evaluate_archive_repository(repo, requested_slots=slots)

        group = result["models"][0]
        for horizon in ("1", "2", "3"):
            day = group["daily_rank_ic"][horizon][0]
            self.assertEqual(day["state"], "scored")
            self.assertEqual(day["requested_denominator"], 10)
            self.assertEqual(day["scored_rows"], 10)
            self.assertAlmostEqual(day["rank_ic"], 1.0)
            self.assertEqual(group["confirmatory_statistics"]["models"][horizon]
                             ["statistics_status"], "insufficient_confirmation_sessions")
        self.assertEqual(group["confirmatory_statistics"]["effect_status"], "not_confirmed")
        self.assertFalse(group["confirmatory_statistics"]["claims_real_lumo_effect"])

    def test_requested_slot_manifest_rejects_duplicate_keys(self):
        slot = {"model_id": "B0", "model_version": "daily-close-b0-v1",
                "code": "600000", "anchor_date": "2026-11-03"}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "requested_slot_duplicate"):
                evaluate_archive_repository(DailyForecastRepository(tmp),
                                            requested_slots=[slot, slot])

    def test_archive_forecast_outside_requested_slot_manifest_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            repo.create_snapshot(_snapshot())
            slot = {"model_id": "B0", "model_version": "daily-close-b0-v1",
                    "code": "600000", "anchor_date": "2026-11-04"}
            with self.assertRaisesRegex(ValueError, "archive_forecast_outside_requested_slots"):
                evaluate_archive_repository(repo, requested_slots=[slot])

    def test_legacy_archive_report_marks_requested_schedule_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = evaluate_archive_repository(DailyForecastRepository(tmp))
        self.assertEqual(result["requested_slot_contract_status"], "not_provided")
        self.assertIsNone(result["missing_forecast_count"])

    def test_unconfirmed_calendar_and_incomplete_label_source_are_not_scored(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            forecast = _snapshot(calendar_confirmed=False)
            repo.create_snapshot(forecast)
            repo.append_label_event(forecast["forecast_id"], {
                "label_event_id": "pending-h1", "horizon_sessions": 1,
                "label_state": "pending", "reason_codes": ["calendar_unconfirmed"],
            })
            result = evaluate_archive_repository(repo)
            horizons = result["models"][0]["horizons"]
            self.assertEqual(horizons["1"]["state_counts"], {"target_calendar_unconfirmed": 1})
            self.assertEqual(horizons["1"]["scored_denominator"], 0)

    def test_empty_repository_returns_zero_denominator_not_a_success_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = evaluate_archive_repository(DailyForecastRepository(tmp))
        self.assertEqual(result["requested_forecast_denominator"], 0)
        self.assertEqual(result["models"], [])
        self.assertEqual(result["effect_status"], "not_confirmed")
        self.assertFalse(result["confirmation_window_verified"])

    def test_corrupt_archive_fails_closed_instead_of_silently_dropping_forecast(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = DailyForecastRepository(tmp)
            forecast = _snapshot()
            repo.create_snapshot(forecast)
            snapshot_path = repo.forecast_dir(forecast["forecast_id"]) / "snapshot.jsonl"
            snapshot_path.write_text("{}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "snapshot identity is corrupt"):
                evaluate_archive_repository(repo)


if __name__ == "__main__":
    unittest.main()
