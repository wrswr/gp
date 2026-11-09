"""Draft validator for the C6 forecast-only dataset contract.

This module is deliberately separate from the frozen retrospective P6 adapter.
It validates metadata and denominator integrity only; it does not read a data
store, calculate features, train a model, start Qlib, or emit trading actions.
The contract remains a draft until independent review and explicit freeze.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping, Sequence


SCHEMA_VERSION = "lumo-c6-prospective-forecast-v1"
TARGET_DEFINITION_VERSION = "close-session-return-v1"
PREDICTION_ORIGIN = "prospective_at_cutoff"
MAX_JSONL_ROW_CHARS = 1_048_576
HORIZONS = (1, 2, 3)
STATES = ("eligible", "missing", "coverage_missing", "suspended", "delisted",
          "invalid", "purged", "immature", "late")
SPLITS = ("train", "validation", "confirmation")
PRICE_ADJUSTMENTS = ("raw", "qfq", "hfq")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

_MANIFEST_FIELDS = {
    "schema_version", "run_id", "task_id", "dataset_kind",
    "target_definition_version", "horizons_sessions", "decision_cutoff",
    "validation_fit_cutoff_at", "confirmation_model_frozen_at",
    "dataset_as_of", "prediction_origin", "universe_id", "universe_as_of",
    "universe_sha256", "candidate_frame_sha256", "requested_securities", "requested_sessions",
    "candidate_security_sessions", "requested_security_sessions", "excluded_security_sessions",
    "calendar_ref", "calendar_sha256", "calendar_sessions", "bar_source_ref", "bar_source_sha256",
    "price_adjustment", "adjustment_definition_sha256", "feature_schema_version", "feature_sha256",
    "registered_feature_ids", "target_source_ref", "target_sha256", "splits",
    "purge_sessions", "seed",
    "model_config_sha256", "dependency_lock_sha256", "parameter_budget",
    "run_budget",
}
_ROW_FIELDS = {
    "security_id", "prediction_session", "horizon_sessions", "split", "state",
    "reason_code", "decision_cutoff", "feature_available_at", "label_end_session",
    "membership_available_at", "label_received_at", "price_adjustment", "source_refs",
    "target_value", "row_sha256",
}


class ForecastContractError(ValueError):
    """Stable validation failure with a machine-readable code."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}:{detail}" if detail else code)


def _fail(code: str, detail: str = "") -> None:
    raise ForecastContractError(code, detail)


def canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ForecastContractError("json_value_invalid") from exc


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def load_json_no_duplicates(raw: str | bytes) -> Any:
    """Parse strict JSON and reject duplicate keys rather than silently losing one."""
    def object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                _fail("duplicate_json_key", key)
            result[key] = value
        return result

    try:
        return json.loads(raw, object_pairs_hook=object_pairs,
                          parse_constant=lambda _value: _fail("non_finite_json_number"))
    except ForecastContractError:
        raise
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise ForecastContractError("json_invalid") from exc


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("text_required", field)
    return value.strip()


def _hash(value: Any, field: str) -> str:
    value = _text(value, field).lower()
    if not _HASH_RE.fullmatch(value):
        _fail("sha256_invalid", field)
    return value


