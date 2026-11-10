import sqlite3
import hashlib
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis import daily_forecast_service as daily_forecast_module
from webui.services.daily_forecast_application_service import run_formal_daily_forecast
from webui.services.user_context import user_scope
from data_store.daily_forecast_repo import DailyForecastRepository


def _calendar_ref(sessions):
    return {
        "exchange": "SSE",
        "source": "fixture-exchange-calendar",
        "version": "fixture-v1",
        "as_of": "2026-11-03T09:00:00+00:00",
        "covered_from": sessions[0],
        "covered_through": sessions[-1],
        "open_dates": list(sessions),
        "complete": True,
    }


def _clock_values(*values: str):
    pending = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in values]

    def clock():
        if not pending:
            return datetime.fromisoformat(values[-1].replace("Z", "+00:00"))
        return pending.pop(0)

    return clock


class DailyForecastApplicationServiceTests(unittest.TestCase):
    def test_evidence_resolver_failure_is_explicitly_unavailable(self):
        def resolver(**_kwargs):
            raise RuntimeError("fixture resolver outage")

        with user_scope("test-user"):
            result = run_formal_daily_forecast(
                code="600000.SH", requested_start="2026-10-01", requested_end="2026-10-30",
                model="B1", evidence_resolver=resolver,
                connection_factory=lambda: (_ for _ in ()).throw(
                    AssertionError("database must stay closed")),
                user_data_root=Path("unused"),
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["persisted"])
        self.assertEqual(result["reasons"], ["trusted_daily_evidence_resolution_failed"])

    def test_storage_open_failure_is_explicitly_unavailable(self):
        with user_scope("test-user"):
            result = run_formal_daily_forecast(
                code="600000.SH", requested_start="2026-10-01", requested_end="2026-10-30",
                model="B1", evidence_resolver=lambda **_kwargs: {
                    "identity_context_verified": True,
                },
                connection_factory=lambda: (_ for _ in ()).throw(
                    OSError("fixture database outage")),
                user_data_root=Path("unused"),
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["persisted"])
        self.assertEqual(result["reasons"], ["daily_storage_open_failed"])

    def test_input_reader_failure_is_explicitly_unavailable(self):
        with user_scope("test-user"):
            result = run_formal_daily_forecast(
                code="600000.SH", requested_start="2026-10-01", requested_end="2026-10-30",
                model="B1", evidence_resolver=lambda **_kwargs: {
                    "identity_context_verified": True,
                },
                connection_factory=lambda: object(),
                input_reader=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                    sqlite3.OperationalError("fixture input outage")),
                user_data_root=Path("unused"),
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["persisted"])
        self.assertEqual(result["reasons"], ["daily_input_read_failed"])

    def test_missing_evidence_resolver_fails_before_opening_database(self):
        def unexpected_connection():
            raise AssertionError("must not open account database without resolver")

        result = run_formal_daily_forecast(
            code="600000.SH", requested_start="2026-10-01", requested_end="2026-10-30",
            model="B1", evidence_resolver=None, connection_factory=unexpected_connection,
            user_data_root=Path("unused"),
        )
        self.assertEqual(result["status"], "not_confirmed")
        self.assertFalse(result["persisted"])
        self.assertIsNone(result["forecast"])
        self.assertIn("trusted_daily_evidence_resolver_not_configured", result["reasons"])

    def test_unverified_local_schema_returns_blockers_without_persisting(self):
        conn = sqlite3.connect(":memory:")
        try:
            with user_scope("test-user"):
                result = run_formal_daily_forecast(
                    code="600000.SH", requested_start="2026-10-01", requested_end="2026-10-30",
                    model="B1",
                    evidence_resolver=lambda **_kwargs: {"identity_context_verified": True},
                    connection_factory=lambda: conn,
                    user_data_root=Path("unused"),
                )
        finally:
            conn.close()
        self.assertEqual(result["status"], "not_confirmed")
        self.assertFalse(result["persisted"])
        self.assertIsNone(result["forecast"])
        self.assertIn("local_source_aware_schema_missing", result["reasons"])

    def test_client_cannot_select_model_outside_baseline_scope(self):
        result = run_formal_daily_forecast(
            code="600000.SH", requested_start="2026-10-01", requested_end="2026-10-30",
            model="QLIB_LGBM", evidence_resolver=lambda **_kwargs: {},
            connection_factory=lambda: None, user_data_root=Path("unused"),
        )
        self.assertEqual(result["status"], "not_confirmed")
        self.assertIn("daily_forecast_model_not_enabled_in_p3", result["reasons"])

    def test_kronos_archive_fails_before_resolver_without_server_model_identity(self):
        calls = []
        result = run_formal_daily_forecast(
            code="600000.SH", requested_start="2026-10-01", requested_end="2026-11-03",
            model="KRONOS", evidence_resolver=lambda **kwargs: calls.append(kwargs),
            connection_factory=lambda: (_ for _ in ()).throw(AssertionError("DB must stay closed")),
            user_data_root=Path("unused"), kronos_runner=lambda *_args: ([], {}),
        )
        self.assertEqual(result["status"], "not_confirmed")
        self.assertIn("kronos_model_identity_unavailable", result["reasons"])
        self.assertEqual(calls, [])

    def test_admitted_kronos_input_is_archived_with_frozen_model_and_output_hashes(self):
        records = []
        for day in range(1, 22):
            close = 10.0 + day / 10
            records.append({"date": f"2026-10-{day:02d}", "open": close,
                            "high": close * 1.02, "low": close * .98, "close": close})
        records.append({"date": "2026-11-03", "open": 13.0, "high": 13.2,
                        "low": 12.8, "close": 13.0})
        candidate = {"data_as_of": "2026-11-03", "input_sha256": "a" * 64,
                     "source_id": "fixture-source", "received_at": "2026-11-03T08:00:00+08:00",
                     "price_adjustment": "qfq"}
        read_result = {"admission": {"admitted": True, "status": "input_ready_not_accuracy_confirmed",
                                      "reasons": [], "forecast_accuracy_confirmed": False},
                       "candidate": candidate, "records": records, "request_id": "fetch-kronos-1",
                       "source_contract_version": "fixture-contract-v1",
                       "storage_schema_version": "daily-ohlcv-v1"}
        targets = ["2026-11-04", "2026-11-05", "2026-11-06"]
        sessions = [row["date"] for row in records] + targets
        evidence = {"identity_context_verified": True,
                    "decision_cutoff": "2026-11-03T10:00:00Z",
                    "target_calendar": {"verified": True, "session_dates": targets,
                                        "calendar_sha256": hashlib.sha256(json.dumps(
                                            targets, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
                                        "evidence_ref": "fixture-calendar-v1",
                                        "calendar_ref": _calendar_ref(sessions)},
                    "target_dates": targets}
        model_ref = {"model_id": "northwind9898/Kronos-small", "version": "content-pinned",
                     "model_version": "content-pinned", "weights_sha256": "b" * 64,
                     "tokenizer_sha256": "c" * 64, "context_length": 512}

        with TemporaryDirectory() as tmp:
            with user_scope("test-user", base_root=Path(tmp)):
                result = run_formal_daily_forecast(
                    code="600000.SH", requested_start="2026-10-01", requested_end="2026-11-03",
                    model="KRONOS", evidence_resolver=lambda **_kwargs: evidence,
                    connection_factory=lambda: object(), user_data_root=Path(tmp),
                    input_reader=lambda *_args, **_kwargs: read_result,
                    kronos_model_ref=model_ref,
                    kronos_runner=lambda *_args: ([{"close": 13.1}, {"close": 12.9}, {"close": 13.4}],
                                                   {**model_ref, "prediction_parameters": {"sample_count": 1}}),
                    clock=_clock_values("2026-11-03T10:00:01Z", "2026-11-03T10:00:02Z"),
                )
            self.assertTrue(result["success"], result)
            archived = DailyForecastRepository(Path(tmp) / "data").get_snapshot(
                result["forecast"]["forecast_id"])
            self.assertEqual(archived["model_ref"]["version"], "content-pinned")
            self.assertEqual(archived["target_contract"]["calendar_ref"],
                             _calendar_ref(sessions))
            self.assertEqual(archived["horizon_results"][0]["point_price"], 13.1)
            self.assertEqual(len(archived["model_ref"]["prediction_output_sha256"]), 64)
            self.assertEqual(archived["generated_at"], "2026-11-03T10:00:02+00:00")
            self.assertGreater(
                datetime.fromisoformat(archived["generated_at"]),
                datetime.fromisoformat(evidence["decision_cutoff"].replace("Z", "+00:00")),
            )

    def test_missing_request_identity_blocks_before_resolver_or_database(self):
        calls = []
        result = run_formal_daily_forecast(
            code="600000.SH", requested_start="2026-10-01", requested_end="2026-10-30",
            model="B1", evidence_resolver=lambda **kwargs: calls.append(kwargs),
            connection_factory=lambda: (_ for _ in ()).throw(
                AssertionError("must not open database without user context")),
            user_data_root=Path("unused"),
        )
        self.assertEqual(result["status"], "not_confirmed")
        self.assertIn("request_identity_context_unverified", result["reasons"])
        self.assertEqual(calls, [])

    def test_admitted_server_input_generates_and_archives_unconfirmed_baseline(self):
        records = []
        for day in range(1, 22):
            close = 10.0 + day * 0.1
            records.append({"date": f"2026-10-{day:02d}", "open": close,
                            "high": close * 1.02, "low": close * 0.98, "close": close})
        records.append({"date": "2026-11-03", "open": 13.0, "high": 13.2,
                        "low": 12.8, "close": 13.0})
        candidate = {
            "data_as_of": "2026-11-03", "input_sha256": "a" * 64,
            "source_id": "fixture-source", "received_at": "2026-11-03T08:00:00+08:00",
            "price_adjustment": "qfq",
        }
        admission = {"admitted": True, "status": "input_ready_not_accuracy_confirmed",
                     "reasons": [], "forecast_accuracy_confirmed": False}
        read_result = {
            "admission": admission, "candidate": candidate, "records": records,
            "request_id": "market-fetch-1", "source_contract_version": "fixture-contract-v1",
            "storage_schema_version": "daily-ohlcv-v1",
        }
        sessions = [row["date"] for row in records] + ["2026-11-04", "2026-11-05", "2026-11-06"]
        target_calendar = ["2026-11-04", "2026-11-05", "2026-11-06"]
        evidence = {
            "identity_context_verified": True,
            "decision_cutoff": "2026-11-03T10:00:00Z",
            "calendar": {"verified": True, "session_dates": [row["date"] for row in records],
                         "evidence_ref": {"id": "input-calendar-fixture-v1"}},
            "target_calendar": {"verified": True, "session_dates": target_calendar,
                                "calendar_sha256": hashlib.sha256(json.dumps(
                                    target_calendar, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
                                "evidence_ref": {"id": "target-calendar-fixture-v1"},
                                "calendar_ref": _calendar_ref(sessions)},
            "target_dates": ["2026-11-04", "2026-11-05", "2026-11-06"],
        }
        evidence.update(source_sha256="b" * 64, feature_sha256="c" * 64,
                        adjustment_definition_sha256="d" * 64)
        evidence["calendar"]["calendar_sha256"] = "e" * 64
        resolver_calls = []

        def resolver(**kwargs):
            resolver_calls.append(kwargs)
            return evidence

        with TemporaryDirectory() as tmp:
            with user_scope("test-user", base_root=Path(tmp)):
                result = run_formal_daily_forecast(
                    code="600000.SH", requested_start="2026-10-01", requested_end="2026-11-03",
                    model="B0", evidence_resolver=resolver,
                    connection_factory=lambda: object(), user_data_root=Path(tmp),
                    input_reader=lambda *_args, **_kwargs: read_result,
                    clock=_clock_values("2026-11-03T10:00:01Z", "2026-11-03T10:00:02Z"),
                )
            self.assertEqual(resolver_calls[0]["user_id"], "test-user")
            self.assertTrue(result["success"], result)
            self.assertTrue(result["persisted"])
            self.assertFalse(result["forecast_accuracy_confirmed"])
            self.assertTrue(result["target_contract_compatibility"]["structurally_compatible"])
            archived = DailyForecastRepository(Path(tmp) / "data").get_snapshot(
                result["forecast"]["forecast_id"])
            self.assertEqual(archived["input_evidence_ref"]["request_id"], "market-fetch-1")
            ref = archived["input_evidence_ref"]
            self.assertEqual(ref["source_sha256"], "b" * 64)
            self.assertEqual(ref["feature_sha256"], "c" * 64)
            self.assertEqual(ref["adjustment_definition_sha256"], "d" * 64)
            self.assertEqual(ref["input_calendar_sha256"], "e" * 64)
            self.assertEqual(ref["target_calendar_sha256"], evidence["target_calendar"]["calendar_sha256"])
            self.assertEqual(ref["source_received_at"], candidate["received_at"])
            self.assertEqual(ref["persisted_range_input_sha256"], candidate["input_sha256"])
            self.assertEqual(ref["p1_input_contract_sha256"], archived["input_ref"]["input_hash"])
            self.assertEqual(
                archived["model_input_snapshot"]["sha256"],
                archived["input_ref"]["model_input_snapshot_sha256"],
            )
            self.assertEqual(len(archived["model_input_snapshot"]["records"]), 22)
            self.assertEqual(archived["model_ref"]["implementation_hash_status"], "provided")
            expected_model_hash = hashlib.sha256(
                Path(str(daily_forecast_module.__file__)).read_bytes()
            ).hexdigest()
            self.assertEqual(archived["model_ref"]["implementation_hash"], expected_model_hash)
            self.assertEqual(archived["target_contract"]["target_resolution"], "confirmed")
            self.assertFalse(archived["input_admission"]["forecast_accuracy_confirmed"])
            self.assertEqual(archived["generated_at"], "2026-11-03T10:00:02+00:00")
            self.assertGreater(
                datetime.fromisoformat(archived["generated_at"]),
                datetime.fromisoformat(evidence["decision_cutoff"].replace("Z", "+00:00")),
            )


if __name__ == "__main__":
    unittest.main()
