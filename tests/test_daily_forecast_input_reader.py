from datetime import datetime
import hashlib
import json
import sqlite3
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from data_store.schema import migrate
from data_store.source_contract_repo import upsert_contract
from data_store.daily_forecast_input_reader import read_local_daily_input
from data_store import daily_forecast_input_reader as reader_module


SHANGHAI = ZoneInfo("Asia/Shanghai")


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _evidence():
    sessions = ["2026-11-02"]
    signed_contract = {
        "source_id": "sina", "dataset": "ohlcv_daily",
        "contract_version": "reviewed-source-v1", "capability_status": "available",
        "permission_status": "verified", "event_time_semantics": "daily_bar_date",
        "receipt_time_semantics": "system_observed_only", "adjustment_basis": "qfq",
        "evidence_ref": "test://source-review", "checked_at": "2026-11-03T15:00:00+08:00",
        "valid_until": "2026-12-03T15:00:00+08:00",
    }
    return {
        "source_contract_version": "reviewed-source-v1",
        "signed_source_contract": signed_contract,
        "decision_cutoff": "2026-11-03T16:00:00+08:00",
        "adjustment_definition_sha256": "a" * 64,
        "source_sha256": "b" * 64,
        "feature_sha256": "c" * 64,
        "source_evidence_signature_verified": True,
        "identity_context_verified": True,
        "input_freshness_verified": True,
        "max_input_age_seconds": 86400,
        "session_closed_verified": True,
        "calendar": {
            "verified": True,
            "session_dates": sessions,
            "calendar_sha256": _hash(sessions),
            "evidence_ref": "test://calendar",
        },
        "feature_available_at": {"daily_ohlcv": "2026-11-03T15:30:00+08:00"},
    }


class DailyForecastInputReaderTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        migrate(self.conn)
        upsert_contract(
            self.conn, source_id="sina", dataset="ohlcv_daily",
            contract_version="reviewed-source-v1", capability_status="available",
            permission_status="verified", event_time_semantics="daily_bar_date",
            receipt_time_semantics="system_observed_only", adjustment_basis="qfq",
            evidence_ref="test://source-review", checked_at="2026-11-03T15:00:00+08:00",
            valid_until="2026-12-03T15:00:00+08:00",
        )
        self._insert_range()

    def tearDown(self):
        self.conn.close()

    def _insert_range(self):
        code = "600000.SH"
        request_id = "request-1"
        received = "2026-11-03T15:30:00+08:00"
        values = {"open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
                  "volume": 100.0, "amount": 1000.0}
        self.conn.execute(
            """INSERT INTO market_data_fetch_range
               (request_id,dataset,instrument,frequency,requested_start,requested_end,
                source_id,adjustment_basis,coverage_status,row_count,recorded_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (request_id, "ohlcv", code, "1d", "2026-11-02", "2026-11-02",
             "sina", "qfq", "provider_returned", 1, received),
        )
        self.conn.execute(
            """INSERT INTO market_data_fetch_attempt
               (request_id,dataset,instrument,frequency,requested_start,requested_end,
                source_id,status,started_at,finished_at,row_count,error_class,selected,adjustment_basis)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (request_id, "ohlcv", code, "1d", "2026-11-02", "2026-11-02", "sina",
             "returned", received, received, 1, None, 1, "qfq"),
        )
        self.conn.execute(
            """INSERT INTO market_data_observation
               (dataset,instrument,frequency,event_at,source_id,adjustment_basis,
                source_contract_version,received_at,recorded_at,payload_hash,
                open,high,low,close,volume,amount)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("ohlcv", code, "1d", "2026-11-02 15:00:00", "sina", "qfq",
             "daily-ohlcv-v1", received, received, _hash(values), values["open"],
             values["high"], values["low"], values["close"], values["volume"], values["amount"]),
        )
        self.conn.commit()

    def _read(self, evidence=None):
        return read_local_daily_input(
            self.conn, code="600000.SH", requested_start="2026-11-02",
            requested_end="2026-11-02", evidence=evidence if evidence is not None else _evidence(),
            now=datetime(2026, 11, 3, 17, 0, tzinfo=SHANGHAI),
        )

    def test_exact_range_admitted_only_with_signed_server_evidence(self):
        before = self.conn.total_changes
        result = self._read()
        self.assertTrue(result["admission"]["admitted"])
        self.assertEqual(result["status"], "input_ready_not_accuracy_confirmed")
        self.assertEqual(result["storage_schema_version"], "daily-ohlcv-v1")
        self.assertEqual(result["source_contract_version"], "reviewed-source-v1")
        self.assertEqual(len(result["records"]), 1)
        self.assertEqual(self.conn.total_changes, before)

    def test_missing_signed_evidence_withholds_rows(self):
        result = self._read({"source_contract_version": "reviewed-source-v1"})
        self.assertFalse(result["admission"]["admitted"])
        self.assertIsNone(result["records"])
        self.assertEqual(result["admission"]["reasons"],
                         ["persisted_source_contract_does_not_match_signed_evidence"])

    def test_payload_tampering_fails_before_admission(self):
        self.conn.execute(
            "UPDATE market_data_observation SET close=? WHERE instrument=?",
            (11.0, "600000.SH"),
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertIsNone(result["records"])
        self.assertEqual(result["admission"]["reasons"], ["persisted_observation_hash_mismatch"])

    def test_missing_contract_withholds_rows(self):
        result = self._read({**_evidence(), "source_contract_version": "not-reviewed"})
        self.assertFalse(result["admission"]["admitted"])
        self.assertIsNone(result["records"])
        self.assertEqual(result["admission"]["reasons"], ["source_contract_missing"])

    def test_persisted_contract_drift_from_signed_evidence_withholds_rows(self):
        self.conn.execute(
            "UPDATE data_source_contract SET evidence_ref='test://drifted' WHERE contract_version=?",
            ("reviewed-source-v1",),
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertIsNone(result["records"])
        self.assertEqual(result["admission"]["reasons"],
                         ["persisted_source_contract_does_not_match_signed_evidence"])

    def test_range_denominator_mismatch_fails_closed(self):
        self.conn.execute("UPDATE market_data_fetch_range SET row_count=2 WHERE request_id='request-1'")
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertEqual(result["admission"]["reasons"], ["persisted_observation_count_mismatch"])

    def test_declared_input_larger_than_memory_bound_is_rejected_before_read(self):
        self.conn.execute(
            "UPDATE market_data_fetch_range SET row_count=? WHERE request_id='request-1'",
            (reader_module.MAX_DAILY_INPUT_BARS + 1,),
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertIsNone(result["records"])
        self.assertEqual(result["admission"]["reasons"], ["daily_input_range_exceeds_max_bars"])

    def test_observation_overflow_is_caught_even_when_receipt_count_is_lied_about(self):
        self.conn.execute(
            "INSERT INTO market_data_observation "
            "(dataset,instrument,frequency,event_at,source_id,adjustment_basis,"
            "source_contract_version,received_at,recorded_at,payload_hash,"
            "open,high,low,close,volume,amount) "
            "SELECT dataset,instrument,frequency,'2026-11-02 15:00:01',source_id,"
            "adjustment_basis,source_contract_version,received_at,recorded_at,"
            "payload_hash,open,high,low,close,volume,amount "
            "FROM market_data_observation WHERE instrument='600000.SH'"
        )
        with patch.object(reader_module, "MAX_DAILY_INPUT_BARS", 1):
            result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertIsNone(result["records"])
        self.assertEqual(result["admission"]["reasons"], ["daily_input_range_exceeds_max_bars"])

    def test_row_reader_uses_fetchmany_and_enforces_result_limit(self):
        class Cursor:
            description = (("value",),)

            def __init__(self):
                self.rows = [(1,), (2,), (3,)]

            def fetchmany(self, count):
                batch, self.rows = self.rows[:count], self.rows[count:]
                return batch

            def fetchall(self):
                raise AssertionError("unbounded fetchall must not be used")

        class Connection:
            def execute(self, *_args):
                return Cursor()

        with self.assertRaises(reader_module._ReadLimitExceeded):
            reader_module._rows_as_dicts(Connection(), "SELECT value", (), max_rows=2)

    def test_selected_attempt_must_match_exact_fetch_range(self):
        self.conn.execute(
            "UPDATE market_data_fetch_attempt SET requested_end='2026-11-03' WHERE request_id='request-1'"
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertEqual(result["admission"]["reasons"], ["selected_fetch_attempt_mismatch"])
        self.assertIsNone(result["records"])

    def test_selected_attempt_receipt_must_match_observations(self):
        self.conn.execute(
            "UPDATE market_data_fetch_attempt SET finished_at='2026-11-03T15:31:00+08:00' WHERE request_id='request-1'"
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertEqual(result["admission"]["reasons"], ["selected_fetch_attempt_mismatch"])
        self.assertIsNone(result["records"])

    def test_unselected_attempt_scope_mismatch_fails_closed(self):
        self.conn.execute(
            """INSERT INTO market_data_fetch_attempt
               (request_id,dataset,instrument,frequency,requested_start,requested_end,
                source_id,status,started_at,finished_at,row_count,error_class,selected,adjustment_basis)
               VALUES('request-1','ohlcv','000001.SZ','1d','2026-11-02','2026-11-02',
                      'fallback','error','2026-11-03T15:30:00+08:00',
                      '2026-11-03T15:30:01+08:00',0,'Timeout',0,'qfq')"""
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertEqual(result["admission"]["reasons"], ["selected_fetch_attempt_mismatch"])
        self.assertIsNone(result["records"])

    def test_unselected_attempt_denominator_is_bound_into_input_hash(self):
        original = self._read()
        self.assertTrue(original["admission"]["admitted"])
        self.conn.execute(
            """INSERT INTO market_data_fetch_attempt
               (request_id,dataset,instrument,frequency,requested_start,requested_end,
                source_id,status,started_at,finished_at,row_count,error_class,selected,adjustment_basis)
               VALUES('request-1','ohlcv','600000.SH','1d','2026-11-02','2026-11-02',
                      'fallback','empty_or_unavailable','2026-11-03T15:29:00+08:00',
                      '2026-11-03T15:29:01+08:00',0,'NoData',0,'qfq')"""
        )
        updated = self._read()
        self.assertTrue(updated["admission"]["admitted"])
        self.assertNotEqual(original["candidate"]["input_sha256"], updated["candidate"]["input_sha256"])

    def test_future_decision_cutoff_fails_closed(self):
        evidence = _evidence()
        evidence["decision_cutoff"] = "2026-11-04T16:00:00+08:00"
        result = read_local_daily_input(
            self.conn, code="600000.SH", requested_start="2026-11-02",
            requested_end="2026-11-02", evidence=evidence,
            now=datetime(2026, 11, 3, 17, 0, tzinfo=SHANGHAI),
        )
        self.assertFalse(result["admission"]["admitted"])
        self.assertIsNone(result["records"])
        self.assertEqual(result["admission"]["reasons"], ["decision_cutoff_in_future"])

    def test_received_input_outside_signed_freshness_window_is_withheld(self):
        received = "2026-11-01T15:30:00+08:00"
        self.conn.execute(
            "UPDATE market_data_observation SET received_at=? WHERE instrument=?",
            (received, "600000.SH"),
        )
        self.conn.execute(
            "UPDATE market_data_fetch_attempt SET started_at=?, finished_at=? WHERE request_id='request-1'",
            (received, received),
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertIn("fresh_input_required", result["admission"]["reasons"])
        self.assertIsNone(result["records"])

    def test_future_received_input_is_withheld(self):
        received = "2026-11-04T15:30:00+08:00"
        self.conn.execute(
            "UPDATE market_data_observation SET received_at=? WHERE instrument=?",
            (received, "600000.SH"),
        )
        self.conn.execute(
            "UPDATE market_data_fetch_attempt SET started_at=?, finished_at=? WHERE request_id='request-1'",
            (received, received),
        )
        result = self._read()
        self.assertFalse(result["admission"]["admitted"])
        self.assertIn("fresh_input_required", result["admission"]["reasons"])
        self.assertIsNone(result["records"])

    def test_v30_database_migration_adds_contract_validity_window(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version,applied_at) VALUES(30,'fixture')")
        conn.execute("CREATE TABLE data_source_contract(source_id TEXT, dataset TEXT, contract_version TEXT)")
        # v31 adds the validity window; current schema also applies the
        # subsequent intraday audit/completeness migration in the same pass.
        self.assertEqual(migrate(conn), 32)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(data_source_contract)")}
        self.assertIn("valid_until", columns)
        conn.close()


if __name__ == "__main__":
    unittest.main()
