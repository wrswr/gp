"""Read-only account archive diagnostics for C6 daily forecasts."""
from __future__ import annotations

import math
import hashlib
import json
import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
from collections import Counter
from typing import Any, Mapping

from analysis.daily_direction_diagnostics import build_direction_diagnostics
from analysis.daily_direction_audit import build_direction_audit


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _first_present(mapping: Mapping[str, Any], *keys: str) -> Any:
    """Read an archived field without treating numeric zero as missing."""
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _model_identity(model_ref: Any) -> tuple[str, str, dict[str, Any]]:
    if isinstance(model_ref, dict):
        raw = model_ref
        model_id = str(raw.get("model_id") or "unknown").strip() or "unknown"
    else:
        raw = {}
        model_id = str(model_ref or "unknown").strip() or "unknown"

    version_fields = {
        field: raw.get(field) if isinstance(raw.get(field), str) and raw[field].strip() else None
        for field in ("model_version", "version", "formula_version")
    }
    model_version = next((version_fields[field] for field in
                          ("model_version", "version", "formula_version")
                          if version_fields[field]), model_id)
    hash_fields = (
        "implementation_hash", "weights_sha256", "tokenizer_sha256",
    )
    normalized_hashes = {
        field: raw.get(field) if isinstance(raw.get(field), str) else None
        for field in hash_fields
    }
    invalid_hash = any(value is not None and not _SHA256_RE.fullmatch(value)
                       for value in normalized_hashes.values())
    normalized_model_id = model_id.casefold()
    is_baseline = normalized_model_id in {
        "zero-return-b0-v1", "legacy-drift-b1-v1", "asym-shrink-b2-v1", "b0", "b1", "b2",
    }
    is_kronos = "kronos" in normalized_model_id.rsplit("/", 1)[-1]
    required_hashes = (("weights_sha256", "tokenizer_sha256")
                       if is_kronos else
                       ("implementation_hash",) if is_baseline else ())
    if invalid_hash:
        identity_status = "invalid_declared_hash"
    elif required_hashes and all(normalized_hashes[field] is not None for field in required_hashes):
        identity_status = "declared_hashes_present"
    else:
        identity_status = "identity_hash_unavailable"

    parameters = raw.get("prediction_parameters")
    identity = {
        "model_id": model_id,
        "version_fields": version_fields,
        **normalized_hashes,
        "tokenizer_id": raw.get("tokenizer_id")
        if isinstance(raw.get("tokenizer_id"), str) else None,
        "tokenizer_version": raw.get("tokenizer_version")
        if isinstance(raw.get("tokenizer_version"), str) else None,
        "context_length": raw.get("context_length")
        if isinstance(raw.get("context_length"), int)
        and not isinstance(raw.get("context_length"), bool) else None,
        "device": raw.get("device") if isinstance(raw.get("device"), str) else None,
        "artifact_source": raw.get("artifact_source")
        if isinstance(raw.get("artifact_source"), str) else None,
        "prediction_method": raw.get("prediction_method")
        if isinstance(raw.get("prediction_method"), str) else None,
        "prediction_parameters": parameters if isinstance(parameters, Mapping) else None,
    }
    serialized = json.dumps(identity, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False)
    identity_sha256 = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return model_id, model_version, {
        "identity_sha256": identity_sha256,
        "identity_status": identity_status,
        **normalized_hashes,
    }


def _frozen_five_session_momentum_pp(snapshot: Mapping[str, Any]) -> tuple[float | None, str]:
    """Read the 5-session momentum baseline only from the hashed frozen QFQ input."""
    input_ref = snapshot.get("input_ref") if isinstance(snapshot.get("input_ref"), Mapping) else {}
    model_input = snapshot.get("model_input_snapshot")
    if input_ref.get("price_adjustment") != "qfq":
        return None, "momentum_qfq_input_missing"
    if not isinstance(model_input, Mapping) or not isinstance(model_input.get("records"), list):
        return None, "momentum_frozen_input_missing"
    records = model_input["records"]
    if len(records) < 6:
        return None, "momentum_requires_six_frozen_closes"
    payload = {"schema_version": model_input.get("schema_version"), "records": records}
    digest = hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    if (model_input.get("sha256") != digest
            or input_ref.get("model_input_snapshot_sha256") != digest):
        return None, "momentum_frozen_input_hash_mismatch"
    dates = []
    closes = []
    for row in records:
        if not isinstance(row, Mapping):
            return None, "momentum_frozen_bar_invalid"
        raw_day = next((row.get(key) for key in ("date", "time", "timestamp")
                        if row.get(key) is not None), None)
        try:
            day = str(raw_day)[:10]
            parsed = date.fromisoformat(day)
            close = float(row.get("close", row.get("c")))
        except (TypeError, ValueError, OverflowError):
            return None, "momentum_frozen_bar_invalid"
        if parsed.isoformat() != day or not math.isfinite(close) or close <= 0:
            return None, "momentum_frozen_bar_invalid"
        dates.append(day)
        closes.append(close)
    anchor = snapshot.get("anchor") if isinstance(snapshot.get("anchor"), Mapping) else {}
    if dates != sorted(set(dates)) or dates[-1] != str(anchor.get("date") or ""):
        return None, "momentum_frozen_anchor_mismatch"
    return (closes[-1] / closes[-6] - 1.0) * 100.0, "available"

