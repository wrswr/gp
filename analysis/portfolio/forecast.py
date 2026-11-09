"""Pure research-only portfolio forecast alignment and actualization.

No persistence, clock, network, market-data, weight-generation, or trade
integration is performed here. All outputs remain unconfirmed research records.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA = "portfolio-c4-forecast-reference-v1"
TOLERANCE = 1e-8
_CODE = re.compile(r"^(?:(?:SH|SZ|BJ))?(\d{6})(?:\.(?:SH|SZ|BJ))?$", re.IGNORECASE)
_NOT_MODELED = ["slippage_market_impact", "fill_failures_and_price_limits", "suspension",
                "T_plus_1", "taxes_and_fees", "actual_liquidity_and_exit_path"]


def _code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = _CODE.fullmatch(value.strip())
    return match.group(1) if match else None


def _time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        result = dt.datetime.fromisoformat(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if result.tzinfo is None or result.utcoffset() is None:
        return None
    return result.astimezone(dt.timezone.utc)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("nonfinite_input")
        return value
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    if isinstance(value, Mapping) and all(isinstance(key, str) for key in value):
        return {key: _safe(item) for key, item in sorted(value.items())}
    raise ValueError("input_not_json_compatible")


def _hash(value: Any) -> str:
    text = json.dumps(_safe(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonicalize_portfolio_request(request: Mapping[str, Any]) -> dict:
    """Return semantic canonical request plus hash, retaining malformed rows/denominators."""
    if not isinstance(request, Mapping):
        return {"status": "invalid_input", "reason_codes": ["request_not_mapping"]}
    try:
        canonical = _canonical_request_value(_safe(request))
        for key in ("forecasts", "forecast_rows", "scenarios", "scenario_rows"):
            rows = canonical.get(key)
            if isinstance(rows, list):
                rows.sort(key=lambda row: json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
        return {"status": "canonical", "request": canonical,
                "input_hash": _hash(canonical), "row_denominators": _request_denominators(canonical)}
    except (TypeError, ValueError, OverflowError):
        return {"status": "invalid_input", "reason_codes": ["request_not_canonicalizable"]}


def _canonical_request_value(value: Any, key: str | None = None) -> Any:
    if isinstance(value, dict):
        result = {}
        for name, item in sorted(value.items()):
            normalized_name = name
            if name in {"code", "stock_code", "security_code"} and isinstance(item, str):
                normalized_name = name
                parsed = _code(item)
                result[normalized_name] = parsed if parsed is not None else item
            else:
                result[normalized_name] = _canonical_request_value(item, name)
        return result
    if isinstance(value, list):
        rows = [_canonical_request_value(item, key) for item in value]
        if key in {"forecasts", "forecast_rows", "scenarios", "scenario_rows"}:
            return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
        return rows
    if isinstance(value, str) and key in {"as_of", "forecast_cutoff", "observed_at", "received_at", "available_at",
                                          "recorded_at", "target_observed_at", "effective_at", "next_tradable_at"}:
        parsed = _time(value)
        return parsed.isoformat(timespec="microseconds").replace("+00:00", "Z") if parsed is not None else value
    return value


def _request_denominators(request: Mapping[str, Any]) -> dict:
    forecasts = request.get("forecasts", request.get("forecast_rows", []))
    scenarios = request.get("scenarios", request.get("scenario_rows", []))
    members = request.get("members", [])
    return {"members_raw": len(members) if isinstance(members, list) else 0,
            "forecasts_raw": len(forecasts) if isinstance(forecasts, list) else 0,
            "scenarios_raw": len(scenarios) if isinstance(scenarios, list) else 0}


def _result(status: str, reason_codes: list[str], *, payload: dict | None = None) -> dict:
    body = {"schema_version": SCHEMA, "status": status,
            "reason_codes": sorted(set(reason_codes)), "effect_status": "not_confirmed",
            "external_gate": "pending", **(payload or {})}
    body["input_hash"] = _hash({key: value for key, value in body.items() if key != "input_hash"})
    return body


def _verified_snapshot(value: Any, schema: str) -> bool:
    if not isinstance(value, Mapping) or value.get("schema_version") != schema:
        return False
    supplied = value.get("input_hash")
    snapshot_id = value.get("snapshot_id")
    if not isinstance(supplied, str) or not supplied or not isinstance(snapshot_id, str):
        return False
    try:
        digest = _hash({key: item for key, item in value.items() if key not in {"input_hash", "snapshot_id"}})
        return digest == supplied and snapshot_id == f"{schema}:{digest}"
    except (TypeError, ValueError, OverflowError):
        return False


def _verified_result(value: Any, schema: str) -> bool:
    """Verify a result envelope before using it as another operation's input."""
    if not isinstance(value, Mapping) or value.get("schema_version") != schema:
        return False
    supplied = value.get("input_hash")
    if not isinstance(supplied, str) or not supplied:
        return False
    try:
        return _hash({key: item for key, item in value.items() if key != "input_hash"}) == supplied
    except (TypeError, ValueError, OverflowError):
        return False


def _verified_content_hash(value: Any, field: str = "content_hash") -> bool:
    if not isinstance(value, Mapping):
        return False
    supplied = value.get(field)
    if not isinstance(supplied, str) or not supplied:
        return False
    try:
        return _hash({key: item for key, item in value.items() if key != field}) == supplied
    except (TypeError, ValueError, OverflowError):
        return False


