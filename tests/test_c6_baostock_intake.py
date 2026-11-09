from __future__ import annotations

import csv
import gzip
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research import c6_baostock_intake as intake


BAR_FIELDS = [
    "date", "code", "open", "high", "low", "close", "preclose", "volume",
    "amount", "adjustflag", "turn", "tradestatus", "pctChg", "isST",
]
BAR_ROW = [
    "2026-10-08", "sh.600000", "9.4500", "9.7100", "9.4100", "9.7000",
    "9.4800", "115026850", "1106982193.1500", "3", "0.345400", "1",
    "2.320700", "0",
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BaoStockIntakeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.input_root = self.base / "output"
        self.input_root.mkdir()
        self.prepared_root = self.base / "prepared"
        self.prepared_root.mkdir()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _add(self, root: Path, rel: str, phase: str, fields: list[str], rows: list[list[str]],
             *, response_fields: list[str] | None = None, schema: str = "v2",
             transform: dict | None = None) -> dict:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped:
                import io
                with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream, lineterminator="\n")
                    writer.writerow(fields)
                    writer.writerows(rows)
        receipt = {
            "schema": f"c6-baostock-artifact-receipt-{schema}",
            "run_id": "fixture-run", "phase": phase, "provider": "BaoStock",
            "endpoint": f"fixture-{phase}", "params": {"day": "2026-10-08"},
            "response_fields": response_fields or fields,
            "row_count": len(rows), "byte_count": path.stat().st_size,
            "sha256": _sha(path), "relative_path": rel,
            "source_rights_status": "not_independently_confirmed",
            "source_publication_or_knowledge_time_status": "not_provided_by_this_receipt",
        }
        if schema == "v2":
            receipt["output_fields"] = fields
            receipt["transform"] = transform
        receipt_path = Path(str(path) + ".receipt.json")
        receipt_path.write_text(json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n",
                                encoding="utf-8")
        return receipt

    def _fixture(self, *, v1_universe: bool = False, include_membership: bool = True,
                 include_bar: bool = True, include_sample_selection: bool = False,
                 member_type: str = "stock") -> Path:
        root = self.input_root / "scope"
        root.mkdir()
        receipts = []
        security = self._add(root, "security_basic.csv.gz", "security_basic",
                             ["code", "code_name"], [["sh.600000", "fixture"]])
        receipts.append(security)
        receipts.append(self._add(root, "calendar.csv.gz", "calendar",
                                  ["calendar_date", "is_trading_day"], [["2026-10-08", "1"]]))
        base_fields = ["code", "code_name"]
        universe_fields = base_fields + ["security_type_lookup", "is_sh_sz_stock_code"]
        universe_rows = ([["sh.600000", "fixture", member_type, "1"]] if include_membership
                         else [["sz.000001", "other", "stock", "1"]])
        if v1_universe:
            universe = self._add(root, "universe/day=2026-10-08.csv.gz", "universe",
                                 universe_fields, universe_rows, response_fields=base_fields, schema="v1")
        else:
            universe = self._add(
                root, "universe/day=2026-10-08.csv.gz", "universe", universe_fields,
                universe_rows, response_fields=base_fields,
                transform={"id": "fixture-universe-v1", "script_sha256": "a" * 64,
                           "dependency_sha256": {"security_basic.csv.gz": security["sha256"]}},
            )
        receipts.append(universe)
        bar_rows = [BAR_ROW] if include_bar else []
        receipts.append(self._add(root, "bars/code=sh.600000.csv.gz", "bars", BAR_FIELDS, bar_rows))
        receipts.append(self._add(root, "adjustment_factors/code=sh.600000.csv.gz", "adjustment_factors",
                                  ["code", "dividOperateDate", "foreAdjustFactor"], []))
        with (root / "manifest.jsonl").open("x", encoding="utf-8", newline="") as stream:
            for receipt in receipts:
                stream.write(json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n")
        total_rows = sum(item["row_count"] for item in receipts)
        summary = {
            "schema": "c6-baostock-crawl-summary-v1", "collection_status": "complete_for_selected_scope",
            "sample_limited": True, "completed_artifacts": len(receipts), "total_rows": total_rows,
            "expected_universe_days": 1, "completed_universe_days": 1,
            "selected_symbols_for_bars_and_factors": 1,
        }
        if include_sample_selection:
            selected = ["sh.600000"]
            universe_sidecar = root / "universe/day=2026-10-08.csv.gz.receipt.json"
            summary["sample_selection"] = {
                "method": "sha256_ranked_date_snapshot_equity_sample_v1",
                "seed": "fixture-seed",
                "sample_date": "2026-10-08",
                "source_snapshot_relative_path": "universe/day=2026-10-08.csv.gz",
                "source_snapshot_sha256": universe["sha256"],
                "source_receipt_sha256": _sha(universe_sidecar),
                "source_run_id": universe["run_id"],
                "source_completed_at_utc": "2026-10-08T00:00:00Z",
                "eligible_frame_count": 1,
                "eligible_frame_sha256": "b" * 64,
                "selected_count": 1,
                "selected_codes": selected,
                "selected_codes_sha256": hashlib.sha256(b"sh.600000\n").hexdigest(),
                "selection_is_representative": False,
                "selection_note": "fixture only",
            }
        (root / "crawl_summary.json").write_text(json.dumps(summary), encoding="utf-8")
        return root

    def _run(self, source: Path, name: str = "prepared-run") -> dict:
        with (patch.object(intake, "OUTPUT_ROOT", self.input_root),
              patch.object(intake, "PREPARED_ROOT", self.prepared_root)):
            return intake.prepare_baostock_bundle(source, self.prepared_root / name)

    def test_v2_bundle_streams_rows_and_preserves_unaccepted_status(self) -> None:
        source = self._fixture()
        result = self._run(source)
        output = Path(result["output_dir"])
        self.assertEqual(result["bar_rows"], 1)
        self.assertEqual(result["expected_security_session_rows"], 1)
        self.assertEqual(result["coverage_rows"], 1)
        self.assertEqual(result["missing_member_bar_rows"], 0)
        self.assertEqual(result["source_selected_symbols"], ["sh.600000"])
        self.assertEqual(result["adjustment_factor_status"], "requested_but_empty")
        self.assertEqual(result["acceptance_status"], "not_accepted")
        self.assertEqual(result["effect_status"], "not_confirmed")
        row = json.loads((output / "bars.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(row["schema"], "c6-baostock-exploratory-bar-v1")
        self.assertEqual(row["row"]["security_id"], "CN:SSE:600000")
        self.assertEqual(row["row"]["trade_date"], "2026-10-08")
        self.assertNotIn("label", row["row"])
        self.assertEqual(row["evidence"]["pit_eligibility"], "not_proven")
        coverage = json.loads((output / "coverage.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(coverage["bar_state"], "observed")
        self.assertEqual(coverage["provider_membership_state"], "member")

    def test_deterministic_sample_selection_lineage_is_preserved(self) -> None:
        result = self._run(self._fixture(include_sample_selection=True), "sample-lineage")
        output = Path(result["output_dir"])
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["selection_method"], "sha256_ranked_date_snapshot_equity_sample_v1")
        self.assertEqual(manifest["sample_selection"]["seed"], "fixture-seed")
        self.assertEqual(manifest["sample_selection"]["sample_date"], "2026-10-08")
        self.assertFalse(manifest["sample_selection"]["selection_is_representative"])

    def test_mixed_bar_and_factor_denominators_import_only_selected_sample(self) -> None:
        source = self._fixture(include_sample_selection=True)
        extra_bar_row = BAR_ROW.copy()
        extra_bar_row[1] = "sz.000001"
        extra_bar = self._add(source, "bars/code=sz.000001.csv.gz", "bars",
                              BAR_FIELDS, [extra_bar_row])
        manifest_path = source / "manifest.jsonl"
        receipts = [json.loads(line) for line in manifest_path.read_text(
            encoding="utf-8").splitlines()]
        receipts.append(extra_bar)
        manifest_path.write_text("".join(json.dumps(item, sort_keys=True,
                                                       separators=(",", ":")) + "\n"
                                                     for item in receipts),
                                 encoding="utf-8", newline="")
        summary_path = source / "crawl_summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["expected_bar_instruments"] = 2
        summary["expected_adjustment_factor_instruments"] = 1
        summary["total_rows"] += 1
        summary["completed_artifacts"] += 1
        summary_path.write_text(json.dumps(summary), encoding="utf-8")

        result = self._run(source, "mixed-phase-denominators")
        output = Path(result["output_dir"])
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        rows = [json.loads(line) for line in (output / "bars.jsonl").read_text(
            encoding="utf-8").splitlines()]

        self.assertEqual(manifest["source_bar_artifact_count"], 2)
        self.assertEqual(manifest["expected_bar_artifact_count"], 2)
        self.assertEqual(manifest["selected_bar_artifact_count"], 1)
        self.assertEqual(manifest["source_adjustment_factor_artifact_count"], 1)
        self.assertEqual(manifest["expected_adjustment_factor_artifact_count"], 1)
        self.assertEqual(manifest["source_selected_symbols"], ["sh.600000"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["row"]["security_id"], "CN:SSE:600000")

    def test_deterministic_sample_metadata_must_match_selected_bar_codes(self) -> None:
        source = self._fixture(include_sample_selection=True)
        summary_path = source / "crawl_summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["sample_selection"]["selected_codes"] = ["sh.600001"]
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        with self.assertRaisesRegex(intake.IntakeError, "SAMPLE_SELECTION_BAR_DENOMINATOR_MISMATCH"):
            self._run(source, "sample-lineage-mismatch")

    def test_missing_bar_is_retained_in_complete_session_denominator(self) -> None:
        result = self._run(self._fixture(include_bar=False), "missing-bar")
        self.assertEqual(result["bar_rows"], 0)
        self.assertEqual(result["expected_security_session_rows"], 1)
        self.assertEqual(result["missing_member_bar_rows"], 1)
        output = Path(result["output_dir"])
        coverage = json.loads((output / "coverage.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(coverage["bar_state"], "missing")
        self.assertEqual(coverage["missing_bar_reason"], "unexplained_in_selected_provider_member_set")

    def test_v1_universe_receipt_gap_is_retained(self) -> None:
        result = self._run(self._fixture(v1_universe=True))
        self.assertEqual(result["v1_universe_receipt_lineage_gaps"],
                         ["universe/day=2026-10-08.csv.gz"])

    def test_bar_outside_dated_universe_is_rejected(self) -> None:
        source = self._fixture(include_membership=False)
        with self.assertRaisesRegex(intake.IntakeError, "BAR_CODE_NOT_IN_DATED_UNIVERSE"):
            self._run(source)

    def test_sample_selection_rejects_unclassified_security(self) -> None:
        source = self._fixture(include_sample_selection=True, member_type="unknown")
        with self.assertRaisesRegex(intake.IntakeError, "SAMPLE_SELECTION_MEMBER_NOT_EQUITY"):
            self._run(source)

    def test_sample_selection_accepts_baostock_numeric_stock_type(self) -> None:
        result = self._run(
            self._fixture(include_sample_selection=True, member_type="1"),
            "provider-numeric-stock-type",
        )
        self.assertEqual(result["source_selected_symbols"], ["sh.600000"])

    def test_sample_selection_rejects_baostock_numeric_index_type(self) -> None:
        source = self._fixture(include_sample_selection=True, member_type="2")
        with self.assertRaisesRegex(intake.IntakeError, "SAMPLE_SELECTION_MEMBER_NOT_EQUITY"):
            self._run(source, "provider-numeric-index-type")

    def test_empty_trading_day_universe_snapshot_is_rejected(self) -> None:
        source = self._fixture()
        universe = source / "universe" / "day=2026-10-08.csv.gz"
        with gzip.open(universe, "wt", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(["code", "code_name", "security_type_lookup", "is_sh_sz_stock_code"])
        # Rebuild both authenticated receipts so this specifically exercises the
        # empty trading-day snapshot check rather than the integrity checks.
        manifest = source / "manifest.jsonl"
        receipts = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
        for receipt in receipts:
            if receipt.get("relative_path") == "universe/day=2026-10-08.csv.gz":
                raw = universe.read_bytes()
                receipt["byte_count"] = len(raw)
                receipt["sha256"] = hashlib.sha256(raw).hexdigest()
                receipt["row_count"] = 0
                sidecar = universe.with_name(universe.name + ".receipt.json")
                sidecar.write_text(json.dumps(receipt, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        manifest.write_text("".join(json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n"
                                      for item in receipts), encoding="utf-8")
        with self.assertRaisesRegex(intake.IntakeError, "UNIVERSE_TRADING_DAY_SNAPSHOT_EMPTY"):
            self._run(source)

    def test_tampered_source_artifact_is_rejected(self) -> None:
        source = self._fixture()
        bar = source / "bars" / "code=sh.600000.csv.gz"
        with bar.open("ab") as stream:
            stream.write(b"tamper")
        with self.assertRaisesRegex(intake.IntakeError, "ARTIFACT_SHA256_MISMATCH"):
            self._run(source)

    def test_existing_output_is_never_overwritten(self) -> None:
        source = self._fixture()
        target = self.prepared_root / "already-there"
        target.mkdir()
        sentinel = target / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")
        with (patch.object(intake, "OUTPUT_ROOT", self.input_root),
              patch.object(intake, "PREPARED_ROOT", self.prepared_root)):
            with self.assertRaisesRegex(intake.IntakeError, "OUTPUT_ALREADY_EXISTS"):
                intake.prepare_baostock_bundle(source, target)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_output_cannot_escape_prepared_root(self) -> None:
        source = self._fixture()
        outside = self.base / "outside" / "attempt"
        with (patch.object(intake, "OUTPUT_ROOT", self.input_root),
              patch.object(intake, "PREPARED_ROOT", self.prepared_root)):
            with self.assertRaisesRegex(intake.IntakeError, "OUTPUT_PARENT_OUTSIDE_PREPARED_ROOT"):
                intake.prepare_baostock_bundle(source, outside)

    def test_rejects_non_sample_or_incomplete_collection_scope(self) -> None:
        source = self._fixture()
        summary_path = source / "crawl_summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["sample_limited"] = False
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        with self.assertRaisesRegex(intake.IntakeError, "ONLY_COMPLETE_SAMPLE_LIMITED_SCOPE_ALLOWED"):
            self._run(source)


if __name__ == "__main__":
    unittest.main()
