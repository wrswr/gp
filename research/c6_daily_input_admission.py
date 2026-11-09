"""Fail-closed gate for admitting a daily input to a formal C6 forecast.

This module is deliberately pure: callers must resolve the source contract and
signed provenance from trusted server-side storage. Never pass these fields
from an HTTP request body. The gate reports readiness; it does not fetch data,
write snapshots, or assert forecast quality.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import re
from typing import Any, Mapping
from zoneinfo import ZoneInfo


GATE_SCHEMA_VERSION = "lumo-c6-daily-input-admission-v1"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_PRICE_BASES = {"raw", "qfq", "hfq"}


def _parse_instant(value: Any, field: str) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _calendar_hash(session_dates: list[str]) -> str:
    payload = json.dumps(session_dates, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def assess_daily_input_admission(
    candidate: Mapping[str, Any],
    source_contract: Mapping[str, Any] | None,
    evidence: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Return whether a server-resolved daily input meets the formal P3 gate.

    A caller may use ``admitted`` only after obtaining candidate, contract, and
    evidence from trusted server-side repositories. Any missing evidence keeps
    the result closed. Even ``admitted=true`` means input readiness only; it
    does not confirm forecast accuracy.
    """
    candidate = candidate if isinstance(candidate, Mapping) else {}
    contract = source_contract if isinstance(source_contract, Mapping) else {}
    evidence = evidence if isinstance(evidence, Mapping) else {}
    reasons: list[str] = []

    if candidate.get("frequency") != "1d":
        reasons.append("daily_frequency_required")
    if candidate.get("completeness") != "complete":
        reasons.append("complete_daily_range_required")
    if candidate.get("provisional") is not False:
        reasons.append("completed_bars_required")
    if candidate.get("data_stale") is not False:
        reasons.append("fresh_input_required")
    basis = candidate.get("price_adjustment")
    if basis not in _PRICE_BASES:
        reasons.append("price_adjustment_basis_unverified")
    if not _HASH_RE.fullmatch(str(candidate.get("input_sha256") or "")):
        reasons.append("input_hash_missing_or_invalid")

    source_id = candidate.get("source_id")
    if not isinstance(source_id, str) or not source_id.strip():
        reasons.append("source_id_missing")
    if contract.get("source_id") != source_id:
        reasons.append("source_contract_source_mismatch")
    if contract.get("dataset") != "ohlcv_daily":
        reasons.append("source_contract_dataset_mismatch")
    version = candidate.get("source_contract_version")
    if not isinstance(version, str) or not version.strip():
        reasons.append("source_contract_version_missing")
    if contract.get("contract_version") != version:
        reasons.append("source_contract_version_mismatch")
    if contract.get("capability_status") != "available":
        reasons.append("source_capability_not_verified_available")
    if contract.get("permission_status") != "verified" or not contract.get("evidence_ref"):
        reasons.append("source_permission_or_evidence_unverified")
    if contract.get("event_time_semantics") != "daily_bar_date":
        reasons.append("source_event_time_semantics_unverified")
    if contract.get("receipt_time_semantics") != "system_observed_only":
        reasons.append("source_receipt_time_semantics_unverified")
    if contract.get("adjustment_basis") != basis:
        reasons.append("source_adjustment_basis_mismatch")
    checked_at = _parse_instant(contract.get("checked_at"), "checked_at")
    if checked_at is None:
        reasons.append("source_contract_check_time_missing")

    cutoff = _parse_instant(evidence.get("decision_cutoff"), "decision_cutoff")
    if cutoff is None:
        reasons.append("decision_cutoff_missing_or_timezone_naive")
    elif checked_at is not None and checked_at > cutoff:
        reasons.append("source_contract_checked_after_decision_cutoff")
    valid_until = _parse_instant(contract.get("valid_until"), "valid_until")
    if valid_until is None:
        reasons.append("source_contract_validity_window_missing")
    elif cutoff is not None and valid_until < cutoff:
        reasons.append("source_contract_expired_at_decision_cutoff")
    received = _parse_instant(candidate.get("received_at"), "received_at")
    if received is None:
        reasons.append("system_received_at_missing_or_timezone_naive")
    elif cutoff is not None and received > cutoff:
        reasons.append("input_received_after_decision_cutoff")
    as_of_raw = candidate.get("data_as_of")
    try:
        as_of = date.fromisoformat(str(as_of_raw))
    except (TypeError, ValueError):
        as_of = None
        reasons.append("input_data_as_of_invalid")
    cutoff_shanghai = cutoff.astimezone(ZoneInfo("Asia/Shanghai")) if cutoff is not None else None
    if as_of is not None and cutoff_shanghai is not None and as_of > cutoff_shanghai.date():
        reasons.append("input_event_after_decision_cutoff")

    for field in ("adjustment_definition_sha256", "source_sha256", "feature_sha256"):
        if not _HASH_RE.fullmatch(str(evidence.get(field) or "")):
            reasons.append(f"{field}_missing_or_invalid")
    if evidence.get("source_evidence_signature_verified") is not True:
        reasons.append("source_evidence_signature_unverified")
    if evidence.get("identity_context_verified") is not True:
        reasons.append("request_identity_context_unverified")
    if evidence.get("input_freshness_verified") is not True:
        reasons.append("input_freshness_unverified")

    calendar = evidence.get("calendar")
    if not isinstance(calendar, Mapping) or calendar.get("verified") is not True:
        reasons.append("exchange_calendar_unverified")
    else:
        sessions = calendar.get("session_dates")
        observed = candidate.get("session_dates")
        if (not isinstance(sessions, list) or not sessions
                or any(not isinstance(day, str) for day in sessions)):
            reasons.append("calendar_sessions_missing")
        else:
            try:
                parsed_sessions = [date.fromisoformat(day).isoformat() for day in sessions]
            except ValueError:
                parsed_sessions = []
            if parsed_sessions != sorted(set(parsed_sessions)) or parsed_sessions != sessions:
                reasons.append("calendar_sessions_invalid_or_unsorted")
            if calendar.get("calendar_sha256") != _calendar_hash(sessions):
                reasons.append("calendar_hash_mismatch")
            if observed != sessions:
                reasons.append("observed_sessions_do_not_match_calendar")
        if not calendar.get("evidence_ref"):
            reasons.append("calendar_evidence_reference_missing")

    available_at = evidence.get("feature_available_at")
    if not isinstance(available_at, Mapping) or not available_at:
        reasons.append("feature_availability_evidence_missing")
    else:
        for name, value in available_at.items():
            instant = _parse_instant(value, f"feature_available_at.{name}")
            if instant is None:
                reasons.append("feature_available_at_invalid")
                break
            if cutoff is not None and instant > cutoff:
                reasons.append("feature_available_after_decision_cutoff")
                break

    reasons = sorted(set(reasons))
    return {
        "schema_version": GATE_SCHEMA_VERSION,
        "admitted": not reasons,
        "status": "input_ready_not_accuracy_confirmed" if not reasons else "not_confirmed",
        "reasons": reasons,
        "forecast_accuracy_confirmed": False,
        "requires_server_resolved_evidence": True,
    }
