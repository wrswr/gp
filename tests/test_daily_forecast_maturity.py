"""Synthetic contract tests for C6 EOD label maturity; no provider calls."""
from __future__ import annotations

from copy import deepcopy
import tempfile
import unittest
from pathlib import Path

from data_store.daily_forecast_maturity import mature_daily_forecast_labels


DAY = "2026-11-20"


def _manifest() -> dict:
    return {
        "schema_version": "eod-snapshot-v1",
        "snapshot_id": "fixture-eod-snapshot",
        "immutable": True,
        "anchor_date": DAY,
        "created_at": "2026-11-20T09:15:00+00:00",
        "source_id": "multi_source",
        "source_contract_id": "fixture-contract",
        "source_revision": "fixture-revision-1",
        "adjustment_version": "raw",
        "calendar_sha256": "a" * 64,
        "input_sha256": "b" * 64,
        "permission_status": "verified",
        "required_fields_status": "ready",
        "coverage": {"status": "ready"},
        "status": "ready",
    }


def _bar(code: str, exchange: str, **overrides) -> dict:
    row = {
        "ts_code": f"{code}.{exchange}",
        "trade_date": DAY,
        "close": 101.25,
        "source_id": "baostock",
        "source_contract_id": "baostock-daily-v1",
        "adjustment_basis": "raw",
        "adjustment_contract": {
            "adjustment_mode": "raw",
            "basis_reference_status": "known",
            "basis_reference": "unadjusted",
        },
    }
    row.update(overrides)
    return row


def _entry(code: str, exchange: str, due_horizon: int = 1,
           current_due_label: dict | None = None) -> dict:
    horizons = []
    labels = []
    for horizon in (1, 2, 3):
        target = DAY if horizon == due_horizon else f"2026-11-{20 + horizon:02d}"
        horizons.append({"horizon_sessions": horizon, "target_date": target})
        if horizon == due_horizon and current_due_label is not None:
            labels.append(deepcopy(current_due_label))
        else:
            labels.append({
                "horizon_sessions": horizon,
                "target_date": target,
                "label_state": "pending",
                "version": 0,
                "reason_codes": ["awaiting_target_maturity"],
            })
    return {
        "snapshot": {
            "forecast_id": f"forecast-{code}-{due_horizon}",
            "code": code,
            "exchange": exchange,
            "input_ref": {"price_adjustment": "raw"},
            "anchor": {"price": 100.0},
            "horizon_results": horizons,
        },
        "latest_labels": labels,
    }


class _MemoryForecastRepository:
    def __init__(self, entries: list[dict], total: int | None = None):
        self.entries = entries
        self.total = len(entries) if total is None else total
        self.list_calls = 0
        self.appended: list[tuple[str, dict]] = []

    def list_forecasts_with_scope(self, *, limit: int):
        self.list_calls += 1
        return {"entries": self.entries, "total_validated_forecasts": self.total}

    def append_label(self, forecast_id: str, event: dict):
        self.appended.append((forecast_id, deepcopy(event)))
        entry = next(row for row in self.entries
                     if row["snapshot"]["forecast_id"] == forecast_id)
        label = deepcopy(event)
        label["forecast_id"] = forecast_id
        labels = entry["latest_labels"]
        labels[:] = [row for row in labels
                     if row.get("horizon_sessions") != event["horizon_sessions"]]
        labels.append(label)
        return {"status": "appended", "label_event_id": event["label_event_id"],
                "version": event["version"]}