def _timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        _fail("timestamp_invalid", field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ForecastContractError("timestamp_invalid", field) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _fail("timezone_required", field)
    return parsed.astimezone(timezone.utc)


def _session(value: Any, field: str) -> date:
    if not isinstance(value, str):
        _fail("session_invalid", field)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ForecastContractError("session_invalid", field) from exc
    if parsed.isoformat() != value:
        _fail("session_not_canonical", field)
    return parsed


def _unique_text_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or not value:
        _fail("nonempty_list_required", field)
    items = [_text(item, field) for item in value]
    if len(items) != len(set(items)):
        _fail("duplicate_list_item", field)
    return items


def validate_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the draft v1 manifest and return a normalized copy."""
    if not isinstance(manifest, Mapping):
        _fail("manifest_not_object")
    keys = set(manifest)
    missing, unknown = _MANIFEST_FIELDS - keys, keys - _MANIFEST_FIELDS
    if missing:
        _fail("manifest_field_missing", ",".join(sorted(missing)))
    if unknown:
        _fail("manifest_field_unknown", ",".join(sorted(unknown)))
    if manifest["schema_version"] != SCHEMA_VERSION:
        _fail("schema_version_unsupported")
    if manifest["target_definition_version"] != TARGET_DEFINITION_VERSION:
        _fail("target_version_unsupported")
    if manifest["prediction_origin"] != PREDICTION_ORIGIN:
        _fail("prediction_origin_not_prospective")
    if manifest["dataset_kind"] not in ("development", "validation", "confirmation"):
        _fail("dataset_kind_invalid")
    for field in ("run_id", "task_id", "universe_id", "calendar_ref", "bar_source_ref",
                  "price_adjustment", "feature_schema_version", "target_source_ref"):
        _text(manifest[field], field)
    for field in ("universe_sha256", "calendar_sha256", "bar_source_sha256",
                  "adjustment_definition_sha256", "feature_sha256", "target_sha256",
                  "model_config_sha256", "dependency_lock_sha256"):
        _hash(manifest[field], field)
    if manifest["price_adjustment"] not in PRICE_ADJUSTMENTS:
        _fail("price_adjustment_unsupported")
    feature_ids = _unique_text_list(manifest["registered_feature_ids"], "registered_feature_ids")
    _timestamp(manifest["decision_cutoff"], "decision_cutoff")
    dataset_as_of = _timestamp(manifest["dataset_as_of"], "dataset_as_of")
    validation_fit_cutoff = _timestamp(manifest["validation_fit_cutoff_at"], "validation_fit_cutoff_at")
    confirmation_frozen = _timestamp(manifest["confirmation_model_frozen_at"], "confirmation_model_frozen_at")
    if not (validation_fit_cutoff < confirmation_frozen <= dataset_as_of):
        _fail("fit_cutoff_order_invalid")
    universe_as_of = _timestamp(manifest["universe_as_of"], "universe_as_of")
    if universe_as_of > dataset_as_of:
        _fail("universe_as_of_after_dataset_as_of")

    horizons = manifest["horizons_sessions"]
    if (not isinstance(horizons, list) or not horizons
            or any(isinstance(x, bool) or not isinstance(x, int) or x not in HORIZONS for x in horizons)):
        _fail("horizons_invalid")
    if len(horizons) != len(set(horizons)):
        _fail("horizons_duplicate")
    securities = _unique_text_list(manifest["requested_securities"], "requested_securities")
    sessions_raw = manifest["requested_sessions"]
    if not isinstance(sessions_raw, list) or not sessions_raw:
        _fail("nonempty_list_required", "requested_sessions")
    sessions = [_session(item, "requested_sessions") for item in sessions_raw]
    if sessions != sorted(set(sessions)):
        _fail("requested_sessions_not_unique_sorted")
    calendar_raw = manifest["calendar_sessions"]
    if not isinstance(calendar_raw, list) or not calendar_raw:
        _fail("calendar_sessions_required")
    calendar_cutoffs: dict[str, str] = {}
    calendar_days: list[date] = []
    cutoff_datetimes: list[datetime] = []
    for index, item in enumerate(calendar_raw):
        if not isinstance(item, Mapping) or set(item) != {"session", "decision_cutoff"}:
            _fail("calendar_session_record_invalid", str(index))
        day = _session(item["session"], f"calendar_sessions[{index}].session")
        cutoff = _timestamp(item["decision_cutoff"], f"calendar_sessions[{index}].decision_cutoff")
        calendar_days.append(day)
        cutoff_datetimes.append(cutoff)
        calendar_cutoffs[day.isoformat()] = item["decision_cutoff"]
    if calendar_days != sorted(set(calendar_days)):
        _fail("calendar_sessions_not_unique_sorted")
    if cutoff_datetimes != sorted(set(cutoff_datetimes)):
        _fail("calendar_cutoffs_not_unique_sorted")
    if not set(sessions).issubset(set(calendar_days)):
        _fail("requested_session_not_in_calendar")
    if sha256_json(calendar_raw) != _hash(manifest["calendar_sha256"], "calendar_sha256"):
        _fail("calendar_sessions_hash_mismatch")
    membership_slots = manifest["requested_security_sessions"]
    if not isinstance(membership_slots, list) or not membership_slots:
        _fail("requested_membership_slots_required")
    normalized_memberships: dict[tuple[str, str], dict[str, Any]] = {}
    for index, item in enumerate(membership_slots):
        if not isinstance(item, Mapping) or set(item) != {
            "security_id", "prediction_session", "membership_available_at", "source_ref", "source_sha256"
        }:
            _fail("membership_slot_invalid", str(index))
        security = _text(item["security_id"], f"membership[{index}].security_id")
        session = _session(item["prediction_session"], f"membership[{index}].prediction_session").isoformat()
        if security not in securities or session not in set(sessions_raw):
            _fail("membership_slot_outside_manifest", str(index))
        key = (security, session)
        if key in normalized_memberships:
            _fail("duplicate_membership_slot", ":".join(key))
        _timestamp(item["membership_available_at"], f"membership[{index}].membership_available_at")
        _text(item["source_ref"], f"membership[{index}].source_ref")
        _hash(item["source_sha256"], f"membership[{index}].source_sha256")
        normalized_memberships[key] = dict(item)
    if sha256_json(membership_slots) != _hash(manifest["universe_sha256"], "universe_sha256"):
        _fail("universe_membership_hash_mismatch")

    # The pre-screen request frame is partitioned into PIT members (which get
    # forecast rows) and explicit exclusions (which remain in the denominator
    # ledger). A self-consistent frame still needs independent source review.
    candidate_slots = manifest["candidate_security_sessions"]
    if not isinstance(candidate_slots, list) or not candidate_slots:
        _fail("candidate_security_sessions_required")
    normalized_candidates: dict[tuple[str, str], dict[str, Any]] = {}
    for index, item in enumerate(candidate_slots):
        if not isinstance(item, Mapping) or set(item) != {
            "security_id", "prediction_session", "source_ref", "source_sha256"
        }:
            _fail("candidate_slot_invalid", str(index))
        security = _text(item["security_id"], f"candidate[{index}].security_id")
        session = _session(item["prediction_session"], f"candidate[{index}].prediction_session").isoformat()
        key = (security, session)
        if security not in securities or session not in sessions_raw:
            _fail("candidate_slot_outside_manifest", str(index))
        if key in normalized_candidates:
            _fail("duplicate_candidate_slot", ":".join(key))
        _text(item["source_ref"], f"candidate[{index}].source_ref")
        _hash(item["source_sha256"], f"candidate[{index}].source_sha256")
        normalized_candidates[key] = dict(item)
    if set(security for security, _ in normalized_candidates) != set(securities):
        _fail("candidate_security_union_mismatch")
    if set(session for _, session in normalized_candidates) != set(sessions_raw):
        _fail("candidate_session_coverage_mismatch")
    if sha256_json(candidate_slots) != _hash(manifest["candidate_frame_sha256"], "candidate_frame_sha256"):
        _fail("candidate_frame_hash_mismatch")

    exclusions = manifest["excluded_security_sessions"]
    if not isinstance(exclusions, list):
        _fail("excluded_security_sessions_invalid")
    normalized_exclusions: dict[tuple[str, str], dict[str, Any]] = {}
    allowed_exclusion_reasons = {
        "not_in_pit_universe_asof_cutoff",
        "membership_unverified_asof_cutoff",
    }
    for index, item in enumerate(exclusions):
        if not isinstance(item, Mapping) or set(item) != {
            "security_id", "prediction_session", "reason_code", "source_ref", "source_sha256"
        }:
            _fail("exclusion_slot_invalid", str(index))
        security = _text(item["security_id"], f"exclusion[{index}].security_id")
        session = _session(item["prediction_session"], f"exclusion[{index}].prediction_session").isoformat()
        key = (security, session)
        if key not in normalized_candidates:
            _fail("exclusion_slot_outside_candidate_frame", ":".join(key))
        if key in normalized_exclusions or key in normalized_memberships:
            _fail("candidate_partition_overlap", ":".join(key))
        if item["reason_code"] not in allowed_exclusion_reasons:
            _fail("exclusion_reason_invalid", ":".join(key))
        _text(item["source_ref"], f"exclusion[{index}].source_ref")
        _hash(item["source_sha256"], f"exclusion[{index}].source_sha256")
        normalized_exclusions[key] = dict(item)
    if set(normalized_candidates) != set(normalized_memberships) | set(normalized_exclusions):
        _fail("candidate_partition_incomplete")

    splits = manifest["splits"]
    if not isinstance(splits, Mapping) or set(splits) != set(SPLITS):
        _fail("splits_invalid")
    normalized_splits: dict[str, tuple[date, date]] = {}
    for split in SPLITS:
        interval = splits[split]
        if not isinstance(interval, Mapping) or set(interval) != {"start_session", "end_session"}:
            _fail("split_interval_invalid", split)
        start = _session(interval["start_session"], f"splits.{split}.start_session")
        end = _session(interval["end_session"], f"splits.{split}.end_session")
        if end < start:
            _fail("split_interval_reversed", split)
        normalized_splits[split] = (start, end)
    if not (normalized_splits["train"][1] < normalized_splits["validation"][0]
            and normalized_splits["validation"][1] < normalized_splits["confirmation"][0]):
        _fail("split_intervals_overlap_or_unordered")
    if any(s < normalized_splits["train"][0] or s > normalized_splits["confirmation"][1] for s in sessions):
        _fail("requested_session_outside_splits")
    purge = manifest["purge_sessions"]
    if isinstance(purge, bool) or not isinstance(purge, int) or purge < max(horizons):
        _fail("purge_below_max_horizon")
    for field in ("seed", "parameter_budget", "run_budget"):
        value = manifest[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            _fail("positive_integer_required", field)

    return {**dict(manifest), "horizons_sessions": list(horizons),
            "registered_feature_ids": feature_ids,
            "calendar_cutoff_by_session": calendar_cutoffs,
            "calendar_session_dates": [day.isoformat() for day in calendar_days],
            "requested_securities": securities, "requested_sessions": sessions_raw,
            "candidate_security_sessions": [dict(item) for item in candidate_slots],
            "excluded_security_sessions": [dict(item) for item in exclusions]}


def _split_for(day: date, splits: Mapping[str, tuple[date, date]]) -> str | None:
    for name in SPLITS:
        start, end = splits[name]
        if start <= day <= end:
            return name
    return None


def validate_rows(manifest: Mapping[str, Any], rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Validate slot completeness, PIT availability, label maturity and purge.

    One row is required for every requested security/session/horizon tuple.
    A row's hash is SHA-256 over the canonical row with ``row_sha256`` omitted.
    """
    frozen = validate_manifest(manifest)
    if not isinstance(rows, Iterable) or isinstance(rows, (str, bytes, Mapping)):
        _fail("rows_not_iterable")
    securities = set(frozen["requested_securities"])
    sessions = set(frozen["requested_sessions"])
    horizons = set(frozen["horizons_sessions"])
    calendar_dates = frozen["calendar_session_dates"]
    memberships = {
        (item["security_id"], item["prediction_session"]): item
        for item in frozen["requested_security_sessions"]
    }
    splits = {name: (_session(bounds["start_session"], name),
                     _session(bounds["end_session"], name))
              for name, bounds in frozen["splits"].items()}
    as_of = _timestamp(frozen["dataset_as_of"], "dataset_as_of")
    validation_fit_cutoff = _timestamp(frozen["validation_fit_cutoff_at"], "validation_fit_cutoff_at")
    confirmation_frozen = _timestamp(frozen["confirmation_model_frozen_at"], "confirmation_model_frozen_at")
    # Streaming callers are already required to be strictly ordered, so their
    # previous key is sufficient for duplicate detection. Sequence callers
    # retain the historical order-independent digest behavior and need indexes.
    ordered_input = not isinstance(rows, Sequence)
    slots: set[tuple[str, str, int]] | None = None if ordered_input else set()
    slot_rows: dict[tuple[str, str, int], Mapping[str, Any]] | None = {} if not ordered_input else None
    digest = hashlib.sha256()
    digest.update(b"[")
    previous_stream_key: tuple[str, str, int] | None = None
    stream_first = True
    row_count = 0
    counts: Counter[tuple[str, int, str]] = Counter()
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            _fail("row_not_object", str(index))
        keys = set(row)
        if keys != _ROW_FIELDS:
            _fail("row_fields_mismatch", str(index))
        security = _text(row["security_id"], f"rows[{index}].security_id")
        session = _session(row["prediction_session"], f"rows[{index}].prediction_session")
        horizon = row["horizon_sessions"]
        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon not in horizons:
            _fail("row_horizon_invalid", str(index))
        membership_key = (security, session.isoformat())
        if security not in securities or session.isoformat() not in sessions or membership_key not in memberships:
            _fail("row_outside_requested_universe", str(index))
        key = (security, session.isoformat(), horizon)
        if ordered_input:
            if previous_stream_key is not None and key <= previous_stream_key:
                if key == previous_stream_key:
                    _fail("duplicate_row_slot", ":".join(map(str, key)))
                _fail("stream_rows_not_strictly_sorted", f"index={index}")
            if not stream_first:
                digest.update(b",")
            digest.update(canonical_json(row).encode("utf-8"))
            previous_stream_key = key
            stream_first = False
        elif slots is not None and key in slots:
            _fail("duplicate_row_slot", ":".join(map(str, key)))
        split = row["split"]
        if split not in SPLITS or _split_for(session, splits) != split:
            _fail("row_split_mismatch", ":".join(map(str, key)))
        state = row["state"]
        if state not in STATES:
            _fail("row_state_invalid", ":".join(map(str, key)))
        reason = row["reason_code"]
        if state == "eligible":
            if reason is not None:
                _fail("eligible_row_has_reason", ":".join(map(str, key)))
        elif not isinstance(reason, str) or not reason.strip():
            _fail("noneligible_reason_required", ":".join(map(str, key)))

        decision_cutoff = _timestamp(row["decision_cutoff"], f"rows[{index}].decision_cutoff")
        if decision_cutoff > _timestamp(frozen["decision_cutoff"], "decision_cutoff"):
            _fail("row_decision_cutoff_after_manifest")
        expected_cutoff = frozen["calendar_cutoff_by_session"].get(session.isoformat())
        if expected_cutoff is None or decision_cutoff != _timestamp(expected_cutoff, "calendar_session_cutoff"):
            _fail("row_cutoff_not_bound_to_session_calendar", ":".join(map(str, key)))
        if split == "validation" and validation_fit_cutoff > decision_cutoff:
            _fail("validation_fit_after_prediction_cutoff")
        if split == "confirmation" and confirmation_frozen > decision_cutoff:
            _fail("confirmation_model_frozen_after_prediction_cutoff")
        if row["price_adjustment"] != frozen["price_adjustment"]:
            _fail("row_price_adjustment_mismatch")
        membership_available = _timestamp(row["membership_available_at"], f"rows[{index}].membership_available_at")
        expected_membership_time = _timestamp(memberships[membership_key]["membership_available_at"], "membership_available_at")
        if membership_available != expected_membership_time or membership_available > decision_cutoff:
            _fail("membership_not_known_at_cutoff", ":".join(map(str, key)))
        feature_available = row["feature_available_at"]
        if not isinstance(feature_available, Mapping):
            _fail("feature_availability_map_invalid", ":".join(map(str, key)))
        if state == "eligible" and not feature_available:
            _fail("eligible_feature_availability_missing", ":".join(map(str, key)))
        feature_keys = set(feature_available)
        registered = set(frozen["registered_feature_ids"])
        if feature_keys - registered:
            _fail("unknown_feature_id", ":".join(sorted(feature_keys - registered)))
        if state == "eligible" and feature_keys != registered:
            _fail("eligible_feature_set_incomplete", ":".join(map(str, key)))
        for feature_id, available_text in feature_available.items():
            if not isinstance(feature_id, str) or not feature_id.strip():
                _fail("feature_id_invalid", ":".join(map(str, key)))
            available_at = _timestamp(available_text, f"rows[{index}].feature_available_at.{feature_id}")
            if available_at > decision_cutoff:
                _fail("future_feature_available", f"{':'.join(map(str, key))}:{feature_id}")

        label_end_value = row["label_end_session"]
        label_received_value = row["label_received_at"]
        target_value = row["target_value"]
        if label_end_value is None:
            label_end = None
        else:
            label_end = _session(label_end_value, f"rows[{index}].label_end_session")
            if label_end <= session:
                _fail("label_end_not_after_prediction", ":".join(map(str, key)))
        calendar_index = calendar_dates.index(session.isoformat())
        target_index = calendar_index + horizon
        expected_label_end = date.fromisoformat(calendar_dates[target_index]) if target_index < len(calendar_dates) else None
        if expected_label_end is None:
            if state != "immature" or label_end is not None:
                _fail("target_horizon_outside_calendar", ":".join(map(str, key)))
        elif label_end != expected_label_end:
            _fail("label_end_horizon_mismatch", ":".join(map(str, key)))
        if label_received_value is None:
            received_at = None
        else:
            received_at = _timestamp(label_received_value, f"rows[{index}].label_received_at")
        if state == "eligible":
            if label_end is None or received_at is None:
                _fail("eligible_label_provenance_missing", ":".join(map(str, key)))
            if label_end > as_of.date() or received_at > as_of:
                _fail("eligible_label_not_mature", ":".join(map(str, key)))
            if isinstance(target_value, bool) or not isinstance(target_value, (int, float)) or not math.isfinite(target_value):
                _fail("eligible_target_invalid", ":".join(map(str, key)))
            # A sample assigned to an earlier split is unusable if its label
            # interval reaches the next split; retain it explicitly as purged.
            next_split_start = (splits["validation"][0] if split == "train"
                                else splits["confirmation"][0] if split == "validation" else None)
            if next_split_start is not None and label_end >= next_split_start:
                _fail("overlapping_label_not_purged", ":".join(map(str, key)))
            label_cutoff = (validation_fit_cutoff if split == "train"
                            else confirmation_frozen if split == "validation" else as_of)
            if received_at > label_cutoff:
                _fail("label_received_after_fit_cutoff", ":".join(map(str, key)))
        elif target_value is not None:
            _fail("noneligible_target_must_be_withheld", ":".join(map(str, key)))
        elif state == "immature":
            is_unmature = (label_end is None or label_end > as_of.date()
                           or received_at is None or received_at > as_of)
            if not is_unmature:
                _fail("immature_label_is_mature", ":".join(map(str, key)))
            next_split_start = (splits["validation"][0] if split == "train"
                                else splits["confirmation"][0] if split == "validation" else None)
            if label_end is not None and next_split_start is not None and label_end >= next_split_start:
                _fail("overlapping_label_not_purged", ":".join(map(str, key)))
        elif state == "late":
            if label_end is None or received_at is None or label_end > as_of.date() or received_at > as_of:
                _fail("late_label_not_mature_by_dataset_as_of", ":".join(map(str, key)))
            label_cutoff = validation_fit_cutoff if split == "train" else confirmation_frozen if split == "validation" else as_of
            if received_at <= label_cutoff:
                _fail("late_label_received_before_fit_cutoff", ":".join(map(str, key)))
            next_split_start = (splits["validation"][0] if split == "train"
                                else splits["confirmation"][0] if split == "validation" else None)
            if next_split_start is not None and label_end >= next_split_start:
                _fail("overlapping_label_not_purged", ":".join(map(str, key)))
        elif state == "purged":
            if label_end is None:
                _fail("purged_label_end_missing", ":".join(map(str, key)))
            next_split_start = (splits["validation"][0] if split == "train"
                                else splits["confirmation"][0] if split == "validation" else None)
            if next_split_start is None or label_end < next_split_start:
                _fail("purge_not_justified", ":".join(map(str, key)))

        refs = row["source_refs"]
        if not isinstance(refs, Mapping) or not refs or any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() for k, v in refs.items()):
            _fail("row_source_refs_invalid", ":".join(map(str, key)))
        evidence_requirements = {
            "coverage_missing": ("coverage_missing", ("coverage_check_ref", "coverage_check_sha256")),
            "suspended": ("exchange_suspended", ("exchange_status_ref", "exchange_status_sha256")),
            "delisted": ("delisted_before_label_end", ("delisting_event_ref", "delisting_event_sha256")),
            "purged": ("label_overlaps_next_split", ()),
            "immature": ("label_immature", ()),
            "late": ("label_received_after_fit_cutoff", ()),
        }
        if state in evidence_requirements:
            expected_reason, required_refs = evidence_requirements[state]
            if reason != expected_reason:
                _fail("row_state_reason_mismatch", f"{':'.join(map(str, key))}:{state}")
            for ref_key in required_refs:
                if not isinstance(refs.get(ref_key), str) or not refs[ref_key].strip():
                    _fail("row_state_evidence_missing", f"{':'.join(map(str, key))}:{ref_key}")
            for hash_key in (field for field in required_refs if field.endswith("_sha256")):
                _hash(refs[hash_key], hash_key)
        if state == "missing" and not reason.startswith("missing_"):
            _fail("row_state_reason_mismatch", f"{':'.join(map(str, key))}:missing")
        if state == "invalid" and not reason.startswith("invalid_"):
            _fail("row_state_reason_mismatch", f"{':'.join(map(str, key))}:invalid")
        member = memberships[membership_key]
        if (refs.get("membership") != member["source_ref"]
                or refs.get("membership_sha256") != member["source_sha256"]):
            _fail("row_membership_provenance_mismatch", ":".join(map(str, key)))
        declared_hash = _hash(row["row_sha256"], f"rows[{index}].row_sha256")
        hashed = {k: v for k, v in row.items() if k != "row_sha256"}
        if sha256_json(hashed) != declared_hash:
            _fail("row_hash_mismatch", ":".join(map(str, key)))
        row_count += 1
        if slots is not None:
            slots.add(key)
        if slot_rows is not None:
            slot_rows[key] = row
        counts[(split, horizon, state)] += 1

    expected_count = len(memberships) * len(horizons)
    candidate_count = len(frozen["candidate_security_sessions"]) * len(horizons)
    excluded_count = len(frozen["excluded_security_sessions"]) * len(horizons)
    if candidate_count != expected_count + excluded_count:
        _fail("candidate_denominator_not_conserved")
    if row_count != expected_count:
        _fail("denominator_count_mismatch", f"expected={expected_count};actual={row_count}")
    if slots is not None:
        missing_slots: list[tuple[str, str, int]] = []
        for security, session in memberships:
            for horizon in frozen["horizons_sessions"]:
                key = (security, session, horizon)
                if key not in slots and len(missing_slots) < 5:
                    missing_slots.append(key)
        if missing_slots:
            _fail("denominator_slots_missing", str(missing_slots))
    result_counts = {
        split: {
            str(horizon): {state: counts[(split, horizon, state)] for state in STATES}
            for horizon in frozen["horizons_sessions"]
        }
        for split in SPLITS
    }
    excluded_by_reason = Counter(item["reason_code"] for item in frozen["excluded_security_sessions"])
    if slot_rows is not None:
        rows_digest = sha256_json([slot_rows[key] for key in sorted(slot_rows)])
    else:
        digest.update(b"]")
        rows_digest = digest.hexdigest()
    return {"candidate_security_session_horizons": candidate_count,
            "requested": expected_count, "rows": row_count,
            "excluded_security_session_horizons": excluded_count,
            "excluded_by_reason_horizon": {
                reason: count * len(horizons) for reason, count in sorted(excluded_by_reason.items())
            },
            "denominator_conserved": candidate_count == row_count + excluded_count,
            "by_split_horizon_state": result_counts,
            "rows_sha256": rows_digest}