def align_member_forecasts(*, allocation: Mapping[str, Any], forecasts: list[Mapping[str, Any]],
                           as_of: str, calendar: Mapping[str, Any], adjustment: Mapping[str, Any],
                           cash_assumption: Mapping[str, Any], cost_schedule: Mapping[str, Any]) -> dict:
    """Validate C2 allocation and PIT forecast evidence; group only compatible forecasts."""
    cutoff = _time(as_of)
    if cutoff is None:
        return _result("invalid_input", ["as_of_invalid"])
    if not _verified_snapshot(allocation, "portfolio-c2-allocation-v1"):
        return _result("incompatible", ["c2_allocation_snapshot_invalid"])
    if allocation.get("status") != "feasible_research":
        return _result("incompatible", ["c2_allocation_not_feasible_research"])
    if not all(_verified_snapshot(item, schema) for item, schema in ((calendar, "portfolio-calendar-v1"),
                                                                      (adjustment, "portfolio-adjustment-v1"),
                                                                      (cash_assumption, "portfolio-cash-assumption-v1"),
                                                                      (cost_schedule, "portfolio-cost-schedule-v1"))):
        return _result("data_incomplete", ["versioned_assumption_missing_or_invalid"])
    for name, assumption in (("calendar", calendar), ("adjustment", adjustment),
                             ("cash_assumption", cash_assumption), ("cost_schedule", cost_schedule)):
        effective = _time(assumption.get("effective_at"))
        if (not isinstance(assumption.get("source_id"), str) or not assumption["source_id"]
                or effective is None or effective > cutoff or not assumption.get("unit")):
            return _result("data_incomplete", [f"{name}_source_effective_time_or_unit_invalid"])
    weights = allocation.get("weights")
    cash = _number(allocation.get("cash_weight"))
    if not isinstance(weights, Mapping) or cash is None or cash < 0:
        return _result("invalid_input", ["allocation_weights_invalid"])
    normalized: dict[str, float] = {}
    for raw_code, raw_weight in weights.items():
        code, weight = _code(raw_code), _number(raw_weight)
        if code is None or code in normalized or weight is None or weight <= 0:
            return _result("invalid_input", ["allocation_member_invalid"])
        normalized[code] = weight
    if not normalized or abs(math.fsum(normalized.values()) + cash - 1.0) > TOLERANCE:
        return _result("invalid_input", ["cash_and_security_weights_do_not_reconcile"])
    requested = sorted(normalized)
    forecast_rows = forecasts if isinstance(forecasts, list) else []
    valid_by_code: dict[str, list[dict]] = {code: [] for code in requested}
    invalid: list[dict] = []
    seen_ids: set[str] = set()
    for raw in forecast_rows:
        if not isinstance(raw, Mapping):
            invalid.append({"code": None, "reason_codes": ["forecast_row_invalid"]})
            continue
        code = _code(raw.get("code"))
        ident, digest = raw.get("forecast_id"), raw.get("content_hash")
        observed = _time(raw.get("observed_at"))
        received = _time(raw.get("received_at"))
        available = _time(raw.get("available_at"))
        row_asof = _time(raw.get("as_of"))
        horizon = raw.get("horizon_sessions")
        reasons = []
        if code not in normalized:
            reasons.append("unknown_or_unrequested_code")
        if not isinstance(ident, str) or not ident or ident in seen_ids:
            reasons.append("forecast_id_missing_or_duplicate")
        if isinstance(ident, str):
            seen_ids.add(ident)
        if not isinstance(digest, str) or not digest:
            reasons.append("forecast_content_hash_missing")
        try:
            content_valid = (raw.get("schema_version") == "daily-forecast-v1"
                             and isinstance(digest, str)
                             and _hash({key: value for key, value in raw.items() if key != "content_hash"}) == digest
                             and isinstance(raw.get("identity_hash"), str)
                             and ident == f"dfv1-{raw.get('identity_hash')}")
        except (TypeError, ValueError):
            content_valid = False
        if not content_valid:
            reasons.append("forecast_schema_or_canonical_content_hash_invalid")
        if any(moment is None or moment > cutoff for moment in (observed, received, available, row_asof)):
            reasons.append("forecast_pit_time_missing_or_after_cutoff")
        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon < 1:
            reasons.append("horizon_invalid")
        for key, expected, reason in (("target_date", calendar.get("target_date"), "target_date_mismatch"),
                                      ("target_definition_version", calendar.get("target_definition_version"), "target_definition_mismatch"),
                                      ("price_adjustment_basis", adjustment.get("basis"), "adjustment_basis_mismatch"),
                                      ("return_units", "simple_return_fraction", "return_units_mismatch")):
            if not expected or raw.get(key) != expected:
                reasons.append(reason)
        if reasons:
            invalid.append({"code": code, "forecast_id": ident if isinstance(ident, str) else None,
                            "reason_codes": sorted(set(reasons))})
            continue
        valid_by_code[code].append(_safe(raw))
    groups: dict[tuple, dict] = {}
    incompatible = []
    for code in requested:
        candidates = valid_by_code[code]
        if len(candidates) != 1:
            incompatible.append({"code": code, "weight": normalized[code],
                                 "reason_codes": ["forecast_missing_or_ambiguous"]})
            continue
        row = candidates[0]
        key = (row["as_of"], row["horizon_sessions"], row["target_date"],
               row["target_definition_version"], calendar["input_hash"],
               adjustment["input_hash"], row["return_units"])
        group = groups.setdefault(key, {"key": list(key), "members": [], "covered_weight": 0.0,
                                        "requested_members": len(requested), "requested_weight": math.fsum(normalized.values())})
        group["members"].append({"code": code, "weight": normalized[code],
                                 "forecast_id": row["forecast_id"], "content_hash": row["content_hash"],
                                 "forecast": row})
        group["covered_weight"] += normalized[code]
    total_weight = math.fsum(normalized.values())
    for group in groups.values():
        group["compatible_members"] = len(group["members"])
        group["missing_members"] = group["requested_members"] - group["compatible_members"]
        group["is_full_portfolio"] = group["missing_members"] == 0 and abs(group["covered_weight"] - group["requested_weight"]) <= TOLERANCE
        group["status"] = "aligned_reference" if group["is_full_portfolio"] else "data_incomplete"
    return _result("data_incomplete" if incompatible or invalid or any(not g["is_full_portfolio"] for g in groups.values()) else "aligned_reference", [], payload={
        "as_of": cutoff.isoformat(),
        "allocation_id": allocation.get("snapshot_id"), "allocation_hash": allocation.get("input_hash"),
        "requested_members": len(requested), "compatible_members": sum(len(g["members"]) for g in groups.values()),
        "missing_or_incompatible_members": incompatible, "invalid_forecasts": invalid,
        "requested_weight": total_weight, "cash_weight": cash,
        "groups": [groups[key] for key in sorted(groups)],
        "calendar": _safe(calendar), "adjustment": _safe(adjustment),
        "cash_assumption": _safe(cash_assumption), "cost_schedule": _safe(cost_schedule),
        "subset_reference_excluded_from_full_evaluation": bool(incompatible or invalid)})


