"""Descriptive, ledger-bound M0/M1 probability evaluator for research only.

Raw scores are mapped to ``p_eval`` solely inside this report.  The value is
never written to ``forecast_snapshot.metadata.probability`` and is never
exposed as a calibrated forecast.  Missing or inconsistent rows stay in the
requested denominator with explicit reasons.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime
import math
import re
from typing import Any

from research.knowledge_graph.contracts import (
    ContractError,
    forecast_snapshot_artifact_error,
    sha256_json,
    validate_record,
)


SCHEMA_VERSION = "paired-probability-evaluator-v1"
METHOD_VERSION = "paired-brier-descriptive-v1"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _hash_ok(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value.strip()))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else str(value or "").strip()


def sigmoid_for_evaluation(raw_score: Any) -> float | None:
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)) or not math.isfinite(float(raw_score)):
        return None
    value = float(raw_score)
    if value >= 0:
        z = math.exp(-min(value, 709.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(value, -709.0))
    return z / (1.0 + z)


def _ledger_snapshot(raw: Any, *, side: str, instrument_id: str, anchor_at: str) -> tuple[dict[str, Any] | None, str | None, str | None]:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("payload"), dict):
        return None, f"{side}_snapshot_ledger_missing", None
    ledger = dict(raw)
    try:
        snapshot = validate_record("forecast_snapshot", dict(ledger["payload"]))
    except (ContractError, TypeError, ValueError):
        return None, f"{side}_snapshot_invalid", None
    if (ledger.get("record_id") != snapshot["snapshot_id"]
            or ledger.get("revision") != snapshot["revision"]
            or ledger.get("payload_sha256") != sha256_json(snapshot)):
        return None, f"{side}_snapshot_ledger_hash_mismatch", None
    if snapshot["instrument_id"] != instrument_id or snapshot["anchor_at"] != anchor_at:
        return None, f"{side}_snapshot_identity_mismatch", None
    artifact_error = forecast_snapshot_artifact_error(snapshot)
    if artifact_error is not None:
        return None, f"{side}_{artifact_error}", None
    metadata = snapshot.get("metadata") if isinstance(snapshot.get("metadata"), dict) else {}
    candidate = metadata.get("candidate_forecasts") if isinstance(metadata.get("candidate_forecasts"), dict) else {}
    if candidate.get("status") != "candidate_score_only":
        return None, f"{side}_raw_score_candidate_missing", None
    score = sigmoid_for_evaluation(candidate.get("raw_score"))
    if score is None:
        return None, f"{side}_raw_score_invalid", None
    if snapshot.get("probability") is not None or snapshot.get("direction") != "unknown":
        return None, f"{side}_formal_probability_or_direction_present", None
    roster_hash = metadata.get("universe_roster_sha256") or metadata.get("roster_sha256")
    return snapshot, None, roster_hash if isinstance(roster_hash, str) else None


def _ledger_label(raw: Any, *, target_version: str) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("payload"), dict):
        return None, "label_ledger_missing"
    ledger = dict(raw)
    try:
        label = validate_record("label_event", dict(ledger["payload"]))
    except (ContractError, TypeError, ValueError):
        return None, "label_invalid"
    if (ledger.get("record_id") != label["label_id"]
            or ledger.get("revision") != label["revision"]
            or ledger.get("payload_sha256") != sha256_json(label)):
        return None, "label_ledger_hash_mismatch"
    if label["target_version"] != target_version:
        return None, "label_target_version_mismatch"
    return label, None


def evaluate_paired_probability(
    *,
    paired_experiment_id: str,
    trial_version_id: str,
    target_version: str,
    rows: Iterable[Mapping[str, Any]],
    sampling_seed: int,
    created_at: str,
    method_versions: Mapping[str, str] | None = None,
    paired_manifest_sha256: str | None = None,
    trial_spec_sha256: str | None = None,
    universe_roster_sha256: str | None = None,
    paired_ledger_index_ref: Mapping[str, Any] | None = None,
    paired_ledger_index_sha256: str | None = None,
) -> dict[str, Any]:
    """Evaluate exact paired ledger rows descriptively and retain all denominators."""
    raw_rows = [dict(item) for item in rows]
    methods = dict(method_versions or {"evaluator": METHOD_VERSION})
    identity_refs = {
        "paired_manifest_sha256": paired_manifest_sha256,
        "trial_spec_sha256": trial_spec_sha256,
        "universe_roster_sha256": universe_roster_sha256,
    }
    invalid_refs = [name for name, value in identity_refs.items() if value is not None and not _hash_ok(value)]
    if paired_ledger_index_ref is not None:
        if (not isinstance(paired_ledger_index_ref, Mapping)
                or set(paired_ledger_index_ref) != {"record_type", "record_id", "revision", "payload_sha256"}
                or paired_ledger_index_ref.get("record_type") != "paired_ledger_index"
                or not isinstance(paired_ledger_index_ref.get("record_id"), str)
                or not paired_ledger_index_ref.get("record_id")
                or isinstance(paired_ledger_index_ref.get("revision"), bool)
                or not isinstance(paired_ledger_index_ref.get("revision"), int)
                or paired_ledger_index_ref["revision"] < 1
                or not _hash_ok(paired_ledger_index_ref.get("payload_sha256"))):
            invalid_refs.append("paired_ledger_index_ref")
        if not _hash_ok(paired_ledger_index_sha256):
            invalid_refs.append("paired_ledger_index_sha256")
    elif paired_ledger_index_sha256 is not None:
        invalid_refs.append("paired_ledger_index_ref")
    if invalid_refs:
        return {
            "schema_version": SCHEMA_VERSION,
            "status": "not_evaluable",
            "reason": "paired_identity_hash_invalid",
            "invalid_refs": sorted(invalid_refs),
            "metrics": {"requested_slots": len(raw_rows)},
            "missing_by_reason": {"paired_identity_hash_invalid": len(invalid_refs)},
            "paired_rows": [],
        }
    reasons: Counter[str] = Counter()
    paired_rows: list[dict[str, Any]] = []
    rowset_by_anchor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    metrics = {
        "requested_slots": len(raw_rows),
        "m0_feature_available": 0,
        "m1_feature_available": 0,
        "paired_feature_available": 0,
        "mature_labels": 0,
        "nonflat_mature_labels": 0,
        "paired_scored_rows": 0,
        "flat_labels": 0,
        "brier_m0": None,
        "brier_m1": None,
        "delta_brier_m1_minus_m0": None,
        "logloss_m0": None,
        "logloss_m1": None,
        "direction_hits_m0": 0,
        "direction_hits_m1": 0,
        "reverse_m0": 0,
        "reverse_m1": 0,
    }
    brier_m0: list[float] = []
    brier_m1: list[float] = []
    logloss_m0: list[float] = []
    logloss_m1: list[float] = []
    seen_slots: set[str] = set()
    for index, raw in enumerate(raw_rows):
        if not isinstance(raw, Mapping):
            reasons["slot_not_object"] += 1
            continue
        slot_id = _text(raw.get("slot_id"))
        instrument_id = _text(raw.get("instrument_id"))
        anchor_at = _text(raw.get("anchor_at"))
        if not slot_id or not instrument_id or not anchor_at:
            reasons["slot_identity_missing"] += 1
            continue
        if slot_id in seen_slots:
            reasons["duplicate_slot_id"] += 1
            continue
        seen_slots.add(slot_id)
        m0, m0_reason, m0_roster = _ledger_snapshot(raw.get("m0"), side="m0", instrument_id=instrument_id, anchor_at=anchor_at)
        m1, m1_reason, m1_roster = _ledger_snapshot(raw.get("m1"), side="m1", instrument_id=instrument_id, anchor_at=anchor_at)
        if m0 is not None:
            metrics["m0_feature_available"] += 1
        elif m0_reason:
            reasons[m0_reason] += 1
        if m1 is not None:
            metrics["m1_feature_available"] += 1
        elif m1_reason:
            reasons[m1_reason] += 1
        roster_hash = raw.get("universe_roster_sha256")
        roster_pair_valid = (
            m0 is not None and m1 is not None and _hash_ok(m0_roster)
            and m0_roster == m1_roster
            and (roster_hash is None or roster_hash in {m0_roster, m1_roster})
        )
        if m0 is not None and m1 is not None:
            if not roster_pair_valid:
                reasons["paired_roster_hash_mismatch"] += 1
            else:
                metrics["paired_feature_available"] += 1
        label, label_reason = _ledger_label(raw.get("label"), target_version=target_version)
        if label is None:
            if label_reason:
                reasons[label_reason] += 1
        else:
            if label["status"] != "matured":
                reasons["label_not_matured"] += 1
            else:
                metrics["mature_labels"] += 1
                if label["direction"] == "flat":
                    metrics["flat_labels"] += 1
                elif label["direction"] in {"up", "down"}:
                    metrics["nonflat_mature_labels"] += 1
        scored = roster_pair_valid and label is not None and label["status"] == "matured" and label["direction"] in {"up", "down"}
        row_report = {
            "slot_id": slot_id,
            "instrument_id": instrument_id,
            "anchor_at": anchor_at,
            "label_status": label["status"] if label else "unknown",
            "m0_snapshot_sha256": sha256_json(m0) if m0 else None,
            "m1_snapshot_sha256": sha256_json(m1) if m1 else None,
            "label_sha256": sha256_json(label) if label else None,
            "scored": scored,
            "p_eval_m0": None,
            "p_eval_m1": None,
            "brier_m0": None,
            "brier_m1": None,
        }
        if scored:
            y = 1.0 if label["direction"] == "up" else 0.0
            p0 = sigmoid_for_evaluation(m0["metadata"]["candidate_forecasts"]["raw_score"])
            p1 = sigmoid_for_evaluation(m1["metadata"]["candidate_forecasts"]["raw_score"])
            if p0 is None or p1 is None:
                reasons["paired_raw_score_invalid"] += 1
                row_report["scored"] = False
            else:
                loss0, loss1 = (p0 - y) ** 2, (p1 - y) ** 2
                brier_m0.append(loss0)
                brier_m1.append(loss1)
                logloss_m0.append(-math.log(max(min(p0 if y else 1.0 - p0, 1.0 - 1e-15), 1e-15)))
                logloss_m1.append(-math.log(max(min(p1 if y else 1.0 - p1, 1.0 - 1e-15), 1e-15)))
                metrics["paired_scored_rows"] += 1
                direction0 = "up" if p0 >= 0.5 else "down"
                direction1 = "up" if p1 >= 0.5 else "down"
                metrics[f"direction_hits_m0"] += int(direction0 == label["direction"])
                metrics[f"direction_hits_m1"] += int(direction1 == label["direction"])
                metrics[f"reverse_m0"] += int(direction0 != label["direction"])
                metrics[f"reverse_m1"] += int(direction1 != label["direction"])
                row_report.update({"p_eval_m0": p0, "p_eval_m1": p1, "brier_m0": loss0, "brier_m1": loss1})
        paired_rows.append(row_report)
        rowset_by_anchor[anchor_at].append({
            "slot_id": slot_id,
            "instrument_id": instrument_id,
            "universe_roster_sha256": roster_hash,
            "m0_snapshot_sha256": row_report["m0_snapshot_sha256"],
            "m1_snapshot_sha256": row_report["m1_snapshot_sha256"],
            "label_sha256": row_report["label_sha256"],
        })
    scored_n = metrics["paired_scored_rows"]
    if scored_n:
        metrics["brier_m0"] = sum(brier_m0) / scored_n
        metrics["brier_m1"] = sum(brier_m1) / scored_n
        metrics["delta_brier_m1_minus_m0"] = metrics["brier_m1"] - metrics["brier_m0"]
        metrics["logloss_m0"] = sum(logloss_m0) / scored_n
        metrics["logloss_m1"] = sum(logloss_m1) / scored_n
    roster_hash = sha256_json([row for row in raw_rows if isinstance(row, Mapping)])
    paired_rowset_hashes = {anchor: sha256_json(sorted(items, key=lambda item: (item["instrument_id"], item["slot_id"]))) for anchor, items in sorted(rowset_by_anchor.items())}
    report_body = {
        "paired_experiment_id": _text(paired_experiment_id),
        "metrics": metrics,
        "missing_by_reason": dict(sorted(reasons.items())),
        "paired_rowset_sha256_by_anchor": paired_rowset_hashes,
        "paired_rows": paired_rows,
    }
    report_sha = sha256_json(report_body)
    status = "descriptive_only" if scored_n else "not_evaluable"
    index_ref = dict(paired_ledger_index_ref) if isinstance(paired_ledger_index_ref, Mapping) else None
    evaluation_id = sha256_json({
        "paired_experiment_id": _text(paired_experiment_id),
        "trial_version_id": _text(trial_version_id),
        "report_sha256": report_sha,
        "sampling_seed": sampling_seed,
        "paired_ledger_index_ref": index_ref,
        "paired_ledger_index_sha256": paired_ledger_index_sha256,
    })
    limitations = [
        "p_eval is an uncalibrated evaluation-only sigmoid of raw_score",
        "No confirmatory inference or confidence-bound claim",
        "Production scoring, recommendation and trading chains are untouched",
    ]
    record = {
        "schema_version": 1,
        "revision": 1,
        "evaluation_id": evaluation_id,
        "trial_version_id": _text(trial_version_id),
        "target_version": _text(target_version),
        "created_at": _text(created_at),
        "sampling_seed": sampling_seed,
        "slot_count": len(raw_rows),
        "slot_roster_sha256": roster_hash,
        "method_versions": methods,
        "metrics": {**metrics, "missing_by_reason": dict(sorted(reasons.items())), "paired_rowset_sha256_by_anchor": paired_rowset_hashes},
        "status": status,
        "limitations": limitations,
        "report_sha256": report_sha,
        "metadata": {
            "paired_experiment_id": _text(paired_experiment_id),
            "paired_rows": paired_rows,
            "paired_manifest_sha256": paired_manifest_sha256,
            "trial_spec_sha256": trial_spec_sha256,
            "universe_roster_sha256": universe_roster_sha256,
            "paired_ledger_index_ref": index_ref,
            "paired_ledger_index_id": index_ref.get("record_id") if index_ref else None,
            "paired_ledger_index_sha256": paired_ledger_index_sha256,
            "ledger_index_sha256": paired_ledger_index_sha256,
            "method_versions": methods,
            "paired_rowset_sha256_by_anchor": paired_rowset_hashes,
            "denominators": metrics,
            "production_status": "research_only",
            "probability_status": "uncalibrated_evaluation_only",
        },
    }
    try:
        record = validate_record("evaluation_run", record)
    except (ContractError, TypeError, ValueError):
        return {"schema_version": SCHEMA_VERSION, "status": "not_evaluable", "reason": "evaluation_record_contract_invalid", "metrics": metrics, "missing_by_reason": dict(sorted(reasons.items())), "paired_rows": paired_rows}
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "evaluation_record": record,
        "metrics": metrics,
        "missing_by_reason": dict(sorted(reasons.items())),
        "paired_rowset_sha256_by_anchor": paired_rowset_hashes,
        "paired_rows": paired_rows,
        "report_sha256": report_sha,
    }


__all__ = ["METHOD_VERSION", "SCHEMA_VERSION", "evaluate_paired_probability", "sigmoid_for_evaluation"]
