"""Authenticated orchestration for formally admitted daily forecasts.

The evidence resolver is an application-owned dependency. HTTP payloads may
select a security/range/model, but they never provide source contracts,
calendar attestations, identity evidence, or signed provenance.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping
import uuid
from zoneinfo import ZoneInfo

from analysis.c6_kronos_daily_adapter import build_kronos_daily_snapshot
from analysis import daily_forecast_service as daily_forecast_module
from analysis.daily_forecast_service import DailyForecastService
from analysis.quant_contracts import build_kline_input_contract
from data_store.daily_forecast_input_reader import read_local_daily_input
from data_store.daily_forecast_repo import DailyForecastRepository
from research.c6_p3_adapter import assess_target_contract_compatibility
from webui.services.user_context import current_user_id


def _unavailable(reason: str, *, admission: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Report a missing/invalid runtime prerequisite without claiming abstention."""
    return {
        "success": False,
        "status": "unavailable",
        "persisted": False,
        "forecast": None,
        "target_contract_compatibility": None,
        "admission": dict(admission) if isinstance(admission, Mapping) else None,
        "reasons": [reason],
    }


def _blocked(reason: str, *, admission: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Compatibility alias for the formal prerequisite gate."""
    return _unavailable(reason, admission=admission)


def _refresh_content_hash(snapshot: dict[str, Any]) -> None:
    """Rebind the persisted content digest after adding C6 evidence metadata."""
    snapshot.pop("content_hash", None)
    payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    snapshot["content_hash"] = hashlib.sha256(payload).hexdigest()


def _baseline_model_ref(model: str) -> dict[str, str]:
    """Return a server-pinned implementation identity for deterministic models."""
    model_id = {
        "B0": "zero-return-b0-v1",
        "B1": "legacy-drift-b1-v1",
        "B2": "asym-shrink-b2-v1",
    }[model]
    module_path = Path(str(daily_forecast_module.__file__))
    digest = hashlib.sha256()
    with module_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"model_id": model_id, "implementation_hash": digest.hexdigest()}


def _clock_utc(clock: Callable[[], datetime] | None) -> datetime:
    value = clock() if callable(clock) else datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("forecast_generation_clock_must_be_timezone_aware")
    return value.astimezone(timezone.utc)


def _calendar_reference(value: Any) -> dict[str, Any] | None:
    """Accept only the complete P3 calendar identity carried by signed evidence."""
    required = {
        "exchange", "source", "version", "as_of", "covered_from",
        "covered_through", "open_dates", "complete",
    }
    if not isinstance(value, Mapping) or not required.issubset(value):
        return None
    if any(not isinstance(value.get(key), str) or not value[key].strip()
           for key in ("exchange", "source", "version", "as_of", "covered_from", "covered_through")):
        return None
    dates = value.get("open_dates")
    if (value.get("complete") is not True or not isinstance(dates, list)
            or not dates or any(not isinstance(item, str) for item in dates)):
        return None
    try:
        parsed = [date.fromisoformat(item).isoformat() for item in dates]
        covered_from = date.fromisoformat(value["covered_from"]).isoformat()
        covered_through = date.fromisoformat(value["covered_through"]).isoformat()
    except ValueError:
        return None
    if (parsed != dates or parsed != sorted(set(parsed))
            or covered_from != value["covered_from"]
            or covered_through != value["covered_through"]
            or covered_from > parsed[0] or covered_through < parsed[-1]):
        return None
    return {key: value[key] for key in required}


def run_formal_daily_forecast(
    *,
    code: str,
    requested_start: str,
    requested_end: str,
    model: str,
    evidence_resolver: Callable[..., Mapping[str, Any] | None] | None,
    connection_factory: Callable[[], Any],
    user_data_root: str | Path,
    input_reader: Callable[..., Mapping[str, Any]] = read_local_daily_input,
    kronos_runner: Callable[..., tuple[list[dict[str, Any]], Mapping[str, Any]]] | None = None,
    kronos_model_ref: Mapping[str, Any] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Run and archive only after server-resolved point-in-time evidence passes.

    This function intentionally has no browser-row, contract, evidence, or
    user-ID argument. A trusted resolver can be installed by the application;
    until then the formal path fails closed before opening the database.
    """
    normalized_code = str(code or "").strip()
    if not normalized_code or len(normalized_code) > 32:
        return _blocked("stock_code_invalid")
    try:
        start_day = date.fromisoformat(str(requested_start)).isoformat()
        end_day = date.fromisoformat(str(requested_end)).isoformat()
    except (TypeError, ValueError):
        return _blocked("requested_range_invalid")
    if start_day > end_day:
        return _blocked("requested_range_invalid")
    if not isinstance(model, str) or model.upper() not in {"B0", "B1"}:
        reason = "kronos_not_admitted_for_formal_forecast" if isinstance(model, str) and model.upper() == "KRONOS" else "daily_forecast_model_not_enabled_in_p3"
        return _blocked(reason)
    model = model.upper()
    if model == "KRONOS" and not callable(kronos_runner):
        return _blocked("kronos_daily_runner_not_configured")
    if model == "KRONOS" and (
            not isinstance(kronos_model_ref, Mapping)
            or not kronos_model_ref.get("weights_sha256")
            or not kronos_model_ref.get("tokenizer_sha256")):
        return _blocked("kronos_model_identity_unavailable")
    if not callable(evidence_resolver):
        return _blocked("trusted_daily_evidence_resolver_not_configured")

    user_id = current_user_id()
    if not user_id:
        return _blocked("request_identity_context_unverified")
    try:
        evidence = evidence_resolver(code=normalized_code, start=start_day, end=end_day,
                                     user_id=user_id)
    except Exception:
        return _unavailable("trusted_daily_evidence_resolution_failed")
    if not isinstance(evidence, Mapping):
        return _blocked("trusted_daily_evidence_unavailable")
    if evidence.get("identity_context_verified") is not True:
        return _blocked("request_identity_context_unverified")

    try:
        conn = connection_factory()
    except Exception:
        return _unavailable("daily_storage_open_failed")
    try:
        read_result = input_reader(
            conn,
            code=normalized_code,
            requested_start=start_day,
            requested_end=end_day,
            evidence=evidence,
        )
    except Exception:
        return _unavailable("daily_input_read_failed")
    if not isinstance(read_result, Mapping):
        return _unavailable("daily_input_read_failed")
    admission = read_result.get("admission")
    if not isinstance(admission, Mapping) or admission.get("admitted") is not True:
        reasons = list(admission.get("reasons", [])) if isinstance(admission, Mapping) else []
        unavailable = _unavailable(
            reasons[0] if reasons else "daily_input_not_admitted",
            admission=admission,
        )
        unavailable["reasons"] = reasons or ["daily_input_not_admitted"]
        return unavailable

    candidate = read_result.get("candidate")
    records = read_result.get("records")
    if not isinstance(candidate, Mapping) or not isinstance(records, list) or not records:
        return _blocked("admitted_daily_input_missing")
    calendar = evidence.get("target_calendar")
    target_dates = evidence.get("target_dates")
    calendar_ref = _calendar_reference(calendar.get("calendar_ref")) if isinstance(calendar, Mapping) else None
    if (not isinstance(calendar, Mapping) or calendar.get("verified") is not True
            or calendar_ref is None):
        return _blocked("target_calendar_evidence_missing", admission=admission)
    if (not isinstance(target_dates, list) or len(target_dates) != 3
            or any(not isinstance(item, str) for item in target_dates)):
        return _blocked("three_horizon_target_dates_required", admission=admission)
    try:
        parsed_targets = [date.fromisoformat(item).isoformat() for item in target_dates]
        anchor_day = date.fromisoformat(str(candidate.get("data_as_of")))
    except (TypeError, ValueError):
        return _blocked("target_calendar_dates_invalid", admission=admission)
    if (parsed_targets != target_dates or parsed_targets != sorted(set(parsed_targets))
            or any(date.fromisoformat(item) <= anchor_day for item in parsed_targets)):
        return _blocked("target_calendar_dates_invalid", admission=admission)
    calendar_sessions = calendar.get("session_dates")
    if (not isinstance(calendar_sessions, list)
            or not all(isinstance(item, str) for item in calendar_sessions)
            or any(item not in calendar_sessions for item in target_dates)):
        return _blocked("target_dates_not_in_verified_calendar", admission=admission)
    try:
        parsed_calendar = [date.fromisoformat(item).isoformat() for item in calendar_sessions]
    except ValueError:
        return _blocked("target_calendar_dates_invalid", admission=admission)
    if parsed_calendar != sorted(set(parsed_calendar)) or parsed_calendar != calendar_sessions:
        return _blocked("target_calendar_dates_invalid", admission=admission)
    calendar_hash = hashlib.sha256(json.dumps(
        calendar_sessions, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    if calendar.get("calendar_sha256") != calendar_hash:
        return _blocked("target_calendar_hash_mismatch", admission=admission)
    later_sessions = [item for item in calendar_sessions if item > anchor_day.isoformat()]
    if later_sessions[:3] != target_dates:
        return _blocked("target_dates_not_first_three_verified_sessions", admission=admission)

    # Rebuild the exact P1 contract consumed by the current P3 validator.
    # The signed admission gate above is the only authority for these
    # current-review assertions; browser fields never enter this path.
    input_payload = {
        "available": True,
        "code": normalized_code,
        "period": "daily",
        "purpose": "current_review",
        "source": candidate.get("source_id"),
        "received_at": candidate.get("received_at"),
        "price_adjustment": candidate.get("price_adjustment"),
        "records": records,
        "data_as_of": candidate.get("data_as_of"),
        "data_stale": False,
        "provisional": False,
        "range_coverage": {"complete": True, "coverage_status": "complete",
                           "timeline_trusted": True, "persisted": True,
                           "latest_refreshed": True},
        "range_fill_persisted": True,
        "range_latest_refreshed": True,
    }
    input_contract = build_kline_input_contract(
        input_payload, request_at=evidence.get("decision_cutoff"),
    )
    if (input_contract.get("analysis_allowed") is not True
            or input_contract.get("data_status") != "available"
            or input_contract.get("completeness") != "complete"):
        return _blocked("p1_current_review_contract_not_admitted",
                        admission={**dict(admission),
                                   "p1_reasons": input_contract.get("reason_codes", [])})
    input_snapshot = {
        "code": normalized_code,
        "exchange": calendar_ref["exchange"],
        "origin_mode": "prospective",
        "anchor_date": candidate["data_as_of"],
        "analysis_as_of": evidence.get("decision_cutoff"),
        "input_contract": input_contract,
        "records": records,
    }
    forecast_request_id = f"c6-daily-{uuid.uuid4()}"
    try:
        generation_started_at = _clock_utc(clock)
        decision_cutoff = datetime.fromisoformat(
            str(evidence.get("decision_cutoff", "")).replace("Z", "+00:00")
        )
        if decision_cutoff.tzinfo is None or decision_cutoff.utcoffset() is None:
            raise ValueError("decision_cutoff_timezone_required")
        if generation_started_at <= decision_cutoff.astimezone(timezone.utc):
            return _blocked("forecast_generation_not_after_decision_cutoff", admission=admission)
    except (TypeError, ValueError, OverflowError):
        return _blocked("decision_cutoff_or_generation_time_invalid", admission=admission)

    if model == "KRONOS":
        try:
            predicted_bars, model_ref = kronos_runner(records, target_dates)
            if dict(model_ref) != dict(kronos_model_ref) and any(
                    dict(model_ref).get(key) != value for key, value in kronos_model_ref.items()):
                return _blocked("kronos_model_identity_changed_during_request",
                                admission=admission)
            forecast = build_kronos_daily_snapshot(
                input_snapshot, predicted_bars, model_ref=model_ref,
                request_id=forecast_request_id, target_dates=target_dates,
                calendar_ref=calendar_ref,
                generated_at=generation_started_at,
            )
        except Exception:
            return _unavailable("kronos_daily_inference_unavailable", admission=admission)
    else:
        try:
            model_ref = _baseline_model_ref(model)
            forecast = DailyForecastService().predict(
                input_snapshot,
                model_ref,
                generated_at=generation_started_at.isoformat(),
                request_id=forecast_request_id,
                calendar_ref=calendar_ref,
            )
        except Exception:
            return _unavailable("daily_forecast_generation_failed", admission=admission)
    if (forecast.get("data_status") != "available"
            or forecast.get("target_contract", {}).get("target_resolution") != "confirmed"
            or forecast.get("target_contract", {}).get("target_dates") != target_dates):
        return _blocked("p3_forecast_not_fully_resolved", admission=admission)
    forecast["input_admission"] = dict(admission)
    try:
        generation_completed_at = _clock_utc(clock)
    except (TypeError, ValueError, OverflowError):
        return _blocked("forecast_generation_clock_invalid", admission=admission)
    if generation_completed_at < generation_started_at:
        return _blocked("forecast_generation_clock_moved_backwards", admission=admission)
    if generation_completed_at <= decision_cutoff.astimezone(timezone.utc):
        return _blocked("forecast_generation_not_after_decision_cutoff", admission=admission)
    generation_day = generation_completed_at.astimezone(
        ZoneInfo("Asia/Shanghai")
    ).date().isoformat()
    future_sessions = [session for session in calendar_sessions if session > generation_day]
    if future_sessions[:3] != target_dates:
        return _blocked("target_dates_no_longer_future_at_generation", admission=admission)
    # `generated_at` is the actual completion time. The cutoff remains the
    # separate point-in-time input boundary; never backdate model work to it.
    forecast["generated_at"] = generation_completed_at.isoformat()
    forecast["input_evidence_ref"] = {
        "request_id": read_result.get("request_id"),
        "source_contract_version": read_result.get("source_contract_version"),
        "storage_schema_version": read_result.get("storage_schema_version"),
        "decision_cutoff": evidence.get("decision_cutoff"),
        "source_sha256": evidence.get("source_sha256"),
        "feature_sha256": evidence.get("feature_sha256"),
        "adjustment_definition_sha256": evidence.get("adjustment_definition_sha256"),
        "input_calendar_sha256": (
            evidence["calendar"].get("calendar_sha256")
            if isinstance(evidence.get("calendar"), Mapping) else None
        ),
        "target_calendar_sha256": calendar_hash,
        "source_received_at": candidate["received_at"],
        "persisted_range_input_sha256": candidate["input_sha256"],
        "p1_input_contract_sha256": input_contract["input_hash"],
    }
    _refresh_content_hash(forecast)
    try:
        # Keep the formal daily-forecast writer on the same scoped archive used
        # by the read/history routes. The request's point-in-time inputs remain
        # sourced separately from ``user_data_root`` above.
        from webui.services.paths import results_dir
        repository = DailyForecastRepository(results_dir())
        persisted = repository.create_snapshot(forecast, require_model_input_snapshot=True)
    except Exception:
        return _unavailable("daily_snapshot_persist_failed", admission=admission)
    return {
        "success": True,
        "status": "forecast_generated_not_accuracy_confirmed",
        "persisted": True,
        "forecast": forecast,
        "archive": persisted,
        "target_contract_compatibility": assess_target_contract_compatibility(forecast),
        "admission": dict(admission),
        "forecast_accuracy_confirmed": False,
    }