def aggregate_scenarios(*, aligned: Mapping[str, Any], scenarios: list[Mapping[str, Any]],
                        cash_returns: Mapping[str, Any], cost_schedule: Mapping[str, Any]) -> dict:
    """Aggregate explicit cumulative member scenarios for each compatible group."""
    if not _verified_result(aligned, SCHEMA) or not isinstance(scenarios, list):
        return _result("invalid_input", ["aligned_reference_or_scenarios_invalid"])
    groups = aligned.get("groups")
    if not isinstance(groups, list) or not groups:
        return _result("data_incomplete", ["no_compatible_forecast_groups"])
    aligned_cutoff = _time(aligned.get("as_of"))
    if aligned_cutoff is None:
        return _result("data_incomplete", ["aligned_cutoff_missing_or_invalid"])
    if not _verified_snapshot(cost_schedule, "portfolio-cost-schedule-v1"):
        return _result("data_incomplete", ["cost_schedule_missing_or_invalid"])
    cost = _number(cost_schedule.get("estimated_cost_fraction"))
    cost_effective = _time(cost_schedule.get("effective_at"))
    if (cost is None or cost < 0 or not cost_schedule.get("source_id") or not cost_schedule.get("unit")
            or cost_effective is None or cost_effective > aligned_cutoff):
        return _result("data_incomplete", ["cost_schedule_fields_invalid_or_negative"])
    output, reasons = [], []
    for group in groups:
        members = group.get("members", [])
        group_results = []
        for scenario in scenarios:
            if not isinstance(scenario, Mapping) or not isinstance(scenario.get("scenario_id"), str):
                reasons.append("scenario_invalid")
                continue
            member_returns = scenario.get("member_cumulative_returns")
            cash_record = cash_returns.get(scenario["scenario_id"]) if isinstance(cash_returns, Mapping) else None
            cash_return = _number(cash_record.get("value")) if isinstance(cash_record, Mapping) else None
            cash_effective = _time(cash_record.get("effective_at")) if isinstance(cash_record, Mapping) else None
            cash_valid = (isinstance(cash_record, Mapping)
                          and cash_record.get("schema_version") == "portfolio-cash-return-v1"
                          and isinstance(cash_record.get("source_id"), str) and bool(cash_record.get("source_id").strip())
                          and _verified_content_hash(cash_record)
                          and cash_effective is not None and cash_effective <= aligned_cutoff
                          and cash_record.get("unit") == "simple_return_fraction")
            if not isinstance(member_returns, Mapping) or cash_return is None or not cash_valid:
                reasons.append("scenario_member_cash_or_cost_missing")
                continue
            if any(not group.get("is_full_portfolio", False) for group in groups):
                reasons.append("portfolio_group_is_subset")
                continue
            contributions = []
            for member in sorted(members, key=lambda item: item["code"]):
                code = member["code"]
                value = _number(member_returns.get(code))
                if value is None:
                    reasons.append("member_scenario_missing_or_invalid")
                    break
                contributions.append({"code": code, "weight": member["weight"], "cumulative_return": value,
                                      "gross_contribution": member["weight"] * value})
            else:
                cash_weight = _number(aligned.get("cash_weight"))
                gross = math.fsum(item["gross_contribution"] for item in contributions) + cash_weight * cash_return
                group_results.append({"scenario_id": scenario["scenario_id"], "contributions": contributions,
                                      "cash_return": cash_return, "cash_contribution": cash_weight * cash_return,
                                      "gross_return": gross, "estimated_cost_fraction": cost,
                                      "estimated_net_return": gross - cost, "is_subset": len(members) != aligned.get("requested_members")})
        output.append({"group_key": group.get("key"), "scenarios": group_results})
    return _result("data_incomplete" if reasons or aligned.get("status") == "data_incomplete" else "scenario_reference",
                   reasons, payload={"groups": output, "not_modeled": list(_NOT_MODELED),
                                     "cost_schedule": _safe(cost_schedule),
                                     "probability_semantics": "none; scenarios are not probabilities",
                                     "subset_excluded_from_full_evaluation": any(
                                         item.get("is_subset") for group in output for item in group["scenarios"])})


def simulate_actualization(*, starting_weights: Mapping[str, Any], security_returns: Mapping[str, Any],
                           cash_weight: float, cash_return: float, cost: Mapping[str, Any],
                           next_tradable_at: str | None = None, forecast_cutoff: str | None = None,
                           execution: Mapping[str, Any] | None = None) -> dict:
    """Keep synthetic next-tradable simulations distinct from fill-backed realized P&L."""
    if not isinstance(starting_weights, Mapping) or not isinstance(security_returns, Mapping):
        return _result("invalid_input", ["weights_or_returns_invalid"])
    cw, cr = _number(cash_weight), _number(cash_return)
    if cw is None or cr is None or cw < 0:
        return _result("invalid_input", ["cash_assumption_invalid"])
    weights = {}
    for raw_code, raw_weight in starting_weights.items():
        code, weight = _code(raw_code), _number(raw_weight)
        if code is None or code in weights or weight is None or weight <= 0:
            return _result("invalid_input", ["starting_weight_invalid"])
        weights[code] = weight
    if not weights or abs(math.fsum(weights.values()) + cw - 1) > TOLERANCE:
        return _result("invalid_input", ["starting_weights_do_not_reconcile"])
    if not _verified_snapshot(cost, "portfolio-cost-schedule-v1"):
        return _result("data_incomplete", ["versioned_cost_schedule_required"])
    fee = _number(cost.get("estimated_cost_fraction"))
    if fee is None or fee < 0:
        return _result("data_incomplete", ["cost_assumption_invalid"])
    contributions, missing = [], []
    for code in sorted(weights):
        value = _number(security_returns.get(code))
        if value is None:
            missing.append(code)
        else:
            contributions.append({"code": code, "weight": weights[code], "return": value,
                                  "contribution": weights[code] * value})
    if missing:
        return _result("data_incomplete", ["positive_weight_actual_missing"], payload={
            "requested_codes": sorted(weights), "missing_codes": missing, "covered_codes": len(contributions),
            "covered_weight": math.fsum(item["weight"] for item in contributions),
            "modeled": "none"})
    if execution is not None:
        return _fill_actualization(execution, weights, cw, fee)
    tradable = _time(next_tradable_at)
    cutoff = _time(forecast_cutoff)
    if tradable is None or cutoff is None:
        return _result("data_incomplete", ["next_tradable_and_forecast_cutoff_required_for_simulation"])
    if tradable <= cutoff:
        return _result("invalid_input", ["simulation_cannot_fill_at_or_before_known_forecast_cutoff"])
    gross = math.fsum(item["contribution"] for item in contributions) + cw * cr
    return _result("simulated_research", [], payload={"path": "synthetic_next_tradable_simulation",
        "next_tradable_at": tradable.isoformat(), "contributions": contributions,
        "cash_weight": cw, "cash_return": cr, "gross_return": gross,
        "estimated_cost_fraction": fee, "estimated_net_return": gross - fee,
        "actual_realized_pnl": None, "not_modeled": list(_NOT_MODELED)})