def validate_rows_jsonl(manifest: Mapping[str, Any], lines: Iterable[str]) -> dict[str, Any]:
    """Stream canonical JSONL rows through :func:`validate_rows`.

    Large input files should be opened as text streams and passed directly.
    Rows must be strictly ordered by ``(security_id, prediction_session,
    horizon_sessions)`` so the validator can produce the canonical digest and
    detect duplicates by comparing adjacent keys. This avoids a second
    per-row slot set; auxiliary row-index memory is O(1), excluding the
    manifest and its membership index, which remain O(number of requested
    slots). File-like inputs are read with a per-line character bound; other
    iterables are rejected before JSON decoding if a supplied line is too long.
    """
    import json

    def bounded_lines() -> Iterable[str]:
        readline = getattr(lines, "readline", None)
        if callable(readline):
            line_number = 0
            while True:
                line = readline(MAX_JSONL_ROW_CHARS + 1)
                if line == "":
                    return
                line_number += 1
                if not isinstance(line, str):
                    _fail("jsonl_line_not_text", str(line_number))
                if len(line) > MAX_JSONL_ROW_CHARS:
                    _fail("jsonl_row_too_large", str(line_number))
                yield line
        else:
            for line_number, line in enumerate(lines, start=1):
                if not isinstance(line, str):
                    _fail("jsonl_line_not_text", str(line_number))
                if len(line) > MAX_JSONL_ROW_CHARS:
                    _fail("jsonl_row_too_large", str(line_number))
                yield line

    def decoded() -> Iterable[Mapping[str, Any]]:
        for line_number, line in enumerate(bounded_lines(), start=1):
            if not line.strip():
                continue

            def object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
                value: dict[str, Any] = {}
                for key, item in pairs:
                    if key in value:
                        _fail("jsonl_duplicate_json_key",
                              f"line={line_number};key={key}")
                    value[key] = item
                return value

            try:
                value = json.loads(
                    line,
                    object_pairs_hook=object_pairs,
                    parse_constant=lambda token: _fail(
                        "jsonl_non_finite_json_number",
                        f"line={line_number};value={token}",
                    ),
                )
            except ForecastContractError:
                raise
            except (TypeError, ValueError) as exc:
                raise ForecastContractError("jsonl_row_invalid", str(line_number)) from exc
            if not isinstance(value, Mapping):
                _fail("row_not_object", str(line_number))
            yield value

    return validate_rows(manifest, decoded())


