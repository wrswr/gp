"""Fail-closed monitor for preregistered A-share forward hypotheses.

This is an offline sidecar. It consumes caller-prepared daily summaries and
never reads the production database, changes a model, or asserts provenance.
All statistical summaries weight trading dates equally; output is monitoring,
not a forecast-effect acceptance decision.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import math
from typing import Any
from zoneinfo import ZoneInfo


SCHEMA_VERSION = "ashare-forward-monitor-v1"
_STATUSES = ("scored", "label_pending", "source_missing", "forecast_rejected")


class ForwardMonitorError(ValueError):
    """Stable validation error for a hypothesis card or observation file."""


def canonical_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                     separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise ForwardMonitorError(f"{field}_timezone_timestamp_required")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ForwardMonitorError(f"{field}_timestamp_invalid") from exc
    if result.utcoffset() is None:
        raise ForwardMonitorError(f"{field}_timezone_required")
    return result


def _finite(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ForwardMonitorError(f"{field}_finite_number_required")
    return float(value)


def validate_card(card: Any) -> dict[str, Any]:
    """Validate a frozen hypothesis and its predeclared monitoring guardrails."""
    if not isinstance(card, dict) or card.get("schema_version") != SCHEMA_VERSION:
        raise ForwardMonitorError("card_schema_invalid")
    required_text = (
        "hypothesis_id", "model_version", "feature_version", "scope",
        "mechanism", "expected_effect", "target_definition", "baseline_definition",
    )
    for key in required_text:
        if not isinstance(card.get(key), str) or not card[key].strip():
            raise ForwardMonitorError(f"card_{key}_required")
    registered = _timestamp(card.get("registered_at"), "registered_at")
    horizons = card.get("horizons")
    sessions = card.get("expected_sessions")
    rules = card.get("guardrails")
    if not isinstance(horizons, list) or not horizons or any(
            isinstance(h, bool) or not isinstance(h, int) or h <= 0 for h in horizons):
        raise ForwardMonitorError("card_horizons_invalid")
    if len(set(horizons)) != len(horizons):
        raise ForwardMonitorError("card_horizons_duplicate")
    if not isinstance(sessions, list) or not sessions:
        raise ForwardMonitorError("card_expected_sessions_required")
    try:
        parsed_sessions = [date.fromisoformat(item) for item in sessions]
    except (TypeError, ValueError) as exc:
        raise ForwardMonitorError("card_expected_sessions_invalid") from exc
    if (any(parsed.isoformat() != raw for parsed, raw in zip(parsed_sessions, sessions))
            or len(set(parsed_sessions)) != len(parsed_sessions) or parsed_sessions != sorted(parsed_sessions)):
        raise ForwardMonitorError("card_expected_sessions_order_or_duplicate")
    if parsed_sessions[0] < registered.astimezone(ZoneInfo("Asia/Shanghai")).date():
        raise ForwardMonitorError("card_session_precedes_registration")
    if not isinstance(rules, dict):
        raise ForwardMonitorError("card_guardrails_required")
    min_coverage = _finite(rules.get("minimum_scored_coverage"), "minimum_scored_coverage")
    if not 0 <= min_coverage <= 1:
        raise ForwardMonitorError("minimum_scored_coverage_out_of_range")
    consecutive = rules.get("consecutive_breach_sessions")
    min_scored = rules.get("minimum_scored_per_session")
    min_sessions = rules.get("minimum_review_sessions")
    if isinstance(consecutive, bool) or not isinstance(consecutive, int) or consecutive < 1:
        raise ForwardMonitorError("consecutive_breach_sessions_invalid")
    if isinstance(min_scored, bool) or not isinstance(min_scored, int) or min_scored < 1:
        raise ForwardMonitorError("minimum_scored_per_session_invalid")
    if isinstance(min_sessions, bool) or not isinstance(min_sessions, int) or min_sessions < 1:
        raise ForwardMonitorError("minimum_review_sessions_invalid")
    thresholds = rules.get("metrics")
    if not isinstance(thresholds, dict) or not thresholds:
        raise ForwardMonitorError("guardrail_metrics_required")
    definitions = card.get("metric_definitions")
    if not isinstance(definitions, dict):
        raise ForwardMonitorError("metric_definitions_required")
    buckets = card.get("condition_buckets", {})
    if not isinstance(buckets, dict):
        raise ForwardMonitorError("card_condition_buckets_invalid")
    for key, categories in buckets.items():
        if (not isinstance(key, str) or not key or not isinstance(categories, list) or not categories
                or any(not isinstance(item, str) or not item for item in categories)
                or len(set(categories)) != len(categories)):
            raise ForwardMonitorError(f"card_condition_bucket_invalid:{key}")
    for key, rule in thresholds.items():
        if not isinstance(key, str) or not key or not isinstance(rule, dict):
            raise ForwardMonitorError("guardrail_metric_invalid")
        if not isinstance(definitions.get(key), str) or not definitions[key].strip():
            raise ForwardMonitorError(f"metric_definition_required:{key}")
        if rule.get("operator") not in ("max", "min"):
            raise ForwardMonitorError(f"guardrail_{key}_operator_invalid")
        _finite(rule.get("threshold"), f"guardrail_{key}_threshold")
    return {"registered_at": registered, "horizons": horizons,
            "sessions": sessions, "guardrails": rules,
            "card_sha256": canonical_hash(card)}


def _validate_observation(row: Any, card: dict[str, Any], session: str, horizon: int) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ForwardMonitorError("observation_object_required")
    if (row.get("date") != session or isinstance(row.get("horizon_minutes"), bool)
            or row.get("horizon_minutes") != horizon):
        raise ForwardMonitorError("observation_slot_mismatch")
    if row.get("model_version") != card["model_version"] or row.get("feature_version") != card["feature_version"]:
        raise ForwardMonitorError("observation_version_mismatch")
    made = _timestamp(row.get("last_forecast_at"), "last_forecast_at")
    if made <= card["registered_at"]:
        raise ForwardMonitorError("forecast_not_after_registration")
    if made.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != session:
        raise ForwardMonitorError("forecast_session_date_mismatch")
    counts = row.get("counts")
    if not isinstance(counts, dict) or set(counts) != set(_STATUSES):
        raise ForwardMonitorError("observation_counts_invalid")
    parsed_counts = {}
    for key in _STATUSES:
        value = counts[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ForwardMonitorError(f"count_{key}_invalid")
        parsed_counts[key] = value
    requested = row.get("requested")
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        raise ForwardMonitorError("requested_count_invalid")
    if sum(parsed_counts.values()) != requested:
        raise ForwardMonitorError("requested_denominator_mismatch")
    metrics = row.get("metrics")
    if not isinstance(metrics, dict):
        raise ForwardMonitorError("observation_metrics_required")
    clean_metrics = {}
    for key, value in metrics.items():
        clean_metrics[key] = None if value is None else _finite(value, f"metric_{key}")
    buckets = card.get("condition_buckets", {})
    conditions = row.get("conditions", {})
    if not isinstance(buckets, dict) or not isinstance(conditions, dict) or set(conditions) != set(buckets):
        raise ForwardMonitorError("observation_conditions_invalid")
    for key, allowed in buckets.items():
        if conditions.get(key) not in allowed:
            raise ForwardMonitorError(f"observation_condition_unregistered:{key}")
    return {"date": session, "horizon_minutes": horizon,
            "requested": requested, "counts": parsed_counts,
            "metrics": clean_metrics, "conditions": conditions,
            "last_forecast_at": made.isoformat(),
            "source_status": str(row.get("source_status") or "caller_declared_unverified")}


def _daily_state(row: dict[str, Any], rules: dict[str, Any]) -> tuple[str, list[str]]:
    counts = row["counts"]
    requested = row["requested"]
    scored = counts["scored"]
    reasons = []
    if scored < rules["minimum_scored_per_session"]:
        reasons.append("scored_below_minimum")
    if scored / requested < rules["minimum_scored_coverage"]:
        reasons.append("scored_coverage_below_minimum")
    for metric, rule in rules["metrics"].items():
        value = row["metrics"].get(metric)
        if value is None:
            reasons.append(f"guardrail_metric_missing:{metric}")
        elif rule["operator"] == "max" and value > float(rule["threshold"]):
            reasons.append(f"guardrail_max_breached:{metric}")
        elif rule["operator"] == "min" and value < float(rule["threshold"]):
            reasons.append(f"guardrail_min_breached:{metric}")
    return ("watch" if reasons else "within_guardrails"), reasons


def evaluate(card: Any, observations: Any, *, completed_through: str) -> dict[str, Any]:
    """Evaluate explicitly supplied daily summaries without dropping missing slots.

    The card owns all thresholds and expected dates. A breach triggers review,
    never an automatic model retune or a performance-acceptance claim.
    """
    parsed = validate_card(card)
    if completed_through not in parsed["sessions"]:
        raise ForwardMonitorError("completed_through_not_in_card")
    due_sessions = [day for day in parsed["sessions"] if day <= completed_through]
    if not isinstance(observations, list):
        raise ForwardMonitorError("observations_list_required")
    slots = {}
    for raw in observations:
        if not isinstance(raw, dict):
            raise ForwardMonitorError("observation_object_required")
        session, horizon = raw.get("date"), raw.get("horizon_minutes")
        if session not in parsed["sessions"] or horizon not in parsed["horizons"]:
            raise ForwardMonitorError("unexpected_observation_slot")
        if session > completed_through:
            raise ForwardMonitorError("observation_after_completed_through")
        key = (session, horizon)
        if key in slots:
            raise ForwardMonitorError("duplicate_observation_slot")
        slots[key] = _validate_observation(raw, card, session, horizon)

    reports = []
    for horizon in parsed["horizons"]:
        days = []
        breached_run = 0
        max_run = 0
        for session in due_sessions:
            row = slots.get((session, horizon))
            if row is None:
                day = {"date": session, "state": "missing_manifest", "reasons": ["expected_session_missing"],
                       "requested": 0, "counts": None, "scored_coverage": None, "metrics": None}
                breached_run += 1
            else:
                state, reasons = _daily_state(row, parsed["guardrails"])
                day = {**row, "state": state, "reasons": reasons,
                       "scored_coverage": row["counts"]["scored"] / row["requested"]}
                breached_run = breached_run + 1 if state == "watch" else 0
            max_run = max(max_run, breached_run)
            day["breach_run"] = breached_run
            days.append(day)

        valid_days = [row for row in days if row["state"] in ("watch", "within_guardrails")]
        scored_days = [row for row in valid_days if row["counts"]["scored"] > 0]
        means: dict[str, float | None] = {}
        metric_names = sorted({name for row in scored_days for name, value in row["metrics"].items() if value is not None})
        metric_day_counts = {}
        for metric in metric_names:
            values = [row["metrics"][metric] for row in scored_days if row["metrics"].get(metric) is not None]
            means[metric] = math.fsum(values) / len(values) if values else None
            metric_day_counts[metric] = len(values)
        missing_sessions = sum(row["state"] == "missing_manifest" for row in days)
        watch_sessions = sum(row["state"] == "watch" for row in days)
        recorded_days = [row for row in valid_days if row["counts"] is not None]
        requested_total = sum(row["requested"] for row in recorded_days)
        scored_total = sum(row["counts"]["scored"] for row in recorded_days)
        if max_run >= parsed["guardrails"]["consecutive_breach_sessions"]:
            status = "pause_and_review"
        elif missing_sessions or watch_sessions:
            status = "watch"
        elif len(valid_days) < parsed["guardrails"]["minimum_review_sessions"]:
            status = "insufficient_observation_window"
        else:
            status = "continue_shadow"
        condition_summaries = []
        for condition_name in sorted(card.get("condition_buckets", {})):
            for category in card["condition_buckets"][condition_name]:
                members = [row for row in valid_days
                           if row["conditions"].get(condition_name) == category]
                metric_members = [row for row in members if row["counts"]["scored"] > 0]
                category_metrics = {}
                for metric in metric_names:
                    values = [row["metrics"][metric] for row in metric_members
                              if row["metrics"].get(metric) is not None]
                    category_metrics[metric] = math.fsum(values) / len(values) if values else None
                condition_summaries.append({"condition": condition_name, "category": category,
                                            "observed_sessions": len(members),
                                            "scored_sessions": len(metric_members),
                                            "metric_session_counts": {
                                                metric: sum(row["metrics"].get(metric) is not None for row in members)
                                                for metric in metric_names},
                                            "equal_session_metric_means": category_metrics})
        reports.append({"horizon_minutes": horizon, "status": status,
                        "expected_sessions": len(parsed["sessions"]), "due_sessions": len(days),
                        "not_due_sessions": len(parsed["sessions"]) - len(days),
                        "observed_sessions": len(valid_days),
                        "missing_sessions": missing_sessions, "watch_sessions": watch_sessions,
                        "max_consecutive_breach_sessions": max_run,
                        "recorded_requested_count": requested_total, "recorded_scored_count": scored_total,
                        "recorded_request_weighted_scored_coverage": scored_total / requested_total if requested_total else None,
                        "metric_session_counts": metric_day_counts, "equal_session_metric_means": means,
                        "predeclared_condition_summaries": condition_summaries, "daily": days})
    return {"schema_version": SCHEMA_VERSION, "hypothesis_id": card["hypothesis_id"],
            "model_version": card["model_version"], "feature_version": card["feature_version"],
            "completed_through": completed_through,
            "card_sha256": parsed["card_sha256"], "observations_sha256": canonical_hash(observations),
            "status": "monitoring_only",
            "effect_status": "not_confirmed", "provenance_verified": False,
            "registered_at_authenticity_verified": False,
            "reports": reports,
            "limitations": ["Expected sessions, timestamps, model lineage and metric provenance are caller-declared.",
                            "Daily summaries are descriptive; no confidence interval, significance test or strategy utility is estimated.",
                            "A pause signal requests human review and does not retune or deploy a challenger."]}


def evaluate_json(card_path: str, observations_path: str, *, completed_through: str) -> dict[str, Any]:
    with open(card_path, encoding="utf-8") as stream:
        card = json.load(stream)
    with open(observations_path, encoding="utf-8") as stream:
        observations = json.load(stream)
    return evaluate(card, observations, completed_through=completed_through)