def evaluate_maturity(*, forecast_identity: Mapping[str, Any], members: list[Mapping[str, Any]],
                      labels: list[Mapping[str, Any]], source_watermark: Mapping[str, Any],
                      evaluation_as_of: str, evaluation_mode: str = "forecast_label",
                      fills: list[Mapping[str, Any]] | None = None,
                      costs: list[Mapping[str, Any]] | None = None) -> dict:
    """Evaluate explicit maturity evidence; no clock or repository access occurs.

    ``members`` is the original positive-weight population. Each member binds a
    code, weight, forecast_id/hash, and expected target/basis identity. Labels,
    fill events, costs, and the source watermark are supplied by the caller.
    """
    if evaluation_mode not in {"forecast_label", "fill_realized"}:
        return _result("invalid", ["evaluation_mode_invalid"])
    cutoff = _time(evaluation_as_of)
    target = forecast_identity.get("target_date") if isinstance(forecast_identity, Mapping) else None
    try:
        target_day = dt.date.fromisoformat(target) if isinstance(target, str) else None
    except ValueError:
        target_day = None
    if (cutoff is None or not isinstance(forecast_identity, Mapping)
            or not forecast_identity.get("snapshot_id") or not forecast_identity.get("input_hash")
            or not all(forecast_identity.get(key) is not None for key in
                       ("target_definition_version", "price_adjustment_basis", "return_units", "horizon_sessions",
                        "calendar_hash", "session_timezone", "target_session_index"))
            or target_day is None or target_day.isoformat() != target):
        return _result("invalid", ["forecast_identity_or_evaluation_time_invalid"], payload={
            "counts": _empty_maturity_counts(len(members) if isinstance(members, list) else 0)})
    if not isinstance(members, list) or not isinstance(labels, list) or not isinstance(source_watermark, Mapping):
        return _result("invalid", ["maturity_inputs_invalid"], payload={"counts": _empty_maturity_counts(0)})
    requested_codes: list[str] = []
    member_rows: dict[str, dict] = {}
    malformed_member_count = 0
    for raw in members:
        if not isinstance(raw, Mapping):
            malformed_member_count += 1
            continue
        code, weight = _code(raw.get("code")), _number(raw.get("weight"))
        if code is None or weight is None or weight <= 0 or code in member_rows:
            malformed_member_count += 1
            continue
        requested_codes.append(code)
        member_rows[code] = dict(raw)
    requested_codes.sort()
    requested_count = len(members)
    if malformed_member_count or len(member_rows) != requested_count:
        # Malformed and duplicate requested rows remain in the denominator.
        requested_count = len(members)

    watermark_day = source_watermark.get("complete_through")
    try:
        parsed_watermark = dt.date.fromisoformat(watermark_day) if isinstance(watermark_day, str) else None
    except ValueError:
        parsed_watermark = None
    wm_source = source_watermark.get("source_id")
    wm_hash = source_watermark.get("content_hash")
    wm_observed = _time(source_watermark.get("observed_at"))
    wm_recorded = _time(source_watermark.get("recorded_at"))
    watermark_time_valid = (wm_observed is not None and wm_recorded is not None
                            and wm_observed <= cutoff and wm_recorded <= cutoff)
    watermark_valid = (parsed_watermark is not None and parsed_watermark.isoformat() == watermark_day
                       and isinstance(wm_source, str) and bool(wm_source)
                       and isinstance(wm_hash, str) and bool(wm_hash) and watermark_time_valid)
    try:
        session_zone = ZoneInfo(forecast_identity["session_timezone"])
        cutoff_session_date = cutoff.astimezone(session_zone).date()
    except (ZoneInfoNotFoundError, TypeError, KeyError):
        return _result("invalid", ["session_timezone_invalid"], payload={"counts": _empty_maturity_counts(len(members))})
    target_session_index = forecast_identity.get("target_session_index")
    complete_session_index = source_watermark.get("complete_through_session_index")
    watermark_valid = (watermark_valid and source_watermark.get("calendar_hash") == forecast_identity.get("calendar_hash")
                       and source_watermark.get("session_timezone") == forecast_identity.get("session_timezone")
                       and isinstance(target_session_index, int) and not isinstance(target_session_index, bool)
                       and isinstance(complete_session_index, int) and not isinstance(complete_session_index, bool))
    if target_day >= cutoff_session_date:
        state, global_reason = "pending", "target_date_not_strictly_passed"
    elif not watermark_valid or parsed_watermark < target_day or complete_session_index < target_session_index:
        state, global_reason = "source_incomplete", (
            "source_watermark_time_invalid_or_after_cutoff" if not watermark_time_valid
            else "source_watermark_before_target_or_invalid")
    else:
        state, global_reason = "", ""

    label_by_code: dict[str, list[Mapping[str, Any]]] = {}
    for label in labels:
        code = _code(label.get("code")) if isinstance(label, Mapping) else None
        if code is not None:
            label_by_code.setdefault(code, []).append(label)
    fill_rows = fills if isinstance(fills, list) else []
    cost_rows = costs if isinstance(costs, list) else []
    fills_by_code: dict[str, list[Mapping[str, Any]]] = {}
    costs_by_code: dict[str, list[Mapping[str, Any]]] = {}
    for event, destination in [(row, fills_by_code) for row in fill_rows] + [(row, costs_by_code) for row in cost_rows]:
        if isinstance(event, Mapping):
            code = _code(event.get("code"))
            if code:
                destination.setdefault(code, []).append(event)

    evidence_audit: list[dict] = []
    evidence_invalid = evidence_future = 0
    for kind, rows in (("label", labels), ("fill", fill_rows), ("cost", cost_rows)):
        for index, event in enumerate(rows):
            if not isinstance(event, Mapping):
                evidence_invalid += 1
                evidence_audit.append({"kind": kind, "index": index, "status": "invalid",
                                       "reason_codes": ["event_not_mapping"]})
                continue
            observed, recorded = _time(event.get("observed_at")), _time(event.get("recorded_at"))
            reasons = []
            if observed is None or recorded is None:
                reasons.append("observed_or_recorded_time_missing_or_timezone_invalid")
                evidence_invalid += 1
            elif observed > cutoff or recorded > cutoff:
                reasons.append("evidence_after_evaluation_cutoff")
                evidence_future += 1
            evidence_audit.append({"kind": kind, "index": index,
                                   "status": "invalid" if reasons else "eligible_as_of_cutoff",
                                   "reason_codes": reasons, "code": _code(event.get("code"))})

    matured = pending = missing = incomplete = invalid = filled = unfilled = 0
    details = []
    for code in requested_codes:
        member = member_rows[code]
        reasons = []
        member_forecast_id = member.get("forecast_id")
        member_forecast_hash = member.get("forecast_hash")
        if not isinstance(member_forecast_id, str) or not member_forecast_id or not isinstance(member_forecast_hash, str) or not member_forecast_hash:
            reasons.append("member_forecast_identity_missing")
        for key in ("target_date", "target_definition_version", "price_adjustment_basis", "return_units", "horizon_sessions"):
            if member.get(key) != forecast_identity.get(key):
                reasons.append(f"member_{key}_mismatch")
        matches = []
        for label in label_by_code.get(code, []):
            if (label.get("forecast_id") == member_forecast_id
                    and label.get("forecast_hash") == member_forecast_hash
                    and ("snapshot_id" not in label or label.get("snapshot_id") == forecast_identity.get("snapshot_id"))
                    and label.get("target_date") == target
                    and label.get("target_definition_version") == forecast_identity.get("target_definition_version")
                    and label.get("price_adjustment_basis") == forecast_identity.get("price_adjustment_basis")
                    and label.get("return_units") == forecast_identity.get("return_units")
                    and label.get("horizon_sessions") == forecast_identity.get("horizon_sessions")):
                matches.append(label)
        label = matches[0] if len(matches) == 1 else None
        if len(matches) > 1:
            reasons.append("duplicate_matching_labels")
        if label is None:
            reasons.append("required_member_label_missing")
        else:
            actual = _number(label.get("actual_return"))
            observed_at = _time(label.get("observed_at"))
            recorded_at = _time(label.get("recorded_at"))
            if actual is None or observed_at is None or recorded_at is None:
                reasons.append("label_value_or_observation_or_record_time_invalid")
            elif observed_at > cutoff or recorded_at > cutoff:
                reasons.append("label_evidence_after_evaluation_cutoff")
            if label.get("source_id") != wm_source or label.get("source_hash") != wm_hash:
                reasons.append("label_source_watermark_mismatch")
        member_fills = fills_by_code.get(code, [])
        member_costs = costs_by_code.get(code, [])
        member_fills_eligible = [event for event in member_fills
                                 if _time(event.get("observed_at")) is not None
                                 and _time(event.get("recorded_at")) is not None
                                 and _time(event.get("observed_at")) <= cutoff
                                 and _time(event.get("recorded_at")) <= cutoff]
        if member_fills_eligible:
            filled += 1
        else:
            unfilled += 1
        if evaluation_mode == "fill_realized":
            if not member_fills:
                reasons.append("fill_evidence_missing")
            if not member_costs:
                reasons.append("cost_evidence_missing")
            if any(_time(event.get("observed_at")) is None or _time(event.get("recorded_at")) is None
                   or _time(event.get("observed_at")) > cutoff or _time(event.get("recorded_at")) > cutoff
                   for event in member_fills + member_costs):
                reasons.append("fill_or_cost_evidence_time_invalid_or_future")
            if member_fills and any(any(_number(event.get(key)) is None for key in ("quantity", "price", "fees"))
                                    for event in member_fills):
                reasons.append("fill_fields_invalid")
            if member_costs and any(_number(event.get("amount")) is None for event in member_costs):
                reasons.append("cost_amount_invalid")
        if state == "pending":
            pending += 1
            member_state = "pending"
        elif state == "source_incomplete":
            incomplete += 1
            member_state = "source_incomplete"
        elif reasons:
            if "required_member_label_missing" in reasons:
                missing += 1
                member_state = "missing"
            elif any(reason.endswith("invalid") or "mismatch" in reason or "duplicate" in reason
                     or "after_evaluation_cutoff" in reason for reason in reasons):
                invalid += 1
                member_state = "invalid"
            else:
                incomplete += 1
                member_state = "incomplete"
        else:
            matured += 1
            member_state = "mature"
        details.append({"code": code, "weight": member["weight"], "status": member_state,
                        "reason_codes": sorted(set(reasons or ([global_reason] if global_reason else []))),
                        "matching_label_count": len(matches), "fill_event_count": len(member_fills),
                        "cost_event_count": len(member_costs)})
    if malformed_member_count:
        invalid += malformed_member_count
    if state == "pending":
        overall = "pending"
    elif state == "source_incomplete":
        overall = "source_incomplete"
    elif invalid or missing or incomplete or matured != requested_count:
        overall = "incomplete"
    else:
        overall = "mature"
    counts = {"requested": requested_count, "matured": matured, "pending": pending,
              "missing": missing, "incomplete": incomplete, "invalid": invalid,
              "filled": filled, "unfilled": unfilled}
    realized_mode_blocked = evaluation_mode == "fill_realized"
    if realized_mode_blocked:
        overall = "incomplete"
        counts["matured"] = 0
        counts["incomplete"] += matured
        for detail in details:
            if detail["status"] == "mature":
                detail["status"] = "incomplete"
                detail["reason_codes"] = sorted(set(detail["reason_codes"] + [
                    "initial_notional_and_position_quantity_contract_missing"]))
        matured = 0
    return _result(overall, [global_reason] if global_reason else [], payload={
        "forecast_identity": _safe(forecast_identity), "evaluation_mode": evaluation_mode,
        "target_date": target, "source_watermark": _safe(source_watermark),
        "counts": counts, "members": details,
        "denominator_reconciliation": {"requested": requested_count,
            "classified": matured + pending + missing + incomplete + invalid,
            "reconciles": requested_count == matured + pending + missing + incomplete + invalid},
        "evidence_counts": {"labels_raw": len(labels), "fills_raw": len(fill_rows), "costs_raw": len(cost_rows),
                             "watermark_raw": 1, "invalid_or_time_missing": evidence_invalid + (0 if watermark_time_valid else 1),
                             "future_after_cutoff": evidence_future + (1 if wm_observed and wm_recorded and (wm_observed > cutoff or wm_recorded > cutoff) else 0)},
        "evidence_audit": evidence_audit + [{"kind": "source_watermark", "status": "eligible_as_of_cutoff" if watermark_time_valid else "invalid",
                                             "reason_codes": [] if watermark_time_valid else ["watermark_time_missing_invalid_or_future"],
                                             "observed_at": source_watermark.get("observed_at"),
                                             "recorded_at": source_watermark.get("recorded_at")}],
        "realized_pnl": None,
        "realized_pnl_status": "blocked_missing_initial_notional_and_position_reconciliation_contract" if realized_mode_blocked else "not_applicable"})


