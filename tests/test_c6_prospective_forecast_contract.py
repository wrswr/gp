from __future__ import annotations

from copy import deepcopy
import json
import unittest

from research import c6_prospective_forecast_contract as contract


def _manifest():
    sessions = [
        "2020-01-06", "2020-01-07", "2020-01-08",
        "2020-01-09", "2020-01-10", "2020-01-13",
    ]
    calendar_sessions = [*sessions, "2020-01-14"]
    calendar_records = [
        {"session": day, "decision_cutoff": f"{day}T16:00:00+08:00"}
        for day in calendar_sessions
    ]
    membership = [
        {
            "security_id": security,
            "prediction_session": day,
            "membership_available_at": f"{day}T09:00:00+08:00",
            "source_ref": "pit-universe-v1",
            "source_sha256": "2" * 64,
        }
        for security in ("AAA", "BBB") for day in sessions
    ]
    candidates = [
        {
            "security_id": item["security_id"],
            "prediction_session": item["prediction_session"],
            "source_ref": "forecast-request-v1",
            "source_sha256": "3" * 64,
        }
        for item in membership
    ]
    result = {
        "schema_version": contract.SCHEMA_VERSION,
        "run_id": "run-001",
        "task_id": "task-001",
        "dataset_kind": "development",
        "target_definition_version": contract.TARGET_DEFINITION_VERSION,
        "horizons_sessions": [1],
        "decision_cutoff": "2020-01-15T18:00:00+08:00",
        "validation_fit_cutoff_at": "2020-01-07T16:00:00+08:00",
        "confirmation_model_frozen_at": "2020-01-09T16:00:00+08:00",
        "dataset_as_of": "2020-01-15T18:00:00+08:00",
        "prediction_origin": contract.PREDICTION_ORIGIN,
        "universe_id": "universe-v1",
        "universe_as_of": "2020-01-10T15:00:00+08:00",
        "universe_sha256": "a" * 64,
        "candidate_frame_sha256": contract.sha256_json(candidates),
        "requested_securities": ["AAA", "BBB"],
        "requested_sessions": sessions,
        "candidate_security_sessions": candidates,
        "requested_security_sessions": membership,
        "excluded_security_sessions": [],
        "calendar_ref": "calendar-v1",
        "calendar_sessions": calendar_records,
        "calendar_sha256": contract.sha256_json(calendar_records),
        "bar_source_ref": "bars-v1",
        "bar_source_sha256": "c" * 64,
        "price_adjustment": "qfq",
        "adjustment_definition_sha256": "4" * 64,
        "feature_schema_version": "factors-v1",
        "feature_sha256": "d" * 64,
        "registered_feature_ids": ["return_5d", "volatility_20d"],
        "target_source_ref": "target-v1",
        "target_sha256": "e" * 64,
        "splits": {
            "train": {"start_session": "2020-01-06", "end_session": "2020-01-07"},
            "validation": {"start_session": "2020-01-08", "end_session": "2020-01-09"},
            "confirmation": {"start_session": "2020-01-10", "end_session": "2020-01-13"},
        },
        "purge_sessions": 1,
        "seed": 7,
        "model_config_sha256": "f" * 64,
        "dependency_lock_sha256": "1" * 64,
        "parameter_budget": 20,
        "run_budget": 3,
    }
    result["universe_sha256"] = contract.sha256_json(membership)
    return result


