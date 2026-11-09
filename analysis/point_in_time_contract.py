"""Strict point-in-time contracts for historical research runs.

This module is deliberately pure: it does not fetch data, infer availability
from publication time, or make a prediction. Live scoring remains outside it.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from typing import Any

CONTRACT_VERSION = "pit-decision-v1"
HORIZONS = (1, 3, 5)
HORIZON_STATES = {"pending", "mature", "no_trade", "missing_data", "non_evaluable"}
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SECURITY_STATES = {
    "active", "listed", "suspended", "st", "delisted", "new_listing",
    "eligible", "ineligible", "limit_up", "limit_down",
}
_NONQUALIFYING_UNIVERSE_STATES = {"delisted", "ineligible"}
_NONTRADABLE_SECURITY_STATES = {"delisted", "suspended"}
_LIMIT_STATES = {"limit_up", "limit_down"}


class PointInTimeContractError(ValueError):
    """Raised when a historical decision has ambiguous time semantics."""


def parse_timestamp(value: Any) -> datetime | None:
    """Parse an ISO timestamp only when it carries an explicit UTC offset."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def timestamp_text(value: Any) -> str:
    parsed = parse_timestamp(value)
    if parsed is None:
        raise PointInTimeContractError("PIT 时间必须是带时区的 ISO-8601 时间戳。")
    return parsed.isoformat().replace("+00:00", "Z")


def validate_decision_window(decision_at: Any, feature_cutoff_at: Any) -> tuple[str, str]:
    decision = parse_timestamp(decision_at)
    cutoff = parse_timestamp(feature_cutoff_at)
    if decision is None or cutoff is None:
        raise PointInTimeContractError("decision_at 和 feature_cutoff_at 必须是带时区的 ISO-8601 时间戳。")
    if cutoff > decision:
        raise PointInTimeContractError("feature_cutoff_at 不能晚于 decision_at。")
    return timestamp_text(decision), timestamp_text(cutoff)


