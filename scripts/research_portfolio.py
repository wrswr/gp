"""Offline, explicit-input CLI for local C4 portfolio research records.

Run from the repository root with python -m scripts.research_portfolio.
Reports are research references only and never trading instructions.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from analysis.portfolio.forecast import (
    align_member_forecasts,
    aggregate_scenarios,
    canonicalize_portfolio_request,
    evaluate_maturity,
    actualize_fill_evidence,
)
from data_store.portfolio_snapshot_repo import (
    PortfolioSnapshotRepository,
    RepositoryError,
    canonical_hash,
)


_ALGORITHM_VERSION = "portfolio-c4-cli-v1"
_SNAPSHOT_SCHEMA = "portfolio-c4-snapshot-v1"
_DISCLAIMER = "研究参考，不构成买卖建议/指令"
_BUILD_FIELDS = {
    "allocation",
    "forecasts",
    "as_of",
    "calendar",
    "adjustment",
    "cash_assumption",
    "cost_schedule",
    "scenarios",
    "cash_returns",
}


class CliFailure(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliFailure("arguments_invalid", message)


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid_json_constant:{value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate_json_key:{key}")
        result[key] = value
    return result


def _load_object(path_text: str) -> dict:
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        raise CliFailure("path_must_be_absolute", "JSON input path must be absolute")
    if not path.is_file():
        raise CliFailure("input_file_missing", "explicit JSON input file does not exist")
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(
                handle,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise CliFailure("input_json_invalid", str(exc)) from None
    if not isinstance(value, dict):
        raise CliFailure("input_must_be_object", "top-level JSON value must be an object")
    return value


def _require_absolute_root(root_text: str) -> str:
    root = Path(root_text).expanduser()
    if not root.is_absolute():
        raise CliFailure("root_must_be_absolute", "repository root must be explicit and absolute")
    return str(root)


def _emit(value: dict, stream: Any = sys.stdout) -> None:
    stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")


def _failure(code: str, message: str) -> dict:
    return {
        "schema_version": _SNAPSHOT_SCHEMA,
        "status": "error",
        "error": {"code": code, "message": message},
        "effect_status": "not_confirmed",
        "external_gate": "pending",
        "disclaimer": _DISCLAIMER,
    }


def _check_fields(value: dict, allowed: set[str], required: set[str], label: str) -> None:
    unknown = sorted(set(value) - allowed)
    missing = sorted(required - set(value))
    if unknown:
        raise CliFailure(f"{label}_unknown_fields", ",".join(unknown))
    if missing:
        raise CliFailure(f"{label}_required_fields_missing", ",".join(missing))


def _build(args: argparse.Namespace) -> dict:
    root = _require_absolute_root(args.root)
    supplied_request = _load_object(args.input)
    canonical = canonicalize_portfolio_request(supplied_request)
    if canonical.get("status") != "canonical":
        raise CliFailure(
            "request_canonicalization_failed",
            ",".join(canonical.get("reason_codes", [])),
        )
    request = canonical["request"]
    required = {
        "allocation",
        "forecasts",
        "as_of",
        "calendar",
        "adjustment",
        "cash_assumption",
        "cost_schedule",
    }
    _check_fields(request, _BUILD_FIELDS, required, "build_input")
    if not isinstance(request["forecasts"], list):
        raise CliFailure("forecasts_invalid", "forecasts must be an explicit JSON array")
    for field in ("allocation", "calendar", "adjustment", "cash_assumption", "cost_schedule"):
        if not isinstance(request[field], dict):
            raise CliFailure(f"{field}_invalid", f"{field} must be a JSON object")
    if "scenarios" in request and not isinstance(request["scenarios"], list):
        raise CliFailure("scenarios_invalid", "scenarios must be an explicit JSON array")
    if "cash_returns" in request and not isinstance(request["cash_returns"], dict):
        raise CliFailure("cash_returns_invalid", "cash_returns must be a JSON object")

    aligned = align_member_forecasts(
        allocation=request["allocation"],
        forecasts=request["forecasts"],
        as_of=request["as_of"],
        calendar=request["calendar"],
        adjustment=request["adjustment"],
        cash_assumption=request["cash_assumption"],
        cost_schedule=request["cost_schedule"],
    )
    if aligned.get("status") in {"invalid_input", "incompatible"}:
        raise CliFailure(
            "forecast_reference_rejected",
            ",".join(aligned.get("reason_codes", [])),
        )
    forecast_result = None
    if "scenarios" in request or "cash_returns" in request:
        if "scenarios" not in request or "cash_returns" not in request:
            raise CliFailure(
                "scenario_inputs_incomplete",
                "scenarios and cash_returns must be supplied together",
            )
        for scenario in request["scenarios"]:
            if not isinstance(scenario, dict) or set(scenario) != {
                "scenario_id",
                "member_cumulative_returns",
            }:
                raise CliFailure(
                    "scenario_schema_invalid",
                    "each scenario requires only scenario_id and member_cumulative_returns",
                )
        forecast_result = aggregate_scenarios(
            aligned=aligned,
            scenarios=request["scenarios"],
            cash_returns=request["cash_returns"],
            cost_schedule=request["cost_schedule"],
        )
        if forecast_result.get("status") == "invalid_input":
            raise CliFailure(
                "scenario_reference_rejected",
                ",".join(forecast_result.get("reason_codes", [])),
            )

    identity_material = {
        "algorithm_version": _ALGORITHM_VERSION,
        "canonical_request_hash": canonical["input_hash"],
        "aligned_reference_hash": aligned.get("input_hash"),
        "scenario_reference_hash": (
            forecast_result.get("input_hash") if forecast_result is not None else None
        ),
        "effect_status": "not_confirmed",
        "external_gate": "pending",
    }
    identity = canonical_hash(identity_material)
    snapshot = {
        "schema_version": _SNAPSHOT_SCHEMA,
        "snapshot_id": f"portfolio-c4-v1:{identity}",
        "algorithm_version": _ALGORITHM_VERSION,
        "canonical_request_hash": canonical["input_hash"],
        "request_denominators": canonical.get("row_denominators", {}),
        "request": request,
        "aligned_reference": aligned,
        "scenario_reference": forecast_result,
        "effect_status": "not_confirmed",
        "external_gate": "pending",
        "disclaimer": _DISCLAIMER,
    }
    repository = PortfolioSnapshotRepository(root)
    stored = repository.create_snapshot(snapshot)
    return {
        "schema_version": _SNAPSHOT_SCHEMA,
        "status": "stored",
        "snapshot_id": stored["snapshot_id"],
        "content_hash": stored["content_hash"],
        "aligned_reference": aligned,
        "scenario_reference": forecast_result,
        "effect_status": "not_confirmed",
        "external_gate": "pending",
        "disclaimer": _DISCLAIMER,
    }


def _show(args: argparse.Namespace) -> dict:
    root = _require_absolute_root(args.root)
    repository = PortfolioSnapshotRepository(root)
    snapshot = repository.get_snapshot(args.snapshot_id)
    events = repository.list_events(args.snapshot_id)
    labels = repository.list_labels(args.snapshot_id)
    return {
        "schema_version": _SNAPSHOT_SCHEMA,
        "status": "read",
        "snapshot": snapshot,
        "events": events,
        "labels": labels,
        "effect_status": "not_confirmed",
        "external_gate": "pending",
        "disclaimer": _DISCLAIMER,
    }


def _append_review(args: argparse.Namespace) -> dict:
    root = _require_absolute_root(args.root)
    payload = _load_object(args.input)
    _check_fields(payload, {"event", "idempotency_key"}, {"event", "idempotency_key"}, "review_input")
    event = payload["event"]
    key = payload["idempotency_key"]
    if not isinstance(event, dict) or not isinstance(key, str) or not key.strip():
        raise CliFailure("review_input_invalid", "event and idempotency_key are required")
    required = {"event_type", "recorded_at", "observed_at", "source_refs", "source_hashes"}
    missing = sorted(required - set(event))
    if missing:
        raise CliFailure("review_event_provenance_missing", ",".join(missing))
    if not isinstance(event["event_type"], str) or event["event_type"] not in {
        "fill",
        "valuation",
        "drift",
        "cost",
        "review",
        "maturity_evidence",
        "actualization_case",
    }:
        raise CliFailure("review_event_type_invalid", "event_type is not a supported append-only evidence kind")
    repository = PortfolioSnapshotRepository(root)
    stored = repository.append_event(args.snapshot_id, event, key)
    return {
        "schema_version": _SNAPSHOT_SCHEMA,
        "status": "appended",
        "event": stored,
        "effect_status": "not_confirmed",
        "external_gate": "pending",
        "disclaimer": _DISCLAIMER,
    }


def _evaluate_maturity(args: argparse.Namespace) -> dict:
    root = _require_absolute_root(args.root)
    payload = _load_object(args.input)
    _check_fields(
        payload,
        {"source_watermark", "evaluation_mode"},
        {"source_watermark", "evaluation_mode"},
        "maturity_input",
    )
    if not isinstance(payload["source_watermark"], dict):
        raise CliFailure("source_watermark_invalid", "source_watermark must be an explicit JSON object")
    mode = payload["evaluation_mode"]
    if not isinstance(mode, str) or mode not in {"forecast_label", "fill_realized"}:
        raise CliFailure("evaluation_mode_invalid", "evaluation_mode must be explicit and supported")

    repository = PortfolioSnapshotRepository(root)
    snapshot = repository.get_snapshot(args.snapshot_id)
    request = snapshot.get("request")
    if not isinstance(request, dict):
        raise CliFailure("snapshot_request_invalid", "stored request must be an object")
    allocation = request.get("allocation")
    if not isinstance(allocation, dict):
        raise CliFailure("snapshot_allocation_invalid", "stored allocation must be an object")
    weights = allocation.get("weights")
    if not isinstance(weights, dict):
        raise CliFailure("snapshot_weights_invalid", "stored allocation weights must be an object")
    aligned = snapshot.get("aligned_reference")
    if not isinstance(aligned, dict):
        raise CliFailure("aligned_reference_invalid", "stored aligned reference must be an object")
    groups = aligned.get("groups")
    calendar = aligned.get("calendar")
    if not isinstance(groups, list) or not groups:
        raise CliFailure("maturity_groups_missing", "snapshot has no aligned forecast groups")
    if not isinstance(calendar, dict):
        raise CliFailure("maturity_calendar_invalid", "stored aligned calendar must be an object")

    label_page = repository.list_labels(args.snapshot_id)
    event_page = repository.list_events(args.snapshot_id)
    if not isinstance(label_page, dict) or not isinstance(label_page.get("records"), list):
        raise CliFailure("label_collection_invalid", "stored label collection is malformed")
    if not isinstance(event_page, dict) or not isinstance(event_page.get("records"), list):
        raise CliFailure("event_collection_invalid", "stored event collection is malformed")
    labels = label_page["records"]
    events = event_page["records"]
    if any(not isinstance(item, dict) for item in labels + events):
        raise CliFailure("evidence_record_invalid", "stored evidence records must be objects")
    fills = [item for item in events if item.get("event_type") == "fill"]
    costs = [item for item in events if item.get("event_type") == "cost"]

    evaluations = []
    for group_index, group in enumerate(groups):
        if not isinstance(group, dict):
            raise CliFailure("maturity_group_invalid", f"group {group_index} must be an object")
        group_key = group.get("key")
        if (not isinstance(group_key, list) or len(group_key) < 2
                or isinstance(group_key[1], bool) or not isinstance(group_key[1], int)
                or group_key[1] < 1):
            raise CliFailure("maturity_group_key_invalid", f"group {group_index} has no valid horizon key")
        group_members = group.get("members")
        if not isinstance(group_members, list) or not group_members:
            raise CliFailure("maturity_group_members_invalid", f"group {group_index} has no member records")
        by_code = {}
        for member_index, member in enumerate(group_members):
            if not isinstance(member, dict):
                raise CliFailure(
                    "maturity_member_invalid",
                    f"group {group_index} member {member_index} must be an object",
                )
            code = member.get("code")
            forecast = member.get("forecast")
            if not isinstance(code, str) or not code or not isinstance(forecast, dict):
                raise CliFailure(
                    "maturity_member_shape_invalid",
                    f"group {group_index} member {member_index} lacks code/forecast object",
                )
            if code in by_code:
                raise CliFailure("maturity_member_duplicate", f"group {group_index} has duplicate code {code}")
            if code not in weights:
                raise CliFailure("maturity_member_unrequested", f"group {group_index} has unrequested code {code}")
            by_code[code] = member
        first_forecast = group_members[0]["forecast"]
        identity = {
            "snapshot_id": snapshot["snapshot_id"],
            "input_hash": snapshot["content_hash"],
            "target_date": first_forecast.get("target_date"),
            "target_definition_version": first_forecast.get("target_definition_version"),
            "price_adjustment_basis": first_forecast.get("price_adjustment_basis"),
            "return_units": first_forecast.get("return_units"),
            "horizon_sessions": first_forecast.get("horizon_sessions"),
            "calendar_hash": calendar.get("input_hash"),
            "session_timezone": calendar.get("session_timezone"),
            "target_session_index": calendar.get("target_session_index"),
        }
        members = []
        for code, weight in weights.items():
            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight < 0:
                raise CliFailure("snapshot_weight_invalid", f"weight for {code} is malformed")
            if not isinstance(code, str) or not code:
                raise CliFailure("snapshot_member_code_invalid", "stored allocation member code is malformed")
            if weight == 0:
                continue
            member = by_code.get(code)
            source = member.get("forecast", {}) if isinstance(member, dict) else {}
            members.append({
                "code": code,
                "weight": weight,
                "forecast_id": member.get("forecast_id") if isinstance(member, dict) else None,
                "forecast_hash": member.get("content_hash") if isinstance(member, dict) else None,
                "target_date": source.get("target_date", identity["target_date"]),
                "target_definition_version": source.get(
                    "target_definition_version", identity["target_definition_version"]
                ),
                "price_adjustment_basis": source.get(
                    "price_adjustment_basis", identity["price_adjustment_basis"]
                ),
                "return_units": source.get("return_units", identity["return_units"]),
                "horizon_sessions": source.get("horizon_sessions", identity["horizon_sessions"]),
            })
        result = evaluate_maturity(
            forecast_identity=identity,
            members=members,
            labels=labels,
            source_watermark=payload["source_watermark"],
            evaluation_as_of=args.as_of,
            evaluation_mode=mode,
            fills=fills,
            costs=costs,
        )
        if not isinstance(result, dict):
            raise CliFailure("maturity_result_invalid", f"group {group_index} returned a non-object result")
        if result.get("status") == "invalid":
            raise CliFailure(
                "maturity_evaluation_invalid",
                ",".join(result.get("reason_codes", [])),
            )
        counts = result.get("counts")
        reconciliation = result.get("denominator_reconciliation")
        if (not isinstance(counts, dict) or counts.get("requested") != len(members)
                or not isinstance(reconciliation, dict)
                or reconciliation.get("requested") != len(members)
                or reconciliation.get("classified") != len(members)
                or reconciliation.get("reconciles") is not True):
            raise CliFailure(
                "maturity_denominator_mismatch",
                f"group {group_index} maturity result does not reconcile its requested members",
            )
        evaluations.append({"group_key": group_key, "result": result})

    evaluated_keys = [item["group_key"] for item in evaluations]
    group_denominators = {
        "requested_groups": len(groups),
        "evaluated_groups": len(evaluations),
        "requested_group_keys": [group.get("key") if isinstance(group, dict) else None for group in groups],
        "evaluated_group_keys": evaluated_keys,
        "reconciles": len(evaluations) == len(groups) and len(evaluated_keys) == len(groups),
    }
    if not group_denominators["reconciles"]:
        raise CliFailure("maturity_group_denominator_mismatch", "requested and evaluated groups do not reconcile")
    return {
        "schema_version": _SNAPSHOT_SCHEMA,
        "status": "evaluated",
        "snapshot_id": snapshot["snapshot_id"],
        "evaluation_as_of": args.as_of,
        "source_watermark": payload["source_watermark"],
        "group_denominators": group_denominators,
        "evaluations": evaluations,
        "effect_status": "not_confirmed",
        "external_gate": "pending",
        "disclaimer": _DISCLAIMER,
    }

def _actualize_fills(args: argparse.Namespace) -> dict:
    root = _require_absolute_root(args.root)
    repository = PortfolioSnapshotRepository(root)
    snapshot = repository.get_snapshot(args.snapshot_id)
    event_page = repository.list_events(args.snapshot_id)
    if not isinstance(event_page, dict) or not isinstance(event_page.get("records"), list):
        raise CliFailure("event_collection_invalid", "stored event collection is malformed")
    events = event_page["records"]
    if any(not isinstance(event, dict) for event in events):
        raise CliFailure("evidence_record_invalid", "stored evidence records must be objects")
    collection_counts = event_page.get("counts")
    if (not isinstance(collection_counts, dict)
            or collection_counts.get("total") != len(events)
            or collection_counts.get("returned") != len(events)):
        raise CliFailure("event_denominator_invalid", "repository event collection did not return its full denominator")
    cases = [event for event in events if event.get("event_type") == "actualization_case"]
    matching_cases = [
        event for event in cases
        if isinstance(event.get("actualization_case"), dict)
        and event["actualization_case"].get("portfolio_snapshot_id") == snapshot.get("snapshot_id")
        and event["actualization_case"].get("portfolio_snapshot_hash") == snapshot.get("content_hash")
    ]
    event_denominator = {
        "events_raw": collection_counts["total"],
        "events_returned": len(events),
        "actualization_cases_raw": len(cases),
        "matching_actualization_cases": len(matching_cases),
        "expected_actualization_cases": 1,
        "reconciles": len(cases) == 1 and len(matching_cases) == 1,
    }
    if not cases:
        return {
            "schema_version": _SNAPSHOT_SCHEMA,
            "status": "incomplete",
            "snapshot_id": snapshot["snapshot_id"],
            "as_of": args.as_of,
            "error": {"code": "actualization_case_missing"},
            "event_denominator": event_denominator,
            "actualization_result": {
                "status": "incomplete",
                "reason_codes": ["actualization_case_missing"],
                "realized_net_pnl": None,
                "counts": {"actualization_cases_raw": 0, "actualization_cases_requested": 1},
            },
            "realized_net_pnl": None,
            "effect_status": "not_confirmed",
            "external_gate": "pending",
            "disclaimer": _DISCLAIMER,
        }
    if len(cases) != 1:
        return {
            "schema_version": _SNAPSHOT_SCHEMA,
            "status": "error",
            "snapshot_id": snapshot["snapshot_id"],
            "as_of": args.as_of,
            "error": {"code": "actualization_case_ambiguous"},
            "event_denominator": event_denominator,
            "realized_net_pnl": None,
            "effect_status": "not_confirmed",
            "external_gate": "pending",
            "disclaimer": _DISCLAIMER,
        }

    case = cases[0].get("actualization_case")
    if isinstance(case, dict) and (
            case.get("portfolio_snapshot_id") != snapshot.get("snapshot_id")
            or case.get("portfolio_snapshot_hash") != snapshot.get("content_hash")):
        return {
            "schema_version": _SNAPSHOT_SCHEMA,
            "status": "error",
            "snapshot_id": snapshot["snapshot_id"],
            "as_of": args.as_of,
            "error": {"code": "actualization_snapshot_binding_mismatch"},
            "event_denominator": event_denominator,
            "realized_net_pnl": None,
            "effect_status": "not_confirmed",
            "external_gate": "pending",
            "disclaimer": _DISCLAIMER,
        }

    result = actualize_fill_evidence(case, args.as_of)
    if not isinstance(result, dict):
        raise CliFailure("actualization_result_invalid", "domain evaluator returned a non-object result")
    result_status = result.get("status")
    if result_status == "invalid":
        return {
            "schema_version": _SNAPSHOT_SCHEMA,
            "status": "error",
            "snapshot_id": snapshot["snapshot_id"],
            "as_of": args.as_of,
            "error": {
                "code": "actualization_evidence_invalid",
                "reason_codes": result.get("reason_codes", []),
            },
            "event_denominator": event_denominator,
            "actualization_result": result,
            "realized_net_pnl": None,
            "effect_status": "not_confirmed",
            "external_gate": "pending",
            "disclaimer": _DISCLAIMER,
        }
    return {
        "schema_version": _SNAPSHOT_SCHEMA,
        "status": result_status,
        "snapshot_id": snapshot["snapshot_id"],
        "as_of": args.as_of,
        "event_denominator": event_denominator,
        "actualization_result": result,
        "realized_net_pnl": result.get("realized_net_pnl"),
        "effect_status": "not_confirmed",
        "external_gate": "pending",
        "disclaimer": _DISCLAIMER,
    }

def _parser() -> JsonArgumentParser:
    parser = JsonArgumentParser(
        description="Offline C4 portfolio research CLI. " + _DISCLAIMER,
    )
    commands = parser.add_subparsers(dest="command", required=True, parser_class=JsonArgumentParser)

    build = commands.add_parser("build", help="align explicit forecast evidence and store an immutable snapshot")
    build.add_argument("--input", required=True, help="absolute path to explicit JSON request")
    build.add_argument("--root", required=True, help="absolute local repository root")
    build.set_defaults(handler=_build)

    show = commands.add_parser("show", help="read one snapshot and its full event/label collections")
    show.add_argument("--snapshot-id", required=True)
    show.add_argument("--root", required=True, help="absolute local repository root")
    show.set_defaults(handler=_show)

    review = commands.add_parser("append-review", help="append explicit, sourced review evidence")
    review.add_argument("--snapshot-id", required=True)
    review.add_argument("--input", required=True, help="absolute path to explicit event JSON")
    review.add_argument("--root", required=True, help="absolute local repository root")
    review.set_defaults(handler=_append_review)

    maturity = commands.add_parser("evaluate-maturity", help="evaluate explicit maturity evidence at a cutoff")
    maturity.add_argument("--snapshot-id", required=True)
    maturity.add_argument("--input", required=True, help="absolute path to explicit watermark/mode JSON")
    maturity.add_argument("--as-of", required=True, help="explicit cutoff; no current-time default")
    maturity.add_argument("--root", required=True, help="absolute local repository root")
    maturity.set_defaults(handler=_evaluate_maturity)

    actualize = commands.add_parser("actualize-fills", help="reconcile one explicit fill-backed actualization case")
    actualize.add_argument("--root", required=True, help="absolute local repository root")
    actualize.add_argument("--snapshot-id", required=True)
    actualize.add_argument("--as-of", required=True, help="explicit timezone-aware evidence cutoff")
    actualize.set_defaults(handler=_actualize_fills)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        result = args.handler(args)
        _emit(result)
        return 0 if result.get("status") not in {"error", "invalid"} else 2
    except CliFailure as exc:
        _emit(_failure(exc.code, str(exc)), sys.stderr)
        return 2
    except (RepositoryError, OSError, TypeError, ValueError, OverflowError) as exc:
        _emit(_failure(type(exc).__name__, str(exc)), sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
