def validate_confirmation_label_join(manifest: Mapping[str, Any], receipt: Mapping[str, Any]) -> None:
    """Require a frozen model and prediction artifact before confirmation labels join.

    This receipt gate makes the final evaluation join auditable. It does not
    inspect model code, so runner-level isolation remains a separate acceptance
    requirement.
    """
    frozen = validate_manifest(manifest)
    if not isinstance(receipt, Mapping):
        _fail("confirmation_receipt_invalid")
    required = {
        "run_id", "model_config_sha256", "predictions_sha256",
        "model_config_frozen_at", "predictions_frozen_at", "labels_joined_at",
    }
    if set(receipt) != required:
        _fail("confirmation_receipt_fields_mismatch")
    if receipt["run_id"] != frozen["run_id"]:
        _fail("confirmation_run_id_mismatch")
    if _hash(receipt["model_config_sha256"], "model_config_sha256") != frozen["model_config_sha256"]:
        _fail("confirmation_model_config_mismatch")
    _hash(receipt["predictions_sha256"], "predictions_sha256")
    config_frozen = _timestamp(receipt["model_config_frozen_at"], "model_config_frozen_at")
    predictions_frozen = _timestamp(receipt["predictions_frozen_at"], "predictions_frozen_at")
    labels_joined = _timestamp(receipt["labels_joined_at"], "labels_joined_at")
    if predictions_frozen < config_frozen:
        _fail("predictions_frozen_before_model_config")
    if labels_joined < predictions_frozen:
        _fail("confirmation_labels_joined_before_predictions_frozen")
    if labels_joined > _timestamp(frozen["dataset_as_of"], "dataset_as_of"):
        _fail("confirmation_labels_joined_after_dataset_as_of")