DEFAULT_ROUND_TRIP_COST_PP = 0.20  # 0.05% 印花税 + 0.05% 双边佣金 + 0.10% 冲击滑点
_ARCHIVE_TIMEZONE = ZoneInfo("Asia/Shanghai")
_ARCHIVE_TIMING_BUCKETS = (
    "before_target_open",
    "target_day_0930_to_1500",
    "target_day_1500_or_later",
    "after_target_day",
    "unknown",
)


def _archive_generation_bucket(snapshot: Mapping[str, Any], horizon: int) -> str:
    rows = snapshot.get("horizon_results")
    if not isinstance(rows, list):
        return "unknown"
    target_row = next((row for row in rows
                       if isinstance(row, Mapping) and row.get("horizon_sessions") == horizon), None)
    raw_target = target_row.get("target_date") if isinstance(target_row, Mapping) else None
    raw_generated = snapshot.get("generated_at")
    try:
        target = date.fromisoformat(str(raw_target or "")[:10])
        generated = datetime.fromisoformat(str(raw_generated or "").replace("Z", "+00:00"))
        if generated.tzinfo is None or generated.utcoffset() is None:
            return "unknown"
        generated = generated.astimezone(_ARCHIVE_TIMEZONE)
    except (TypeError, ValueError, OverflowError):
        return "unknown"
    target_open = datetime.combine(target, time(9, 30), tzinfo=_ARCHIVE_TIMEZONE)
    target_close = datetime.combine(target, time(15, 0), tzinfo=_ARCHIVE_TIMEZONE)
    if generated < target_open:
        return "before_target_open"
    if generated < target_close:
        return "target_day_0930_to_1500"
    if generated.date() == target:
        return "target_day_1500_or_later"
    return "after_target_day"


def _archive_generation_timing(entries: list[dict[str, Any]]) -> dict[str, Any]:
    by_horizon = {}
    for horizon in (1, 2, 3):
        counts = {bucket: 0 for bucket in _ARCHIVE_TIMING_BUCKETS}
        for entry in entries:
            snapshot = entry.get("snapshot") if isinstance(entry, Mapping) else None
            if isinstance(snapshot, Mapping):
                counts[_archive_generation_bucket(snapshot, horizon)] += 1
            else:
                counts["unknown"] += 1
        by_horizon[str(horizon)] = {
            "evaluated_forecasts": len(entries),
            "counts": counts,
        }
    return {
        "semantics": "descriptive_archive_timing_only",
        "timezone": "Asia/Shanghai",
        "session_clock": "09:30-15:00",
        "official_calendar_verified": False,
        "formal_validation_eligibility": "not_established_by_archive_timing",
        "by_horizon": by_horizon,
    }


def compute_net_tradable_return(
    gross_return_pp: float,
    *,
    round_trip_cost_pp: float = DEFAULT_ROUND_TRIP_COST_PP,
    entry_day_change_pct: float | None = None,
    exit_day_change_pct: float | None = None,
    limit_threshold_pct: float = 9.8,
) -> dict[str, Any]:
    """Deduct A-share round-trip friction cost and flag limit-up/down tradability blocks."""
    entry_limit_blocked = entry_day_change_pct is not None and entry_day_change_pct >= limit_threshold_pct
    exit_limit_blocked = exit_day_change_pct is not None and exit_day_change_pct <= -limit_threshold_pct
    tradable = not (entry_limit_blocked or exit_limit_blocked)
    net_pp = round(float(gross_return_pp) - float(round_trip_cost_pp), 4)
    return {
        "gross_return_pp": round(float(gross_return_pp), 4),
        "round_trip_cost_pp": round(float(round_trip_cost_pp), 4),
        "net_return_pp": net_pp,
        "tradable": tradable,
        "entry_limit_blocked": entry_limit_blocked,
        "exit_limit_blocked": exit_limit_blocked,
    }


