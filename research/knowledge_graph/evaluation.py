"""Paired, denominator-preserving descriptive direction evaluation."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime
import hashlib
import re
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .contracts import ContractError, sha256_json, validate_record
from .labels import TARGET_VERSION


REQUIRED_BASELINES = {"B0", "B1", "B2"}
_A_SHARE_CODE = re.compile(r"^(?:(SH|SSE|SHSE|XSHG|SZ|SZSE|XSHE)[.:_-]?)?(\d{6})(?:[.:_-]?(SH|SSE|SHSE|XSHG|SZ|SZSE|XSHE))?$")


def _a_share_exchange_and_code(instrument: dict[str, Any]) -> tuple[str | None, str | None]:
    raw_exchange = instrument.get("exchange")
    raw_code = instrument.get("code")
    if not isinstance(raw_exchange, str) or not isinstance(raw_code, str):
        return None, None
    exchange_aliases = {
        "SH": "SSE", "SSE": "SSE", "SHSE": "SSE", "XSHG": "SSE",
        "SZ": "SZSE", "SZSE": "SZSE", "XSHE": "SZSE",
    }
    exchange = exchange_aliases.get(raw_exchange.strip().upper())
    match = _A_SHARE_CODE.fullmatch(raw_code.strip().upper())
    if exchange is None or match is None:
        return exchange, None
    embedded_exchanges = [value for value in (match.group(1), match.group(3)) if value]
    if any(exchange_aliases.get(value) != exchange for value in embedded_exchanges):
        return exchange, None
    code = match.group(2)
    allowed_prefixes = ("60", "68") if exchange == "SSE" else ("00", "30")
    return exchange, code if code.startswith(allowed_prefixes) else None


def _anchor_month(anchor_at: str) -> str:
    value = datetime.fromisoformat(anchor_at[:-1] + "+00:00" if anchor_at.endswith("Z") else anchor_at)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("anchor_requires_timezone")
    return value.astimezone(ZoneInfo("Asia/Shanghai")).date().replace(day=1).isoformat()


def _valid_label(raw: Any) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(raw, dict):
        return None, "missing"
    try:
        label = validate_record("label_event", raw)
    except (ContractError, TypeError):
        return None, "invalid"
    if label["target_version"] != TARGET_VERSION:
        return None, "invalid_target_version"
    return label, label["status"]


def _label_signature(label: dict[str, Any]) -> tuple[Any, ...]:
    return (label["target_version"], tuple(label["bar_dates"]), tuple(label["bar_sha256s"]), label["return_value"], label["direction"], label["status"], label["actual_session_span"])


def _blank_metrics(slot_count: int) -> dict[str, Any]:
    return {
        "slot_count": slot_count, "prediction_records": 0, "invalid_predictions": 0,
        "missing_predictions": 0, "abstain_predictions": 0, "unavailable_predictions": 0,
        "direction_calls": 0, "up_calls": 0, "down_calls": 0,
        "mature_label_slots": 0, "nonzero_mature_label_slots": 0,
        "flat_label_slots": 0, "immature_label_slots": 0, "unknown_label_slots": 0,
        "missing_label_slots": 0,
        "invalid_label_slots": 0, "label_conflict_slots": 0,
        "direction_calls_on_mature_labels": 0, "direction_calls_on_nonzero_mature_labels": 0,
        "up_to_down": 0, "down_to_up": 0, "correct_up": 0, "correct_down": 0,
        "direction_calls_on_flat": 0, "reverse_denominator": 0,
        "reverse_rate": None, "full_slot_coverage": 0.0, "mature_label_coverage": None,
    }


def _finalize(metrics: dict[str, Any]) -> dict[str, Any]:
    denominator = metrics["reverse_denominator"]
    metrics["reverse_rate"] = (metrics["up_to_down"] + metrics["down_to_up"]) / denominator if denominator else None
    metrics["full_slot_coverage"] = metrics["direction_calls"] / metrics["slot_count"] if metrics["slot_count"] else 0.0
    metrics["mature_label_coverage"] = metrics["direction_calls_on_mature_labels"] / metrics["mature_label_slots"] if metrics["mature_label_slots"] else None
    return metrics


def paired_direction_report(
    slots: Iterable[dict[str, Any]], *, method_ids: Iterable[str],
    trial_version_id: str, method_versions: dict[str, str], sampling_seed: int,
    source_lock_sha256: str | None = None, historical_diagnostic: bool = False,
) -> dict[str, Any]:
    """Compare models on identical slots and target labels; never claims significance."""
    methods = list(method_ids)
    if len(set(methods)) != len(methods) or not REQUIRED_BASELINES.issubset(methods):
        raise ValueError("B0_B1_B2_and_unique_method_ids_required")
    if isinstance(sampling_seed, bool) or not isinstance(sampling_seed, int):
        raise ValueError("sampling_seed_must_be_integer")
    rows = list(slots)
    slot_ids = [row.get("slot_id") for row in rows if isinstance(row, dict) and isinstance(row.get("slot_id"), str)]
    slot_id_counts = Counter(slot_ids)
    duplicates = sorted({item for item, count in slot_id_counts.items() if count > 1})
    if duplicates:
        return {"status": "not_evaluable", "reason": "duplicate_slot_ids", "duplicate_slot_ids": duplicates, "slot_count": len(rows)}

    all_metrics = {method: _blank_metrics(len(rows)) for method in methods}
    month_rows: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: {method: _blank_metrics(0) for method in methods})
    anchor_rows: dict[str, dict[str, dict[str, Any]]] = defaultdict(lambda: {method: _blank_metrics(0) for method in methods})
    label_counts: Counter[str] = Counter()
    invalid_label_reasons: Counter[str] = Counter()
    paired_rows = []
    invalid_slots = Counter()

    for slot_index, slot in enumerate(rows):
        if not isinstance(slot, dict) or not isinstance(slot.get("slot_id"), str) or not isinstance(slot.get("instrument_id"), str) or not isinstance(slot.get("anchor_at"), str):
            invalid_slots["slot_contract_invalid"] += 1
            continue
        slot_id, instrument_id, anchor_at = slot["slot_id"], slot["instrument_id"], slot["anchor_at"]
        try:
            month = _anchor_month(anchor_at)
            date.fromisoformat(month)
        except (TypeError, ValueError):
            invalid_slots["anchor_invalid"] += 1
            continue
        anchor_key = anchor_at
        for method in methods:
            month_rows[month][method]["slot_count"] += 1
            anchor_rows[anchor_key][method]["slot_count"] += 1

        raw_labels = slot.get("labels", [])
        if not isinstance(raw_labels, list):
            raw_labels = []
            local_statuses = Counter({"invalid": 1})
        else:
            local_statuses = Counter()
        validated_labels = []
        for raw_label in raw_labels:
            label, state = _valid_label(raw_label)
            local_statuses[state] += 1
            if state.startswith("invalid"):
                invalid_label_reasons[state] += 1
            if label is not None:
                validated_labels.append(label)
        matured = [label for label in validated_labels if label["status"] == "matured"]
        signatures = {_label_signature(label) for label in matured}
        label_conflict = len(signatures) > 1
        canonical = matured[0] if matured and not label_conflict else None
        raw_prediction_map = slot.get("predictions", {})
        prediction_map_valid = isinstance(raw_prediction_map, dict)
        prediction_map = raw_prediction_map if prediction_map_valid else {}
        snapshot_ids = {pred.get("snapshot_id") for pred in prediction_map.values() if isinstance(pred, dict)}
        if canonical is not None and canonical["snapshot_id"] not in snapshot_ids and canonical["snapshot_id"] != slot.get("label_source_snapshot_id"):
            label_conflict = True
            canonical = None
        if label_conflict:
            label_counts["label_conflict_slots"] += 1
            slot_label_bucket = "label_conflict_slots"
        elif canonical is not None:
            label_counts["mature_label_slots"] += 1
            if canonical["direction"] == "flat":
                label_counts["flat_label_slots"] += 1
                slot_label_bucket = "flat_label_slots"
            else:
                label_counts["nonzero_mature_label_slots"] += 1
                slot_label_bucket = "nonzero_mature_label_slots"
        elif local_statuses["immature"]:
            label_counts["immature_label_slots"] += 1
            slot_label_bucket = "immature_label_slots"
        elif any(key.startswith("invalid") and count for key, count in local_statuses.items()):
            label_counts["invalid_label_slots"] += 1
            slot_label_bucket = "invalid_label_slots"
        elif local_statuses["unknown"]:
            label_counts["unknown_label_slots"] += 1
            slot_label_bucket = "unknown_label_slots"
        else:
            label_counts["missing_label_slots"] += 1
            slot_label_bucket = "missing_label_slots"

        # Label availability belongs to the slot denominator, not to a
        # direction call. Count it for every method so mature-label coverage
        # is defined even when a method abstains or has no prediction record.
        label_metric_field = {
            "flat_label_slots": "mature_label_slots",
            "nonzero_mature_label_slots": "mature_label_slots",
        }.get(slot_label_bucket, slot_label_bucket)
        for method in methods:
            for current in (all_metrics[method], month_rows[month][method], anchor_rows[anchor_key][method]):
                current[label_metric_field] += 1
                if slot_label_bucket == "nonzero_mature_label_slots":
                    current["nonzero_mature_label_slots"] += 1
                elif slot_label_bucket == "flat_label_slots":
                    current["flat_label_slots"] += 1

        per_method = {}
        for method in methods:
            metric = all_metrics[method]
            month_metric = month_rows[month][method]
            anchor_metric = anchor_rows[anchor_key][method]
            method_present = method in prediction_map
            raw_prediction = prediction_map.get(method)
            prediction = None
            if raw_prediction is not None:
                try:
                    prediction = validate_record("forecast_snapshot", raw_prediction)
                    if prediction["instrument_id"] != instrument_id or prediction["anchor_at"] != anchor_at:
                        raise ContractError("prediction_slot_mismatch", method)
                    if canonical is not None and prediction["target_version"] != canonical["target_version"]:
                        raise ContractError("prediction_target_mismatch", method)
                except (ContractError, TypeError):
                    metric["invalid_predictions"] += 1
                    month_metric["invalid_predictions"] += 1
                    anchor_metric["invalid_predictions"] += 1
                    prediction = None
            elif method_present or not prediction_map_valid:
                metric["invalid_predictions"] += 1
                month_metric["invalid_predictions"] += 1
                anchor_metric["invalid_predictions"] += 1
            else:
                metric["missing_predictions"] += 1
                month_metric["missing_predictions"] += 1
                anchor_metric["missing_predictions"] += 1
            if prediction is not None:
                metric["prediction_records"] += 1
                month_metric["prediction_records"] += 1
                anchor_metric["prediction_records"] += 1
                if prediction["output_status"] == "abstain":
                    metric["abstain_predictions"] += 1
                    month_metric["abstain_predictions"] += 1
                    anchor_metric["abstain_predictions"] += 1
                elif prediction["output_status"] == "unavailable":
                    metric["unavailable_predictions"] += 1
                    month_metric["unavailable_predictions"] += 1
                    anchor_metric["unavailable_predictions"] += 1
            direction = prediction["direction"] if prediction and prediction["output_status"] in {"up", "down"} else None
            if direction:
                for current in (metric, month_metric, anchor_metric):
                    current["direction_calls"] += 1
                    current[f"{direction}_calls"] += 1
                    if canonical is not None:
                        current["direction_calls_on_mature_labels"] += 1
                        if canonical["direction"] != "flat":
                            current["direction_calls_on_nonzero_mature_labels"] += 1
                        else:
                            current["direction_calls_on_flat"] += 1
                        if not label_conflict and canonical["direction"] in {"up", "down"}:
                            current["reverse_denominator"] += 1
                            if direction == "up" and canonical["direction"] == "down":
                                current["up_to_down"] += 1
                            elif direction == "down" and canonical["direction"] == "up":
                                current["down_to_up"] += 1
                            elif direction == "up":
                                current["correct_up"] += 1
                            else:
                                current["correct_down"] += 1
            per_method[method] = {
                "prediction_status": prediction["output_status"] if prediction else ("invalid" if method_present or not prediction_map_valid else "missing"),
                "direction": direction, "snapshot_id": prediction["snapshot_id"] if prediction else None,
            }
        paired_rows.append({
            "slot_index": slot_index, "slot_id": slot_id, "instrument_id": instrument_id,
            "anchor_at": anchor_at, "label_status": "conflict" if label_conflict else (canonical["status"] if canonical else ("immature" if local_statuses["immature"] else ("invalid_target_version" if local_statuses["invalid_target_version"] else ("invalid" if local_statuses["invalid"] else ("unknown" if local_statuses["unknown"] else "missing"))))),
            "actual_direction": canonical["direction"] if canonical else None,
            "actual_return": canonical["return_value"] if canonical else None,
            "bar_dates": canonical["bar_dates"] if canonical else [],
            "bar_sha256s": canonical["bar_sha256s"] if canonical else [],
            "predictions": per_method,
        })

    all_metrics = {method: _finalize(metrics) for method, metrics in all_metrics.items()}
    month_rows = {month: {method: _finalize(metrics) for method, metrics in by_method.items()} for month, by_method in sorted(month_rows.items())}
    anchor_rows = {anchor: {method: _finalize(metrics) for method, metrics in by_method.items()} for anchor, by_method in sorted(anchor_rows.items())}
    coverage_comparison = {}
    if "candidate" in methods and "B2" in methods:
        for field in ("full_slot_coverage", "mature_label_coverage"):
            candidate_value = all_metrics["candidate"][field]
            baseline_value = all_metrics["B2"][field]
            coverage_comparison[field] = {
                "candidate": candidate_value, "B2": baseline_value,
                "comparable": candidate_value is not None and baseline_value is not None,
                "candidate_not_below_B2": candidate_value is not None and baseline_value is not None and candidate_value >= baseline_value,
            }
    roster = [{"slot_id": row.get("slot_id"), "instrument_id": row.get("instrument_id"), "anchor_at": row.get("anchor_at")} for row in rows if isinstance(row, dict)]
    source_lock = source_lock_sha256 if source_lock_sha256 is not None else sha256_json(roster)
    summary = {
        "status": "descriptive_only", "slot_count": len(rows), "methods": all_metrics,
        "months": month_rows, "anchors": anchor_rows, "label_counts": dict(sorted(label_counts.items())),
        "invalid_label_reasons": dict(sorted(invalid_label_reasons.items())),
        "invalid_slots": dict(sorted(invalid_slots.items())), "candidate_vs_B2_coverage": coverage_comparison,
        "sampling_seed": sampling_seed, "source_lock_sha256": source_lock,
        "limitations": ["No preregistered inferential acceptance rule supplied", "No confidence-bound claim", "Metrics are descriptive and cannot establish future accuracy"],
    }
    if historical_diagnostic:
        summary["limitations"].append("Historical diagnostic only; not an independent time-out validation")
    report_sha256 = sha256_json({"summary": summary, "paired_rows": paired_rows})
    evaluation_id = sha256_json({"trial_version_id": trial_version_id, "roster_sha256": source_lock, "report_sha256": report_sha256, "sampling_seed": sampling_seed})
    record = {
        "schema_version": 1, "revision": 1, "evaluation_id": evaluation_id,
        "trial_version_id": trial_version_id, "target_version": "next_3_valid_stock_bars_v1",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sampling_seed": sampling_seed, "slot_count": len(rows), "slot_roster_sha256": source_lock,
        "method_versions": method_versions,
        "metrics": {"methods": all_metrics, "months": month_rows, "anchors": anchor_rows, "label_counts": dict(sorted(label_counts.items())), "invalid_label_reasons": dict(sorted(invalid_label_reasons.items())), "candidate_vs_B2_coverage": coverage_comparison},
        "status": "descriptive_only", "limitations": summary["limitations"], "report_sha256": report_sha256,
        "metadata": {"paired_rows": paired_rows, "invalid_slots": dict(sorted(invalid_slots.items())), "historical_diagnostic": historical_diagnostic, "source_lock_sha256": source_lock},
    }
    record = validate_record("evaluation_run", record)
    return {"summary": summary, "paired_rows": paired_rows, "evaluation_record": record}


def sample_asof_universe(instruments: Iterable[dict[str, Any]], *, anchor_at: str, seed: int, sample_size: int = 1000) -> dict[str, Any]:
    """Deterministically sample PIT-eligible active instruments by SHA-256 rank."""
    from .contracts import pit_availability
    if isinstance(seed, bool) or not isinstance(seed, int) or isinstance(sample_size, bool) or not isinstance(sample_size, int) or sample_size < 1:
        raise ValueError("invalid_sample_parameters")
    requested = list(instruments)
    eligible: list[str] = []
    excluded: Counter[str] = Counter()
    seen: set[str] = set()
    for instrument in requested:
        if not isinstance(instrument, dict):
            excluded["instrument_not_object"] += 1
            continue
        available, reason = pit_availability("instrument", instrument, anchor_at)
        if not available:
            excluded[reason] += 1
            continue
        instrument_id = instrument.get("instrument_id")
        if instrument.get("state") != "active":
            excluded["not_active_at_anchor"] += 1
            continue
        exchange, normalized_code = _a_share_exchange_and_code(instrument)
        if exchange is None:
            excluded["exchange_not_in_shanghai_or_shenzhen"] += 1
            continue
        if normalized_code is None:
            excluded["not_eligible_mainland_a_share_code"] += 1
            continue
        metadata = instrument.get("metadata") if isinstance(instrument.get("metadata"), dict) else {}
        security_type = metadata.get("security_type")
        if security_type is not None and security_type not in {"stock_a", "a_share", "equity"}:
            excluded["instrument_security_type_not_a_share"] += 1
            continue
        if not isinstance(instrument_id, str) or not instrument_id:
            excluded["instrument_id_missing"] += 1
            continue
        if instrument_id in seen:
            excluded["duplicate_instrument_id"] += 1
            continue
        seen.add(instrument_id)
        eligible.append(instrument_id)
    ranked = sorted(eligible, key=lambda instrument_id: (hashlib.sha256(f"{seed}|{anchor_at}|{instrument_id}".encode("utf-8")).hexdigest(), instrument_id))
    roster = ranked[:sample_size]
    pool_hash = sha256_json(sorted(eligible))
    roster_hash = sha256_json(roster)
    status = "ready" if len(roster) == sample_size else "insufficient_universe"
    return {
        "status": status, "seed": seed, "anchor_at": anchor_at,
        "requested_universe_rows": len(requested), "eligible_pool_count": len(eligible),
        "requested_sample_size": sample_size, "selected_count": len(roster),
        "eligible_instrument_ids": sorted(eligible),
        "eligible_pool_sha256": pool_hash, "roster_sha256": roster_hash,
        "selected_instrument_ids": roster, "excluded": dict(sorted(excluded.items())),
        "reason": None if status == "ready" else "eligible_pool_below_requested_sample_size_no_top_up",
    }