def _rows(manifest=None):
    manifest = manifest or _manifest()
    rows = []
    calendar_sessions = [item["session"] for item in manifest["calendar_sessions"]]
    split_starts = {
        "train": manifest["splits"]["train"]["start_session"],
        "validation": manifest["splits"]["validation"]["start_session"],
        "confirmation": manifest["splits"]["confirmation"]["start_session"],
    }
    for security in manifest["requested_securities"]:
        for day in manifest["requested_sessions"]:
            if day <= "2020-01-07":
                split = "train"
            elif day <= "2020-01-09":
                split = "validation"
            else:
                split = "confirmation"
            session_index = calendar_sessions.index(day)
            for horizon in manifest["horizons_sessions"]:
                label_index = session_index + horizon
                label_end = calendar_sessions[label_index] if label_index < len(calendar_sessions) else None
                next_split_start = (split_starts["validation"] if split == "train"
                                    else split_starts["confirmation"] if split == "validation" else None)
                purged = label_end is not None and next_split_start is not None and label_end >= next_split_start
                immature = label_end is None
                state = "purged" if purged else "immature" if immature else "eligible"
                row = {
                    "security_id": security,
                    "prediction_session": day,
                    "horizon_sessions": horizon,
                    "split": split,
                    "state": state,
                    "reason_code": "label_overlaps_next_split" if purged else "label_immature" if immature else None,
                    "decision_cutoff": f"{day}T16:00:00+08:00",
                    "feature_available_at": {
                        "return_5d": f"{day}T15:00:00+08:00",
                        "volatility_20d": f"{day}T15:00:00+08:00",
                    },
                    "membership_available_at": f"{day}T09:00:00+08:00",
                    "price_adjustment": "qfq",
                    "label_end_session": label_end,
                    "label_received_at": None if immature else f"{day}T17:00:00+08:00",
                    "source_refs": {
                        "bars": "bars-v1", "features": "features-v1",
                        "membership": "pit-universe-v1", "membership_sha256": "2" * 64,
                    },
                    "target_value": 0.01 if state == "eligible" else None,
                }
                row["row_sha256"] = contract.sha256_json(row)
                rows.append(row)
    return rows