def evaluate_account_archive(repository: Any, *, limit: int = 1000,
                             on_progress=None) -> dict[str, Any]:
    """Summarize one already-scoped repository and report its selected window.

    The response is descriptive only. A mature, source-validated label can be
    scored against an archived point return, but this endpoint never upgrades
    the global C6 effect/acceptance state. The repository validates every
    committed archive record while retaining only the newest ``limit`` rows;
    ``archive_scope`` distinguishes that bounded evaluation window from the
    account's total validated archive size.
    """
    def report_progress(payload):
        if callable(on_progress):
            try:
                on_progress(dict(payload))
            except Exception:
                # Progress is best-effort and must not affect read-only scoring.
                pass

    report_progress({"phase": "starting", "completed": 0, "total": None,
                     "selected_limit": limit, "selected_so_far": 0})
    window = repository.list_forecasts_with_scope(limit=limit, on_progress=report_progress)
    entries = window["entries"]
    total = window["total_validated_forecasts"]
    if isinstance(total, bool) or not isinstance(total, int) or total < len(entries):
        raise ValueError("daily_forecast_archive_scope_invalid")
    archive_scope = {
        "selection": "newest_generated_at_then_forecast_id",
        "selection_limit": limit,
        "total_validated_forecasts": total,
        "evaluated_forecasts": len(entries),
        "omitted_forecasts": total - len(entries),
        "truncated": total > len(entries),
        "label_denominator_scope": "evaluated_forecasts_per_model_horizon",
        "statistics_kind": "descriptive_archive_replay",
        "formal_validation_denominator": None,
        "formal_validation_denominator_status": "not_assessed_without_frozen_registered_cohort",
    }
    generation_timing = _archive_generation_timing(entries)
    report_progress({"phase": "scoring_labels", "completed": total,
                     "total": total, "selected_limit": limit,
                     "selected_so_far": len(entries)})
    groups: dict[str, dict[str, Any]] = {}
    for entry in entries:
        snapshot = entry["snapshot"]
        model_ref = snapshot.get("model_ref")
        model_id, model_version, identity = _model_identity(model_ref)
        model_label = str((model_ref.get("display_name") if isinstance(model_ref, dict) else None)
                          or (f"{model_id} · {model_version}" if model_version != "unknown" else model_id))
        group_key = identity["identity_sha256"]
        group = groups.setdefault(group_key, {
            "model_id": model_id,
            "model_version": model_version,
            "model_label": model_label,
            "model_identity_sha256": identity["identity_sha256"],
            "model_identity_status": identity["identity_status"],
            "implementation_hash": identity["implementation_hash"],
            "weights_sha256": identity["weights_sha256"],
            "tokenizer_sha256": identity["tokenizer_sha256"],
            "snapshots": [],
        })
        group["snapshots"].append(entry)

    models = []
    for group in groups.values():
        requested = len(group["snapshots"])
        horizons: dict[str, Any] = {}
        for horizon in (1, 2, 3):
            states: Counter[str] = Counter()
            scored: list[tuple[float, float]] = []
            direction: list[tuple[int, int]] = []
            audit_rows: list[dict[str, Any]] = []
            for entry in group["snapshots"]:
                snapshot = entry["snapshot"]
                forecast_row = next(
                    (row for row in snapshot["horizon_results"]
                     if row.get("horizon_sessions") == horizon), None,
                )
                label = next(
                    (row for row in entry["latest_labels"]
                     if row.get("horizon_sessions") == horizon), None,
                )
                state = str((label or {}).get("label_state") or "missing_label_state")
                momentum5_pp, momentum5_status = _frozen_five_session_momentum_pp(snapshot)
                audit_rows.append({
                    "slot_id": entry.get("forecast_id") or entry.get("id"),
                    "code": snapshot.get("code"),
                    "signal_date": (snapshot.get("anchor") or {}).get("date")
                    if isinstance(snapshot.get("anchor"), Mapping) else None,
                    "horizon": horizon,
                    "label_state": state,
                    "pair_status": "unscored",
                    "pair_reason": state,
                    "source_verified": False,
                    "momentum5_status": momentum5_status,
                    "momentum5_predicted_pp": momentum5_pp,
                    "forecast_state": _first_present(
                        forecast_row or {}, "status", "forecast_state"
                    ) or "unknown",
                    "predicted_pp": _first_present(
                        forecast_row or {}, "predicted_return_pp", "predicted_pp"
                    ),
                    "prediction_direction": (forecast_row or {}).get("direction"),
                    "actual_pp": _first_present(
                        label or {}, "return_pp", "actual_return_pp"
                    ),
                })
                if state != "mature":
                    states[state] += 1
                    audit_rows[-1]["pair_reason"] = state
                    continue
                # The same fail-closed source, calendar, input-cutoff and
                # maturity checks used by F5 apply to this account diagnostic.
                # Import lazily so an empty/pending-only account does not load
                # the confirmatory statistics stack.
                from research.c6_f5_archive_evaluator import _score_state

                score_state, predicted_pp, actual_pp = _score_state(
                    snapshot, forecast_row or {}, [label], [], horizon,
                )
                if score_state != "scored" or predicted_pp is None or actual_pp is None:
                    states[score_state] += 1
                    audit_rows[-1]["pair_reason"] = score_state
                    continue
                audit_rows[-1].update({
                    "pair_status": "scored", "pair_reason": None,
                    "source_verified": True,
                    "predicted_pp": predicted_pp, "actual_pp": actual_pp,
                })
                states["scored"] += 1
                scored.append((predicted_pp, actual_pp))
                pred_direction = 1 if predicted_pp > 0 else (-1 if predicted_pp < 0 else 0)
                actual_direction = 1 if actual_pp > 0 else (-1 if actual_pp < 0 else 0)
                if pred_direction and actual_direction:
                    direction.append((pred_direction, actual_direction))

            errors = [predicted - actual for predicted, actual in scored]
            mae = math.fsum(abs(error) for error in errors) / len(errors) if errors else None
            rmse = math.sqrt(math.fsum(error * error for error in errors) / len(errors)) if errors else None
            directional_accuracy = (
                sum(predicted == actual for predicted, actual in direction) / len(direction)
                if direction else None
            )
            long_actuals = [actual for predicted, actual in scored if predicted > 0]
            mean_gross_long_pp = (
                round(math.fsum(long_actuals) / len(long_actuals), 4)
                if long_actuals else None
            )
            mean_net_long_pp = (
                round(
                    math.fsum(
                        compute_net_tradable_return(actual)["net_return_pp"]
                        for actual in long_actuals
                    ) / len(long_actuals),
                    4,
                )
                if long_actuals else None
            )
            horizons[str(horizon)] = {
                "requested_denominator": requested,
                "scored_denominator": len(scored),
                "coverage": len(scored) / requested if requested else 0.0,
                "label_state_counts": dict(sorted(states.items())),
                "mae_pp": mae,
                "rmse_pp": rmse,
                "directional_accuracy_nonzero_only": directional_accuracy,
                "directional_denominator": len(direction),
                "round_trip_cost_pp": DEFAULT_ROUND_TRIP_COST_PP,
                "mean_gross_long_return_pp": mean_gross_long_pp,
                "mean_net_long_return_pp": mean_net_long_pp,
                "long_signal_denominator": len(long_actuals),
                "direction_diagnostics": build_direction_diagnostics(
                    scored,
                    requested_denominator=requested,
                    label_state_counts=states,
                ),
                "direction_audit": build_direction_audit(
                    audit_rows,
                    requested_slots=requested,
                ),
                "paired_review_v2": __import__(
                    "analysis.forecast_review_v2", fromlist=["build_versioned_paired_review"]
                ).build_versioned_paired_review(
                    audit_rows, requested_denominator=requested,
                ),
            }
        models.append({
            "model_id": group["model_id"],
            "model_version": group["model_version"],
            "model_label": group["model_label"],
            "model_identity_sha256": group["model_identity_sha256"],
            "model_identity_status": group["model_identity_status"],
            "implementation_hash": group["implementation_hash"],
            "weights_sha256": group["weights_sha256"],
            "tokenizer_sha256": group["tokenizer_sha256"],
            "requested_forecast_denominator": requested,
            "horizons": horizons,
        })

    models.sort(key=lambda item: (item["model_id"], item["model_version"],
                                 item["model_identity_sha256"]))
    result = {
        "schema_version": "lumo-c6-account-daily-forecast-eval-v1",
        "success": True,
        "requested_forecast_denominator": len(entries),
        "archive_scope": archive_scope,
        "generation_timing": generation_timing,
        "models": models,
        "effect_status": "not_confirmed",
        "acceptance_status": "not_accepted",
        "acceptance_blockers": [
            "account_archive_diagnostics_are_not_the_frozen_252_session_confirmation",
            "matured_contemporaneous_multi_security_confirmation_set_required",
        ],
    }
    report_progress({"phase": "completed", "completed": total,
                     "total": total, "selected_limit": limit,
                     "selected_so_far": len(entries)})
    return result
