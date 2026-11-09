"""Fail-closed reader for aggregate-only C6 F3 source evidence."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


SUMMARY_SHA256 = "cf4656c779d740147b6295bf9ca12d0b6f982c30db2e64531f1413b8fbda6f74"
R05_RAW_AUDIT_SHA256 = "62951d684852505f7e2f1a8717c16864830e8c74403fe56a5c5a6f3ab4c7fde4"
R05_MANIFEST_SHA256 = "782d44e4b6502ca06aba0530e81ac55c4f407e36141d81e9cf47848cffd3456f"
RUNNER_RESULT_SHA256 = "cf513889711a2b2af4e42827ab58adfd8aa5ceafaad7f2c2a0e547b84437d3bd"
RUNNER_RECEIPT_SHA256 = "6550e4a8bfe2014511d8a8b6fd60982e1472fd628b7f084f835ad631c9fd5cef"
SUMMARY_RELATIVE_PATH = Path("data_store") / "c6_f3_evidence_summary.json"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def load_c6_f3_evidence_summary(project_root: str | Path) -> dict[str, Any]:
    """Load a hash-pinned aggregate audit without opening raw market data."""
    path = Path(project_root).resolve() / SUMMARY_RELATIVE_PATH
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SUMMARY_SHA256:
        raise ValueError("c6_f3_evidence_summary_integrity_mismatch")

    payload = json.loads(raw.decode("utf-8"))
    if payload.get("schema") != "lumo-c6-f3-evidence-summary-v2":
        raise ValueError("c6_f3_evidence_summary_schema_unsupported")
    if payload.get("formal_f3_acceptance") != "not_accepted":
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if payload.get("effect_status") != "not_confirmed":
        raise ValueError("c6_f3_evidence_summary_contract_invalid")

    scope = payload.get("scope")
    if not isinstance(scope, dict):
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if scope.get("bar_artifacts") != {"completed": 5252, "expected": 5252}:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if scope.get("sampled_securities") != 100 or scope.get("sessions") != 261:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if scope.get("coverage_rows") != 26100:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if scope.get("observed_bar_rows") != 25734 or scope.get("missing_member_bars") != 0:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if scope.get("outside_provider_snapshot_rows") != 366:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if scope.get("snapshot_membership_mismatches") != 0:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")

    latest = scope.get("latest_snapshot")
    if not isinstance(latest, dict) or latest.get("date") != "2026-11-04" or latest.get("rows") != 7448:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if not _SHA256_RE.fullmatch(str(latest.get("sha256", ""))):
        raise ValueError("c6_f3_evidence_summary_contract_invalid")

    categories = payload.get("adjustments_and_events", {}).get("reconciled_factor_date_categories", {})
    if categories != {
        "cash_dividend_ex_dates": 3,
        "restructuring_or_capital_conversion_resumptions": 2,
        "initial_listings": 2,
    }:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")

    gates = payload.get("gates")
    if not isinstance(gates, dict) or gates.get("formal_f3_acceptance") != "not_accepted":
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if gates.get("prospective_forecast_effect") != "not_confirmed":
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    for key in (
        "provider_data_use_rights",
        "historical_point_in_time_completeness",
        "provider_publication_or_knowledge_time",
        "complete_corporate_action_and_revision_ledger",
    ):
        if not isinstance(gates.get(key), str) or not gates[key]:
            raise ValueError("c6_f3_evidence_summary_contract_invalid")

    runner = payload.get("runner_execution")
    expected_runner_keys = {
        "status", "run_id", "qlib_version", "forecast_expected", "forecast_verified",
        "result_sha256", "receipt_sha256", "acceptance_status", "effect_status",
        "trading_artifacts_allowed",
    }
    if not isinstance(runner, dict) or set(runner) != expected_runner_keys:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    if (runner.get("status") != "execution_verified"
            or not isinstance(runner.get("run_id"), str)
            or not re.fullmatch(r"c6-r05-f3-[a-f0-9]{32}", runner["run_id"])
            or runner.get("qlib_version") != "0.9.7"
            or isinstance(runner.get("forecast_expected"), bool)
            or not isinstance(runner.get("forecast_expected"), int)
            or isinstance(runner.get("forecast_verified"), bool)
            or not isinstance(runner.get("forecast_verified"), int)
            or runner.get("forecast_expected") != 3866
            or runner.get("forecast_verified") != 3866
            or runner.get("acceptance_status") != "not_accepted"
            or runner.get("effect_status") != "not_confirmed"
            or runner.get("trading_artifacts_allowed") is not False
            or runner.get("result_sha256") != RUNNER_RESULT_SHA256
            or runner.get("receipt_sha256") != RUNNER_RECEIPT_SHA256
            or gates.get("r05_qlib_runner_execution") != "execution_verified"):
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    for key in ("result_sha256", "receipt_sha256"):
        if not isinstance(runner.get(key), str) or not _SHA256_RE.fullmatch(runner[key]):
            raise ValueError("c6_f3_evidence_summary_contract_invalid")
    evidence = payload.get("evidence")
    if not isinstance(evidence, list):
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    matching_runner_evidence = any(
        isinstance(item, dict)
        and item.get("report") == "C6_F3_R05_QLIB_RUN_CLOSEOUT_RUN59_20261107.md"
        and item.get("run_id") == runner["run_id"]
        and item.get("result_sha256") == runner["result_sha256"]
        and item.get("receipt_sha256") == runner["receipt_sha256"]
        for item in evidence
    )
    if not matching_runner_evidence:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")

    raw_audit = payload.get("raw_intake_audit")
    expected_raw_audit = {
        "audit_run": "run-72",
        "audit_status": "passed_for_selected_exploratory_scope",
        "audit_report": "C6_F3_R05_FULL_SCOPE_REQUEST_IDENTITY_AUDIT_RUN72_20261107.md",
        "audit_report_sha256": R05_RAW_AUDIT_SHA256,
        "manifest_sha256": R05_MANIFEST_SHA256,
        "request_start": "2025-10-01",
        "request_end": "2026-11-04",
        "checked_artifacts": 5815,
        "bar_instrument_files": 5252,
        "bar_rows": 1355877,
        "universe_snapshots": 261,
        "universe_snapshot_rows": 1880509,
        "same_date_membership_gaps": 0,
        "factor_sample_files": 100,
        "factor_rows": 106,
        "dividend_artifacts": 200,
        "dividend_rows": 173,
        "coverage_note": "5252 lexicographically selected SH-format symbols capped by max-instruments; universe snapshots retain provider-returned SH/SZ-format rows only; no source knowledge-time or rights proof",
        "provider_data_use_rights": "not_independently_confirmed",
        "historical_point_in_time_completeness": "not_proven",
        "provider_publication_or_knowledge_time": "not_provided",
        "formal_f3_acceptance": "not_accepted",
        "prospective_forecast_effect": "not_confirmed",
    }
    if raw_audit != expected_raw_audit:
        raise ValueError("c6_f3_evidence_summary_contract_invalid")
    for key in ("audit_report_sha256", "manifest_sha256"):
        if not _SHA256_RE.fullmatch(raw_audit[key]):
            raise ValueError("c6_f3_evidence_summary_contract_invalid")

    payload["summary_sha256"] = SUMMARY_SHA256
    return payload