def actualize_fill_evidence(actualization_case: Mapping[str, Any], as_of: str) -> dict:
    """Reconcile explicit fill/accounting evidence and calculate realized net P&L.

    Pure function: it trusts no implicit defaults and keeps every raw evidence row
    in denominators/audit, including malformed and post-cutoff rows.
    """
    cutoff = _time(as_of)
    if cutoff is None or not isinstance(actualization_case, Mapping):
        return _result("invalid", ["as_of_or_actualization_case_invalid"], payload={"realized_net_pnl": None})
    case = actualization_case
    reasons: list[str] = []
    def provenance_ok(row: Mapping[str, Any]) -> bool:
        ref, digest = row.get("source_ref"), row.get("source_hash")
        return (isinstance(ref, str) and bool(ref.strip()) and isinstance(digest, str)
                and len(digest) == 64 and all(char in "0123456789abcdefABCDEF" for char in digest))

    portfolio_id, portfolio_hash = case.get("portfolio_snapshot_id"), case.get("portfolio_snapshot_hash")
    currency, basis = case.get("currency"), case.get("price_basis")
    target_date, target_session = case.get("target_date"), case.get("target_session")
    calendar_id, calendar_hash = case.get("calendar_id"), case.get("calendar_hash")
    cash_tol = _number(case.get("cash_reconciliation_tolerance"))
    qty_tol = _number(case.get("quantity_reconciliation_tolerance"))
    if qty_tol is None:
        qty_tol = 0.0
    try:
        target_day = dt.date.fromisoformat(target_date) if isinstance(target_date, str) else None
    except ValueError:
        target_day = None
    if (not isinstance(portfolio_id, str) or not portfolio_id or not isinstance(portfolio_hash, str)
            or len(portfolio_hash) != 64 or any(char not in "0123456789abcdefABCDEF" for char in portfolio_hash)
            or not isinstance(currency, str) or not currency or not isinstance(basis, str) or not basis
            or not isinstance(calendar_id, str) or not calendar_id or not isinstance(calendar_hash, str)
            or len(calendar_hash) != 64 or any(char not in "0123456789abcdefABCDEF" for char in calendar_hash)
            or not isinstance(target_session, str) or not target_session
            or target_day is None or target_day.isoformat() != target_date
            or cash_tol is None or cash_tol < 0 or qty_tol < 0):
        return _result("invalid", ["case_identity_or_tolerance_invalid"], payload={"realized_net_pnl": None})
    try:
        zone = ZoneInfo(case.get("session_timezone"))
        session_today = cutoff.astimezone(zone).date()
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        return _result("invalid", ["session_timezone_invalid"], payload={"realized_net_pnl": None})
    if target_day >= session_today:
        return _result("incomplete", ["target_session_not_strictly_past"], payload={"realized_net_pnl": None})
    case_cutoff = _time(case.get("as_of"))
    if case_cutoff is None:
        return _result("invalid", ["case_as_of_invalid"], payload={"realized_net_pnl": None})
    evidence_cutoff = min(cutoff, case_cutoff)

    collections = {key: case.get(key) for key in ("requested_deltas", "fills", "cash_flows", "actual_costs", "corporate_actions")}
    counts = {f"{key}_raw": len(value) if isinstance(value, list) else 0 for key, value in collections.items()}
    for name, rows in collections.items():
        if not isinstance(rows, list):
            reasons.append(f"{name}_collection_missing")
            collections[name] = []
    counts["starting_positions_raw"] = len(case.get("starting_state", {}).get("positions", [])) if isinstance(case.get("starting_state"), Mapping) and isinstance(case.get("starting_state", {}).get("positions"), list) else 0
    counts["ending_positions_raw"] = len(case.get("terminal_state", {}).get("positions", [])) if isinstance(case.get("terminal_state"), Mapping) and isinstance(case.get("terminal_state", {}).get("positions"), list) else 0
    audit: list[dict] = []
    invalid_rows = future_rows = 0

    def timed(row: Any, kind: str, index: int) -> bool:
        nonlocal invalid_rows, future_rows
        if not isinstance(row, Mapping):
            invalid_rows += 1
            audit.append({"kind": kind, "index": index, "status": "invalid", "reason_codes": ["row_not_mapping"]})
            return False
        observed, recorded = _time(row.get("observed_at")), _time(row.get("recorded_at"))
        codes = []
        if observed is None or recorded is None:
            codes.append("observed_or_recorded_time_invalid")
            invalid_rows += 1
            reasons.append(f"{kind}_time_invalid")
        elif observed > evidence_cutoff or recorded > evidence_cutoff:
            codes.append("evidence_after_as_of")
            future_rows += 1
            reasons.append(f"{kind}_after_as_of")
        audit.append({"kind": kind, "index": index, "status": "invalid" if codes else "eligible_as_of",
                      "reason_codes": codes, "event_id": row.get("event_id")})
        return not codes

    state = case.get("starting_state")
    terminal = case.get("terminal_state")
    if not isinstance(state, Mapping) or not isinstance(terminal, Mapping):
        return _result("incomplete", ["starting_or_terminal_state_missing"], payload={"counts": counts, "realized_net_pnl": None})
    start_time_ok = timed(state, "starting_state", 0)
    end_time_ok = timed(terminal, "terminal_state", 0)
    for label, record in (("starting", state), ("terminal", terminal)):
        if not provenance_ok(record):
            reasons.append(f"{label}_source_identity_missing")
    if terminal.get("target_date") != target_date or terminal.get("target_session") != target_session:
        reasons.append("terminal_target_session_mismatch")
    if terminal.get("calendar_id") != calendar_id or terminal.get("calendar_hash") != calendar_hash:
        reasons.append("terminal_calendar_mismatch")
    if terminal.get("price_basis") != basis:
        reasons.append("terminal_price_basis_mismatch")

    def positions(record: Mapping[str, Any], side: str) -> dict[str, dict]:
        nonlocal invalid_rows, future_rows
        rows = record.get("positions")
        result: dict[str, dict] = {}
        if not isinstance(rows, list):
            reasons.append(f"{side}_positions_missing")
            return result
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                reasons.append(f"{side}_position_row_invalid")
                invalid_rows += 1
                audit.append({"kind": f"{side}_position", "index": index, "status": "invalid", "reason_codes": ["row_not_mapping"]})
                continue
            code = _code(row.get("code"))
            qty, price = _number(row.get("quantity")), _number(row.get("mark_price"))
            mark_at = _time(row.get("mark_at"))
            state_observed_at = _time(record.get("observed_at"))
            mark_session_date = mark_at.astimezone(zone).date().isoformat() if mark_at is not None else None
            mark_date_ok = (mark_at is not None and state_observed_at is not None
                            and mark_at <= state_observed_at and mark_at <= evidence_cutoff
                            and (side != "ending" or mark_session_date == target_date))
            if (code is None or code in result or qty is None or price is None or price < 0
                    or not mark_date_ok or row.get("currency") != currency or not provenance_ok(row)
                    or row.get("basis") != basis):
                reasons.append(f"{side}_position_invalid_or_duplicate")
                invalid_rows += 1
                if mark_at is not None and (mark_at > evidence_cutoff or (state_observed_at is not None and mark_at > state_observed_at)):
                    future_rows += 1
                audit.append({"kind": f"{side}_position", "index": index, "status": "invalid", "reason_codes": ["position_identity_quantity_price_or_basis_invalid"]})
                continue
            result[code] = {"quantity": qty, "price": price}
            audit.append({"kind": f"{side}_position", "index": index, "status": "eligible_as_of", "code": code})
        return result

    start_positions = positions(state, "starting")
    end_positions = positions(terminal, "ending")
    start_cash, end_cash = _number(state.get("cash_balance")), _number(terminal.get("ending_cash"))
    if start_cash is None or end_cash is None:
        reasons.append("starting_or_terminal_cash_invalid")
    for field, record in (("starting", state), ("terminal", terminal)):
        if record.get("currency") != currency:
            reasons.append(f"{field}_currency_mismatch")

    requested: dict[str, float] = {}
    req_rows = collections["requested_deltas"]
    if not isinstance(req_rows, list):
        reasons.append("requested_deltas_missing")
        req_rows = []
    for i, row in enumerate(req_rows):
        if not isinstance(row, Mapping):
            invalid_rows += 1
            reasons.append("requested_delta_invalid")
            continue
        code, delta = _code(row.get("code")), _number(row.get("quantity_delta"))
        if code is None or code in requested or delta is None or not provenance_ok(row):
            invalid_rows += 1
            reasons.append("requested_delta_invalid_or_duplicate")
            continue
        requested[code] = delta
    fills_by_code: dict[str, float] = {}
    fill_event_ids: set[str] = set()
    fill_cash = fee_total = 0.0
    event_ids: set[str] = set()

    def event_id_ok(row: Mapping[str, Any], field: str) -> bool:
        ident = row.get(field)
        if not isinstance(ident, str) or not ident or ident in event_ids:
            reasons.append("event_id_missing_or_duplicate")
            return False
        event_ids.add(ident)
        return True

    fills = collections["fills"] if isinstance(collections["fills"], list) else []
    for i, row in enumerate(fills):
        ok = timed(row, "fill", i)
        if not isinstance(row, Mapping):
            reasons.append("fill_row_invalid")
            continue
        ok = event_id_ok(row, "fill_id") and ok
        if isinstance(row.get("fill_id"), str):
            fill_event_ids.add(row["fill_id"])
        code = _code(row.get("code")); qty = _number(row.get("quantity")); price = _number(row.get("price")); fees = _number(row.get("fees"))
        side = row.get("side")
        if (code is None or code not in requested or qty is None or qty <= 0 or price is None or price <= 0 or fees is None or fees < 0
                or side not in {"buy", "sell"} or row.get("currency") != currency or row.get("target_date") != target_date
                or row.get("target_session") != target_session or row.get("basis") != basis
                or not provenance_ok(row)):
            reasons.append("fill_identity_or_amount_invalid")
            invalid_rows += 1
            ok = False
        if ok:
            signed = qty if side == "buy" else -qty
            fills_by_code[code] = fills_by_code.get(code, 0.0) + signed
            fill_cash += (-qty * price if side == "buy" else qty * price) - fees
            fee_total += fees
    if not fills:
        reasons.append("fill_evidence_missing")

    action_by_code: dict[str, float] = {}; action_cash = 0.0
    actions = collections["corporate_actions"] if isinstance(collections["corporate_actions"], list) else []
    for i, row in enumerate(actions):
        ok = timed(row, "corporate_action", i)
        if not isinstance(row, Mapping):
            reasons.append("corporate_action_invalid"); continue
        ok = event_id_ok(row, "action_id") and ok
        code = _code(row.get("code")); delta = _number(row.get("quantity_delta")); cash = _number(row.get("cash_in_lieu"))
        if (code is None or delta is None or cash is None or row.get("currency") != currency
                or row.get("effective_session") != target_session or not provenance_ok(row)):
            reasons.append("corporate_action_fields_invalid"); invalid_rows += 1; ok = False
        if ok:
            action_by_code[code] = action_by_code.get(code, 0.0) + delta
            action_cash += cash

    cash_flow_total = external_flow = investment_income = 0.0
    cash_flows = collections["cash_flows"] if isinstance(collections["cash_flows"], list) else []
    for i, row in enumerate(cash_flows):
        ok = timed(row, "cash_flow", i)
        if not isinstance(row, Mapping):
            reasons.append("cash_flow_invalid"); continue
        ok = event_id_ok(row, "flow_id") and ok
        amount, kind = _number(row.get("amount")), row.get("kind")
        if (amount is None or kind not in {"external_capital", "investment_income"}
                or row.get("currency") != currency or not provenance_ok(row)):
            reasons.append("cash_flow_fields_invalid"); invalid_rows += 1; ok = False
        if ok:
            cash_flow_total += amount
            if kind == "external_capital": external_flow += amount
            else: investment_income += amount

    costs = collections["actual_costs"] if isinstance(collections["actual_costs"], list) else []
    actual_cost_total = 0.0; seen_fee_duplicate = set()
    for i, row in enumerate(costs):
        ok = timed(row, "actual_cost", i)
        if not isinstance(row, Mapping):
            reasons.append("actual_cost_invalid"); continue
        ok = event_id_ok(row, "cost_id") and ok
        amount = _number(row.get("amount")); ident = row.get("cost_id")
        if amount is None or amount < 0 or row.get("currency") != currency or not provenance_ok(row):
            reasons.append("actual_cost_fields_invalid"); invalid_rows += 1; ok = False
        if ident in seen_fee_duplicate or row.get("fill_id") in fill_event_ids:
            reasons.append("duplicate_cost_event"); ok = False
        seen_fee_duplicate.add(ident)
        if ok: actual_cost_total += amount

    quantity_reconciliation = {}
    for code in sorted(set(start_positions) | set(end_positions) | set(requested) | set(fills_by_code) | set(action_by_code)):
        start_qty = start_positions.get(code, {}).get("quantity")
        end_qty = end_positions.get(code, {}).get("quantity")
        if start_qty is None or end_qty is None:
            reasons.append("position_denominator_incomplete")
            quantity_reconciliation[code] = {"status": "incomplete", "starting_quantity": start_qty,
                "filled_delta": fills_by_code.get(code, 0.0), "action_delta": action_by_code.get(code, 0.0), "ending_quantity": end_qty}
            continue
        expected = start_qty + fills_by_code.get(code, 0.0) + action_by_code.get(code, 0.0)
        residual = requested.get(code, 0.0) - fills_by_code.get(code, 0.0)
        ok = abs(expected - end_qty) <= qty_tol
        if not ok: reasons.append("quantity_reconciliation_mismatch")
        quantity_reconciliation[code] = {"status": "reconciled" if ok else "mismatch", "starting_quantity": start_qty,
            "filled_delta": fills_by_code.get(code, 0.0), "action_delta": action_by_code.get(code, 0.0),
            "expected_ending_quantity": expected, "ending_quantity": end_qty,
            "requested_residual_quantity": residual}

    expected_cash = None if start_cash is None else start_cash + fill_cash + cash_flow_total + action_cash - actual_cost_total
    cash_ok = expected_cash is not None and end_cash is not None and abs(expected_cash - end_cash) <= cash_tol
    if not cash_ok: reasons.append("cash_reconciliation_mismatch")
    start_nav = None; terminal_nav = None; pnl = None
    if start_cash is not None and set(start_positions) == set(end_positions):
        try:
            start_nav = start_cash + math.fsum(item["quantity"] * item["price"] for item in start_positions.values())
            terminal_nav = end_cash + math.fsum(item["quantity"] * item["price"] for item in end_positions.values()) if end_cash is not None else None
            if terminal_nav is not None and cash_ok and not reasons:
                pnl = terminal_nav - start_nav - external_flow
        except (OverflowError, ValueError):
            reasons.append("nav_numeric_overflow")
    else:
        reasons.append("starting_terminal_position_universe_mismatch")
    requested_n = len(req_rows); filled_n = partial_n = unfilled_n = 0
    for code, delta in requested.items():
        done = fills_by_code.get(code, 0.0)
        if abs(done) <= qty_tol: unfilled_n += 1
        elif abs(delta - done) <= qty_tol: filled_n += 1
        else: partial_n += 1
    counts.update({"invalid_rows": invalid_rows, "future_rows": future_rows,
        "requested_members": requested_n, "filled_members": filled_n,
        "partial_members": partial_n, "unfilled_members": unfilled_n})
    complete = pnl is not None and not reasons and invalid_rows == 0 and future_rows == 0 and start_time_ok and end_time_ok
    if not complete:
        pnl = None
    return _result("actualized_fill_evidence" if complete else "incomplete",
        [] if complete else sorted(set(reasons or ["evidence_incomplete"])), payload={
            "portfolio_snapshot_id": portfolio_id, "portfolio_snapshot_hash": portfolio_hash,
            "as_of": _time(as_of).isoformat(), "currency": currency, "status_detail": "reconciled" if complete else "evidence_not_fully_reconciled",
            "counts": counts, "evidence_audit": audit, "quantity_reconciliation": quantity_reconciliation,
            "cash_reconciliation": {"expected_ending_cash": expected_cash, "actual_ending_cash": end_cash,
                                    "tolerance": cash_tol, "status": "reconciled" if cash_ok else "mismatch"},
            "starting_nav": start_nav, "terminal_nav": terminal_nav, "realized_net_pnl": pnl,
            "gross_trading_cash_movement": fill_cash + fee_total,
            "fill_fees": fee_total, "actual_nonfill_costs": actual_cost_total,
            "external_capital_flows": external_flow, "investment_income": investment_income,
            "corporate_action_cash_in_lieu": action_cash, "terminal_cash": end_cash,
            "not_modeled": list(_NOT_MODELED)})


def _empty_maturity_counts(requested: int) -> dict:
    return {"requested": requested, "matured": 0, "pending": 0, "missing": 0,
            "incomplete": 0, "invalid": requested, "filled": 0, "unfilled": requested}


def _fill_actualization(execution: Mapping[str, Any], weights: Mapping[str, float],
                        cash_weight: float, estimated_cost: float) -> dict:
    fills = execution.get("fills")
    return _result("data_incomplete", ["initial_notional_position_quantity_and_dated_valuation_contract_required"],
        payload={"path": "fill_backed_actualization", "realized_net_pnl": None,
                 "fill_events_raw": len(fills) if isinstance(fills, list) else 0,
                 "requested_codes": sorted(weights), "cash_weight": cash_weight,
                 "estimated_cost_fraction": estimated_cost,
                 "blocked_fields": ["initial_portfolio_notional", "position_quantities_before_and_after",
                                    "dated_terminal_valuation_with_price_basis", "cashflow_reconciliation"]})