class DailyForecastMaturityTests(unittest.TestCase):
    def _run(self, repository, rows, *, result_status="ready", manifest=None,
             reader=None, total_limit=10000):
        manifest = _manifest() if manifest is None else manifest
        with tempfile.TemporaryDirectory() as temp_dir:
            manifest_path = Path(temp_dir) / "manifest.json"
            manifest_path.write_text("synthetic immutable manifest\n", encoding="utf-8")
            snapshot_reader = reader or (
                lambda path, require_status: {"manifest": manifest, "rows": rows,
                                              "raw_path": str(Path(temp_dir) / "daily.json")}
            )
            return mature_daily_forecast_labels(
                DAY,
                result_status=result_status,
                result_manifest=manifest,
                manifest_path=manifest_path,
                repository=repository,
                snapshot_reader=snapshot_reader,
                forecast_limit=total_limit,
            )

    def test_matures_horizons_one_two_three_and_is_idempotent(self):
        entries = [_entry(f"00000{n}", "SZ", due_horizon=n) for n in (1, 2, 3)]
        repo = _MemoryForecastRepository(entries)
        rows = [_bar(f"00000{n}", "SZ") for n in (1, 2, 3)]

        first = self._run(repo, rows)
        second = self._run(repo, rows)

        self.assertEqual(first["matured"], 3)
        self.assertEqual(first["due_labels"], 3)
        self.assertEqual(second["unchanged"], 3)
        self.assertEqual(len(repo.appended), 3)
        for _, event in repo.appended:
            self.assertEqual(event["label_state"], "mature")
            self.assertIn("row_sha256", event["source"])
            self.assertEqual(event["source"]["source_complete_through_date"], DAY)

    def test_persisted_pending_label_is_superseded_when_target_matures(self):
        pending = {
            "horizon_sessions": 1, "target_date": DAY, "label_state": "pending",
            "version": 1, "label_event_id": "pending-event-1",
            "reason_codes": ["awaiting_target_bar"],
        }
        repo = _MemoryForecastRepository([_entry("000001", "SZ", current_due_label=pending)])

        result = self._run(repo, [_bar("000001", "SZ")])

        event = repo.appended[0][1]
        self.assertEqual(result["matured"], 1)
        self.assertEqual(event["version"], 2)
        self.assertEqual(event["supersedes"], "pending-event-1")

    def test_non_ready_w0_or_permission_gate_does_not_read_or_write_labels(self):
        repo = _MemoryForecastRepository([_entry("000001", "SZ")])
        result = self._run(repo, [_bar("000001", "SZ")], result_status="blocked_permission")
        self.assertEqual(result["status"], "held")
        self.assertEqual(result["reason_codes"], ["eod_result_not_ready"])
        self.assertEqual(repo.list_calls, 0)
        self.assertEqual(repo.appended, [])

    def test_hash_or_manifest_read_failure_keeps_labels_pending(self):
        repo = _MemoryForecastRepository([_entry("000001", "SZ")])

        def reject_read(_path, *, require_status):
            self.assertEqual(require_status, "ready")
            raise ValueError("synthetic raw hash mismatch")

        result = self._run(repo, [_bar("000001", "SZ")], reader=reject_read)
        self.assertEqual(result["status"], "held")
        self.assertEqual(result["reason_codes"], ["snapshot_verification_failed"])
        self.assertEqual(repo.list_calls, 0)
        self.assertEqual(repo.appended, [])

    def test_missing_duplicate_identity_adjustment_and_invalid_close_are_explicit(self):
        scenarios = [
            ([], "missing", "target_bar_not_in_ready_batch"),
            ([_bar("000001", "SZ"), _bar("000001", "SZ")],
             "ambiguous", "duplicate_target_bars"),
            ([_bar("000001", "SH")], "unavailable", "forecast_security_identity_mismatch"),
            ([_bar("000001", "BJ")], "unavailable", "forecast_security_identity_unconfirmed"),
            ([_bar("000001", "SZ", adjustment_basis="qfq",
                   adjustment_contract={"adjustment_mode": "qfq"})],
             "unavailable", "price_adjustment_mismatch_or_unconfirmed"),
            ([_bar("000001", "SZ", close="NaN")],
             "unavailable", "target_close_invalid"),
        ]
        for rows, expected_state, expected_reason in scenarios:
            with self.subTest(expected_state=expected_state, expected_reason=expected_reason):
                repo = _MemoryForecastRepository([_entry("000001", "SZ")])
                result = self._run(repo, rows)
                self.assertEqual(len(repo.appended), 1)
                event = repo.appended[0][1]
                self.assertEqual(event["label_state"], expected_state)
                self.assertEqual(event["reason_codes"], [expected_reason])
                self.assertEqual(result[expected_state], 1)

    def test_conflicting_permission_or_coverage_manifest_fails_closed(self):
        for field, value in (("permission_status", "unknown"),
                             ("required_fields_status", "partial")):
            with self.subTest(field=field):
                manifest = _manifest()
                manifest[field] = value
                repo = _MemoryForecastRepository([_entry("000001", "SZ")])
                result = self._run(repo, [_bar("000001", "SZ")], manifest=manifest)
                self.assertEqual(result["status"], "held")
                self.assertEqual(result["reason_codes"], ["eod_manifest_gate_not_ready"])
                self.assertEqual(repo.appended, [])

    def test_archive_limit_truncation_does_not_partially_label(self):
        repo = _MemoryForecastRepository([_entry("000001", "SZ")], total=2)
        result = self._run(repo, [_bar("000001", "SZ")], total_limit=1)
        self.assertEqual(result["status"], "incomplete_scan")
        self.assertEqual(result["forecast_total"], 2)
        self.assertEqual(repo.appended, [])


if __name__ == "__main__":
    unittest.main()