class ProspectiveForecastContractTests(unittest.TestCase):
    def test_manifest_accepts_frozen_prospective_contract(self):
        normalized = contract.validate_manifest(_manifest())
        self.assertEqual(normalized["prediction_origin"], "prospective_at_cutoff")
        self.assertEqual(normalized["horizons_sessions"], [1])

    def test_manifest_rejects_unrecognized_price_adjustment_basis(self):
        manifest = _manifest()
        manifest["price_adjustment"] = "unknown"
        with self.assertRaisesRegex(contract.ForecastContractError, "price_adjustment_unsupported"):
            contract.validate_manifest(manifest)


    def test_rows_preserve_full_security_session_horizon_denominator(self):
        manifest = _manifest()
        summary = contract.validate_rows(manifest, _rows(manifest))
        self.assertEqual(summary["requested"], 12)
        self.assertEqual(summary["rows"], 12)
        self.assertEqual(summary["by_split_horizon_state"]["train"]["1"]["purged"], 2)

    def test_jsonl_stream_matches_sequence_digest_without_materializing_rows(self):
        manifest = _manifest()
        rows = _rows(manifest)
        encoded = (json.dumps(row, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")) + "\n" for row in rows)
        streamed = contract.validate_rows_jsonl(manifest, encoded)
        in_memory = contract.validate_rows(manifest, rows)
        self.assertEqual(streamed["rows"], in_memory["rows"])
        self.assertEqual(streamed["rows_sha256"], in_memory["rows_sha256"])
        self.assertTrue(streamed["denominator_conserved"])

    def test_jsonl_stream_rejects_noncanonical_order(self):
        manifest = _manifest()
        rows = _rows(manifest)
        rows[0], rows[1] = rows[1], rows[0]
        encoded = (json.dumps(row, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")) for row in rows)
        with self.assertRaisesRegex(contract.ForecastContractError,
                                    "stream_rows_not_strictly_sorted"):
            contract.validate_rows_jsonl(manifest, encoded)

    def test_jsonl_stream_detects_adjacent_duplicate_without_slot_index(self):
        manifest = _manifest()
        rows = _rows(manifest)
        rows.insert(1, deepcopy(rows[0]))
        encoded = (json.dumps(row, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")) for row in rows)
        with self.assertRaisesRegex(contract.ForecastContractError, "duplicate_row_slot"):
            contract.validate_rows_jsonl(manifest, encoded)

    def test_jsonl_stream_rejects_malformed_row_with_line_number(self):
        first = json.dumps(_rows()[0], ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")) + "\n"
        with self.assertRaisesRegex(contract.ForecastContractError,
                                    "jsonl_row_invalid:2"):
            contract.validate_rows_jsonl(_manifest(), iter([first, "{bad json}\n"]))

    def test_jsonl_stream_rejects_duplicate_object_keys(self):
        row = json.dumps(_rows()[0], ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
        row = row.replace('"security_id":"AAA"',
                          '"security_id":"AAA","security_id":"EVIL"', 1)
        with self.assertRaisesRegex(
                contract.ForecastContractError,
                "jsonl_duplicate_json_key:line=1;key=security_id"):
            contract.validate_rows_jsonl(_manifest(), iter([row + "\n"]))

    def test_jsonl_stream_rejects_non_finite_json_extension(self):
        row = json.dumps(_rows()[0], ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
        row = row.replace('"target_value":0.01', '"target_value":NaN', 1)
        with self.assertRaisesRegex(
                contract.ForecastContractError,
                "jsonl_non_finite_json_number:line=1;value=NaN"):
            contract.validate_rows_jsonl(_manifest(), iter([row + "\n"]))

    def test_jsonl_file_stream_reads_only_the_bounded_line_prefix(self):
        class ReadBoundProbe:
            def __init__(self):
                self.sizes = []

            def readline(self, size):
                self.sizes.append(size)
                return "x" * size

        stream = ReadBoundProbe()
        with self.assertRaisesRegex(contract.ForecastContractError, "jsonl_row_too_large:1"):
            contract.validate_rows_jsonl(_manifest(), stream)
        self.assertEqual(stream.sizes, [contract.MAX_JSONL_ROW_CHARS + 1])

    def test_jsonl_iterable_rejects_oversized_row_before_json_decode(self):
        oversized = " " * (contract.MAX_JSONL_ROW_CHARS + 1)
        with self.assertRaisesRegex(contract.ForecastContractError, "jsonl_row_too_large:1"):
            contract.validate_rows_jsonl(_manifest(), iter([oversized]))

    def test_manifest_supports_point_in_time_membership_not_a_current_universe_cross_product(self):
        manifest = _manifest()
        manifest["horizons_sessions"] = [1, 2]
        manifest["purge_sessions"] = 2
        excluded_key = ("BBB", "2020-01-13")
        manifest["requested_security_sessions"] = [item for item in manifest["requested_security_sessions"]
            if (item["security_id"], item["prediction_session"]) != excluded_key]
        manifest["universe_sha256"] = contract.sha256_json(manifest["requested_security_sessions"])
        manifest["excluded_security_sessions"] = [{
            "security_id": "BBB", "prediction_session": "2020-01-13",
            "reason_code": "not_in_pit_universe_asof_cutoff",
            "source_ref": "pit-exclusion-v1", "source_sha256": "5" * 64,
        }]
        rows = [
            row for row in _rows(manifest)
            if not (row["security_id"] == "BBB" and row["prediction_session"] == "2020-01-13")
        ]
        summary = contract.validate_rows(manifest, rows)
        self.assertEqual(summary["requested"], 22)
        self.assertEqual(summary["candidate_security_session_horizons"], 24)
        self.assertEqual(summary["excluded_security_session_horizons"], 2)
        self.assertTrue(summary["denominator_conserved"])

    def test_candidate_frame_requires_every_slot_to_be_member_or_explicit_exclusion(self):
        manifest = _manifest()
        manifest["requested_security_sessions"].pop()
        manifest["universe_sha256"] = contract.sha256_json(manifest["requested_security_sessions"])
        with self.assertRaisesRegex(contract.ForecastContractError, "candidate_partition_incomplete"):
            contract.validate_manifest(manifest)

    def test_candidate_frame_rejects_member_and_exclusion_overlap(self):
        manifest = _manifest()
        manifest["excluded_security_sessions"] = [{
            "security_id": "BBB", "prediction_session": "2020-01-13",
            "reason_code": "not_in_pit_universe_asof_cutoff",
            "source_ref": "pit-exclusion-v1", "source_sha256": "5" * 64,
        }]
        with self.assertRaisesRegex(contract.ForecastContractError, "candidate_partition_overlap"):
            contract.validate_manifest(manifest)

    def test_candidate_frame_rejects_duplicate_slots(self):
        manifest = _manifest()
        manifest["candidate_security_sessions"].append(deepcopy(manifest["candidate_security_sessions"][0]))
        manifest["candidate_frame_sha256"] = contract.sha256_json(manifest["candidate_security_sessions"])
        with self.assertRaisesRegex(contract.ForecastContractError, "duplicate_candidate_slot"):
            contract.validate_manifest(manifest)

    def test_candidate_frame_hash_is_verified(self):
        manifest = _manifest()
        manifest["candidate_frame_sha256"] = "9" * 64
        with self.assertRaisesRegex(contract.ForecastContractError, "candidate_frame_hash_mismatch"):
            contract.validate_manifest(manifest)

    def test_missing_and_invalid_states_remain_in_requested_denominator(self):
        manifest = _manifest()
        rows = _rows(manifest)
        for index, state, reason in (
            (0, "missing", "missing_feature_value"),
            (1, "invalid", "invalid_source_version"),
        ):
            rows[index]["state"] = state
            rows[index]["reason_code"] = reason
            rows[index]["target_value"] = None
            rows[index]["row_sha256"] = contract.sha256_json(
                {key: value for key, value in rows[index].items() if key != "row_sha256"}
            )
        summary = contract.validate_rows(manifest, rows)
        self.assertEqual(summary["requested"], 12)
        self.assertEqual(summary["rows"], 12)
        self.assertEqual(summary["by_split_horizon_state"]["train"]["1"]["missing"], 1)
        self.assertEqual(summary["by_split_horizon_state"]["train"]["1"]["invalid"], 1)

    def test_immature_labels_remain_counted_without_target_values(self):
        manifest = _manifest()
        manifest["horizons_sessions"] = [3]
        manifest["purge_sessions"] = 3
        rows = _rows(manifest)
        summary = contract.validate_rows(manifest, rows)
        self.assertEqual(summary["requested"], 12)
        self.assertEqual(summary["rows"], 12)
        self.assertEqual(summary["by_split_horizon_state"]["confirmation"]["3"]["immature"], 4)


    def test_manifest_rejects_retrospective_origin_and_too_small_purge(self):
        retrospective = _manifest()
        retrospective["prediction_origin"] = "retrospective_reconstruction"
        with self.assertRaisesRegex(contract.ForecastContractError, "prediction_origin_not_prospective"):
            contract.validate_manifest(retrospective)

        too_small = _manifest()
        too_small["horizons_sessions"] = [1, 2, 3]
        with self.assertRaisesRegex(contract.ForecastContractError, "purge_below_max_horizon"):
            contract.validate_manifest(too_small)


    def test_rows_reject_missing_denominator_slot_and_duplicates(self):
        manifest = _manifest()
        with self.assertRaisesRegex(contract.ForecastContractError, "denominator_count_mismatch"):
            contract.validate_rows(manifest, _rows(manifest)[:-1])

        rows = _rows(manifest)
        rows.append(deepcopy(rows[0]))
        with self.assertRaisesRegex(contract.ForecastContractError, "duplicate_row_slot"):
            contract.validate_rows(manifest, rows)


    def test_rows_reject_future_features(self):
        manifest = _manifest()
        rows = _rows(manifest)
        eligible = next(row for row in rows if row["state"] == "eligible")
        eligible["feature_available_at"]["volatility_20d"] = "2020-01-06T16:01:00+08:00"
        eligible["row_sha256"] = contract.sha256_json({k: v for k, v in eligible.items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "future_feature_available"):
            contract.validate_rows(manifest, rows)

    def test_rows_reject_membership_not_known_at_prediction_cutoff(self):
        manifest = _manifest()
        rows = _rows(manifest)
        rows[0]["membership_available_at"] = "2020-01-06T16:01:00+08:00"
        rows[0]["row_sha256"] = contract.sha256_json({k: v for k, v in rows[0].items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "membership_not_known_at_cutoff"):
            contract.validate_rows(manifest, rows)

    def test_row_cutoff_must_equal_the_calendar_cutoff_for_its_session(self):
        manifest = _manifest()
        rows = _rows(manifest)
        rows[0]["decision_cutoff"] = "2020-01-06T16:01:00+08:00"
        rows[0]["row_sha256"] = contract.sha256_json({k: v for k, v in rows[0].items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "row_cutoff_not_bound_to_session_calendar"):
            contract.validate_rows(manifest, rows)

    def test_label_end_must_match_requested_horizon_on_calendar(self):
        manifest = _manifest()
        rows = _rows(manifest)
        rows[0]["label_end_session"] = "2020-01-08"
        rows[0]["row_sha256"] = contract.sha256_json({k: v for k, v in rows[0].items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "label_end_horizon_mismatch"):
            contract.validate_rows(manifest, rows)

    def test_eligible_row_cannot_cross_the_next_split_boundary(self):
        manifest = _manifest()
        manifest["horizons_sessions"] = [1, 2]
        manifest["purge_sessions"] = 2
        rows = _rows(manifest)
        row = next(row for row in rows if row["split"] == "train" and row["horizon_sessions"] == 2)
        self.assertEqual(row["state"], "purged")
        row["state"] = "eligible"
        row["reason_code"] = None
        row["target_value"] = 0.01
        row["row_sha256"] = contract.sha256_json({k: v for k, v in row.items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "overlapping_label_not_purged"):
            contract.validate_rows(manifest, rows)

    def test_delisted_state_requires_event_evidence_and_withholds_target(self):
        manifest = _manifest()
        rows = _rows(manifest)
        row = rows[-1]
        row["state"] = "delisted"
        row["reason_code"] = "delisted_before_label_end"
        row["target_value"] = None
        row["label_received_at"] = None
        row["source_refs"]["delisting_event_ref"] = "event-001"
        row["source_refs"]["delisting_event_sha256"] = "3" * 64
        row["row_sha256"] = contract.sha256_json({k: v for k, v in row.items() if k != "row_sha256"})
        summary = contract.validate_rows(manifest, rows)
        self.assertEqual(summary["by_split_horizon_state"]["confirmation"]["1"]["delisted"], 1)
        row["source_refs"].pop("delisting_event_sha256")
        row["row_sha256"] = contract.sha256_json({k: v for k, v in row.items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "row_state_evidence_missing"):
            contract.validate_rows(manifest, rows)

    def test_suspended_state_requires_exchange_evidence_and_withholds_target(self):
        manifest = _manifest()
        rows = _rows(manifest)
        row = rows[-1]
        row["state"] = "suspended"
        row["reason_code"] = "exchange_suspended"
        row["target_value"] = None
        row["label_received_at"] = None
        row["source_refs"]["exchange_status_ref"] = "daily-status-2020-01-13"
        row["source_refs"]["exchange_status_sha256"] = "4" * 64
        row["row_sha256"] = contract.sha256_json({k: v for k, v in row.items() if k != "row_sha256"})

        summary = contract.validate_rows(manifest, rows)
        self.assertEqual(summary["by_split_horizon_state"]["confirmation"]["1"]["suspended"], 1)

        row["source_refs"].pop("exchange_status_sha256")
        row["row_sha256"] = contract.sha256_json({k: v for k, v in row.items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "row_state_evidence_missing"):
            contract.validate_rows(manifest, rows)

        row["source_refs"]["exchange_status_sha256"] = "4" * 64
        row["target_value"] = 0.01
        row["row_sha256"] = contract.sha256_json({k: v for k, v in row.items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "noneligible_target_must_be_withheld"):
            contract.validate_rows(manifest, rows)

    def test_labels_arriving_after_fit_cutoff_are_retained_but_not_eligible(self):
        manifest = _manifest()
        rows = _rows(manifest)
        train = next(row for row in rows if row["split"] == "train" and row["state"] == "eligible")
        train["state"] = "late"
        train["reason_code"] = "label_received_after_fit_cutoff"
        train["label_received_at"] = "2020-01-07T17:00:00+08:00"
        train["target_value"] = None
        train["row_sha256"] = contract.sha256_json({k: v for k, v in train.items() if k != "row_sha256"})
        summary = contract.validate_rows(manifest, rows)
        self.assertEqual(summary["by_split_horizon_state"]["train"]["1"]["late"], 1)

    def test_eligible_train_label_must_be_received_by_fit_cutoff(self):
        manifest = _manifest()
        rows = _rows(manifest)
        train = next(row for row in rows if row["split"] == "train" and row["state"] == "eligible")
        train["label_received_at"] = "2020-01-07T17:00:00+08:00"
        train["row_sha256"] = contract.sha256_json({k: v for k, v in train.items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "label_received_after_fit_cutoff"):
            contract.validate_rows(manifest, rows)

    def test_rows_reject_adjustment_basis_mismatch(self):
        manifest = _manifest()
        rows = _rows(manifest)
        rows[0]["price_adjustment"] = "hfq-v2"
        rows[0]["row_sha256"] = contract.sha256_json({k: v for k, v in rows[0].items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "row_price_adjustment_mismatch"):
            contract.validate_rows(manifest, rows)

    def test_rows_reject_unknown_registered_factor_ids(self):
        manifest = _manifest()
        rows = _rows(manifest)
        rows[0]["feature_available_at"]["made_up_score"] = "2020-01-01T15:00:00+08:00"
        rows[0]["row_sha256"] = contract.sha256_json({k: v for k, v in rows[0].items() if k != "row_sha256"})
        with self.assertRaisesRegex(contract.ForecastContractError, "unknown_feature_id"):
            contract.validate_rows(manifest, rows)

    def test_confirmation_labels_are_joined_only_after_model_and_predictions_are_frozen(self):
        manifest = _manifest()
        receipt = {
            "run_id": manifest["run_id"],
            "model_config_sha256": manifest["model_config_sha256"],
            "predictions_sha256": "9" * 64,
            "model_config_frozen_at": "2020-01-10T17:56:00+08:00",
            "predictions_frozen_at": "2020-01-10T17:57:00+08:00",
            "labels_joined_at": "2020-01-10T17:58:00+08:00",
        }
        contract.validate_confirmation_label_join(manifest, receipt)
        receipt["labels_joined_at"] = "2020-01-10T17:56:30+08:00"
        with self.assertRaisesRegex(contract.ForecastContractError, "confirmation_labels_joined_before_predictions_frozen"):
            contract.validate_confirmation_label_join(manifest, receipt)


    def test_json_loader_rejects_duplicate_keys_and_nonfinite_numbers(self):
        with self.assertRaisesRegex(contract.ForecastContractError, "duplicate_json_key"):
            contract.load_json_no_duplicates('{"x":1,"x":2}')
        with self.assertRaisesRegex(contract.ForecastContractError, "non_finite_json_number"):
            contract.load_json_no_duplicates('{"x":NaN}')