def build_decision_context(
    run_id: str,
    stock_code: str,
    decision_at: Any,
    feature_cutoff_at: Any,
    *,
    model_version: str,
    rule_version: str,
    input_set_hash: str | None = None,
) -> dict[str, str]:
    decision_text, cutoff_text = validate_decision_window(decision_at, feature_cutoff_at)
    run_id_text = str(run_id or "").strip()
    stock_code_text = str(stock_code or "").strip()
    model_version_text = str(model_version or "").strip()
    rule_version_text = str(rule_version or "").strip()
    if not run_id_text or not stock_code_text or not model_version_text or not rule_version_text:
        raise PointInTimeContractError("run_id、stock_code、model_version 和 rule_version 均为必填。")
    if input_set_hash is None:
        input_set_hash = hashlib.sha256(b"[]").hexdigest()
    if not _SHA256_RE.fullmatch(str(input_set_hash)):
        raise PointInTimeContractError("input_set_hash 必须是 64 位 SHA-256。")

    # decision_id identifies the decision information set, not the execution
    # run or model. Candidate and baseline versions can therefore pair on one
    # decision when they use the same cutoff and inputs.
    identity = {
        "contract_version": CONTRACT_VERSION,
        "stock_code": stock_code_text,
        "decision_at": decision_text,
        "feature_cutoff_at": cutoff_text,
        "input_set_hash": str(input_set_hash).lower(),
    }
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {
        **identity,
        "run_id": run_id_text,
        "model_version": model_version_text,
        "rule_version": rule_version_text,
        "decision_id": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def build_input_set_hash(inputs: list[dict[str, Any]] | None) -> str:
    """Hash the exact source/version/availability/content identities used."""
    normalized = []
    for item in inputs or []:
        if not isinstance(item, dict):
            normalized.append({"invalid_input": str(item)})
            continue
        first_available = parse_timestamp(item.get("first_available_at"))
        normalized.append({
            "source": str(item.get("source") or "").strip(),
            "source_version": str(item.get("source_version") or "").strip(),
            "first_available_at": first_available.isoformat().replace("+00:00", "Z") if first_available else str(item.get("first_available_at") or ""),
            "content_sha256": str(item.get("content_sha256") or "").strip().lower(),
        })
    normalized.sort(key=lambda row: json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    canonical = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def assess_input_availability(metadata: Any, feature_cutoff_at: Any) -> dict[str, Any]:
    """Require explicit source, version, first-available time, and content hash."""
    cutoff = parse_timestamp(feature_cutoff_at)
    if cutoff is None:
        return {"status": "non_evaluable", "reasons": ["invalid_feature_cutoff"]}
    if not isinstance(metadata, dict):
        return {"status": "non_evaluable", "reasons": ["missing_input_metadata"]}

    reasons: list[str] = []
    source = str(metadata.get("source") or "").strip()
    source_version = str(metadata.get("source_version") or "").strip()
    digest = str(metadata.get("content_sha256") or "").strip()
    first_available = parse_timestamp(metadata.get("first_available_at"))
    if not source:
        reasons.append("missing_source")
    if not source_version:
        reasons.append("missing_source_version")
    if not _SHA256_RE.fullmatch(digest):
        reasons.append("missing_or_invalid_content_sha256")
    if first_available is None:
        reasons.append("missing_or_invalid_first_available_at")
    elif first_available > cutoff:
        reasons.append("input_available_after_cutoff")
    if reasons:
        status = "rejected_future" if "input_available_after_cutoff" in reasons else "non_evaluable"
    else:
        status = "available"
    return {
        "status": status,
        "reasons": reasons,
        "source": source or None,
        "source_version": source_version or None,
        "first_available_at": first_available.isoformat().replace("+00:00", "Z") if first_available else None,
        "content_sha256": digest.lower() if _SHA256_RE.fullmatch(digest) else None,
    }


def assess_security_state(state_record: Any, feature_cutoff_at: Any) -> dict[str, Any]:
    """Separate known state provenance from stock-pool and tradability gates."""
    if not isinstance(state_record, dict):
        return {"status": "unknown_security_state", "reasons": ["missing_security_state"]}
    state = str(state_record.get("state") or "").strip().lower()
    if state not in _SECURITY_STATES:
        return {"status": "unknown_security_state", "reasons": ["unrecognized_security_state"]}
    cutoff = parse_timestamp(feature_cutoff_at)
    if cutoff is None:
        return {"status": "unknown_security_state", "reasons": ["invalid_feature_cutoff"]}
    effective_at = parse_timestamp(state_record.get("effective_at"))
    if effective_at is None:
        return {"status": "unknown_security_state", "reasons": ["missing_or_invalid_security_effective_at"]}
    if effective_at > cutoff:
        return {"status": "unknown_security_state", "reasons": ["security_state_effective_after_cutoff"]}
    valid_through_at = parse_timestamp(state_record.get("valid_through_at"))
    if valid_through_at is None or valid_through_at < cutoff:
        return {"status": "unknown_security_state", "reasons": ["security_state_not_proven_through_cutoff"]}
    availability = assess_input_availability(state_record, feature_cutoff_at)
    if availability["status"] != "available":
        return {"status": "unknown_security_state", "reasons": availability["reasons"]}
    # Data provenance, research-universe membership, and execution feasibility
    # are separate facts. Suspension blocks execution but may still belong in
    # a historical research universe; ST scope must come from explicit policy
    # data rather than being inferred from the security label.
    universe_eligible = state_record.get("universe_eligible")
    tradable = state_record.get("tradable")
    if state in _NONQUALIFYING_UNIVERSE_STATES:
        universe_eligible = False
    if state in _NONTRADABLE_SECURITY_STATES:
        tradable = False
    execution_side = str(state_record.get("execution_side") or "").strip().lower()
    execution_side = execution_side if execution_side in {"buy", "sell"} else None
    queue_fillable = state_record.get("queue_fillable")
    queue_fillable = queue_fillable if isinstance(queue_fillable, bool) else None
    if state in _LIMIT_STATES:
        # A limit touch alone does not prove an order cannot fill. Require a
        # side-aware queue/execution assessment instead of blanket rejection.
        tradable = queue_fillable if execution_side and queue_fillable is not None else None
    if not isinstance(universe_eligible, bool):
        universe_eligible = None
    if not isinstance(tradable, bool):
        tradable = None
    universe_eligibility = (
        "eligible" if universe_eligible is True
        else "ineligible" if universe_eligible is False
        else "unknown"
    )
    execution_eligibility = (
        "eligible" if universe_eligible is True and tradable is True
        else "ineligible" if universe_eligible is False or tradable is False
        else "unknown"
    )
    return {
        "status": "known",
        "state": state,
        "universe_eligible": universe_eligible,
        "universe_eligibility": universe_eligibility,
        "tradable": tradable,
        "execution_eligibility": execution_eligibility,
        "limit_state": state if state in _LIMIT_STATES else None,
        "execution_side": execution_side,
        "queue_fillable": queue_fillable,
        "availability": availability,
    }


def build_non_evaluable_decision(
    run_id: str,
    stock_code: str,
    decision_at: Any,
    feature_cutoff_at: Any,
    *,
    model_version: str,
    rule_version: str,
    inputs: list[dict[str, Any]] | None = None,
    security_state: dict[str, Any] | None = None,
    unavailable_reason: str = "historical_replay_inputs_not_connected",
) -> dict[str, Any]:
    input_set_hash = build_input_set_hash(inputs)
    context = build_decision_context(
        run_id, stock_code, decision_at, feature_cutoff_at,
        model_version=model_version, rule_version=rule_version,
        input_set_hash=input_set_hash,
    )
    input_checks = [assess_input_availability(item, context["feature_cutoff_at"]) for item in (inputs or [])]
    security_check = assess_security_state(security_state, context["feature_cutoff_at"])
    reasons = [unavailable_reason]
    if not input_checks:
        reasons.append("no_point_in_time_inputs")
    for check in input_checks:
        reasons.extend(check.get("reasons") or [])
    if security_check["status"] != "known":
        reasons.extend(security_check.get("reasons") or ["unknown_security_state"])
    elif security_check.get("universe_eligibility") == "ineligible":
        reasons.append("security_not_universe_eligible")
    elif security_check.get("universe_eligibility") == "unknown":
        reasons.append("security_eligibility_unknown")
    if security_check.get("tradable") is False:
        reasons.append("security_not_tradable")
    elif security_check.get("tradable") is None:
        reasons.append("security_tradability_unknown")
    unique_reasons = list(dict.fromkeys(reasons))
    return {
        **context,
        "status": "non_evaluable",
        "reasons": unique_reasons,
        "security_state": security_check,
        "inputs": input_checks,
        "horizons": [
            {"horizon_trading_days": horizon, "state": "non_evaluable", "reason": unavailable_reason}
            for horizon in HORIZONS
        ],
    }


def pair_mature_outcomes(candidate: Any, baseline: Any) -> dict[str, Any]:
    """Only score candidate vs baseline when the same decision/horizon matured."""
    if not isinstance(candidate, dict) or not isinstance(baseline, dict):
        return {"scoreable": False, "reason": "missing_candidate_or_baseline"}
    candidate_key = (candidate.get("decision_id"), candidate.get("horizon_trading_days"))
    baseline_key = (baseline.get("decision_id"), baseline.get("horizon_trading_days"))
    if not all(candidate_key) or candidate_key != baseline_key:
        return {"scoreable": False, "reason": "candidate_baseline_key_mismatch"}
    if candidate_key[1] not in HORIZONS:
        return {"scoreable": False, "reason": "unsupported_horizon"}
    if candidate.get("state") not in HORIZON_STATES or baseline.get("state") not in HORIZON_STATES:
        return {"scoreable": False, "reason": "invalid_horizon_state"}
    for field in ("outcome_definition_version", "cost_model_version"):
        candidate_version = str(candidate.get(field) or "").strip()
        baseline_version = str(baseline.get(field) or "").strip()
        if not candidate_version or not baseline_version:
            return {"scoreable": False, "reason": f"missing_{field}"}
        if candidate_version != baseline_version:
            return {"scoreable": False, "reason": f"{field}_mismatch"}
    if candidate.get("state") != "mature" or baseline.get("state") != "mature":
        return {"scoreable": False, "reason": "label_not_mature"}
    candidate_return = _finite_number(candidate.get("net_return_pct"))
    baseline_return = _finite_number(baseline.get("net_return_pct"))
    if candidate_return is None or baseline_return is None:
        return {"scoreable": False, "reason": "missing_or_invalid_net_return"}
    return {
        "scoreable": True,
        "decision_id": candidate_key[0],
        "horizon_trading_days": candidate_key[1],
        "candidate_net_return_pct": candidate_return,
        "baseline_net_return_pct": baseline_return,
        "excess_net_return_pct": candidate_return - baseline_return,
    }


def _finite_number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None
