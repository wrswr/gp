#!/usr/bin/env python3
"""Offline, contract-first evaluation of frozen daily forecast snapshots.

This utility reads only caller-supplied local JSON/JSONL files. It does not
fetch data, train models, mutate input files, or alter production defaults.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shlex
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from analysis.factor_diagnostics import (
    FACTOR_KEYS as DIAGNOSTIC_FACTOR_KEYS,
    MANIFEST_SCHEMA_VERSION,
    diagnose_factors,
)
from analysis.factors.registry import DAILY_FACTOR_VERSION


SCHEMA_VERSION = MANIFEST_SCHEMA_VERSION
P0_FACTOR_VERSION = DAILY_FACTOR_VERSION
P0_FACTOR_KEYS = tuple(DIAGNOSTIC_FACTOR_KEYS)
LABEL_STATES = ("pending", "mature", "unavailable", "missing", "ambiguous", "unknown")
TARGET_RESOLUTIONS = ("confirmed", "unconfirmed")
KNOWN_600460_SOURCE_SHA256 = "e68f9515fa3104eefabe833e4d7ef383c810045bf4bdcf0b22cc18a329e57d7d"
KNOWN_600460_FROZEN_SPEC_SHA256 = "f6d3fd3e0e7cc08889f1cfc0cd30e1fd80365e09bb6d8cdf922dc6875bd50b3d"
KNOWN_600460_WINDOW_SET_SHA256 = "b75e929953fe50ac77440e95ea6f4cfa20e50fe22295dd5a81e5494878095add"
KNOWN_600460_LAST_SEEN = date(2026, 10, 26)
LAMBDA_CANDIDATES = (0.0, 0.25, 0.5, 0.75, 1.0)
DIRECTION_THRESHOLD = 0.005
SHANGHAI_TZ = timezone(timedelta(hours=8))


class ResearchContractError(ValueError):
    """An input violates the frozen research contract."""


@dataclass(frozen=True)
class SlotKey:
    code: str
    exchange: str
    anchor_date: str
    target_date: str
    horizon_sessions: int

    def as_tuple(self) -> tuple[str, str, str, str, int]:
        return (self.code, self.exchange, self.anchor_date, self.target_date, self.horizon_sessions)

    def label(self) -> str:
        return "|".join(map(str, self.as_tuple()))


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ResearchContractError("duplicate_json_object_key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> None:
    raise ResearchContractError("nonfinite_json_number")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except ResearchContractError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ResearchContractError("manifest_read_or_json_invalid") from exc


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(
                        line,
                        object_pairs_hook=_unique_object,
                        parse_constant=_reject_json_constant,
                    )
                except ResearchContractError as exc:
                    raise ResearchContractError(f"records_line_{line_number}:{exc}") from exc
                except json.JSONDecodeError as exc:
                    raise ResearchContractError(f"records_line_{line_number}:invalid_json") from exc
                if not isinstance(value, dict):
                    raise ResearchContractError(f"records_line_{line_number}:record_must_be_object")
                rows.append(value)
    except (OSError, UnicodeError) as exc:
        raise ResearchContractError("records_read_failed") from exc
    return rows


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ResearchContractError("input_file_read_failed") from exc
    return digest.hexdigest()


def _required_text(value: Any, error: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ResearchContractError(error)
    return value.strip()


def _required_ref(value: Any, error: str) -> Any:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict) and value:
        return value
    raise ResearchContractError(error)


def _strict_date(value: Any, error: str) -> str:
    if not isinstance(value, str):
        raise ResearchContractError(error)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ResearchContractError(error) from exc
    if parsed.isoformat() != value:
        raise ResearchContractError(error)
    return value


def _as_of_date(value: Any) -> date:
    if not isinstance(value, str) or not value.strip():
        raise ResearchContractError("input_as_of_invalid")
    text = value.strip()
    if len(text) == 10:
        return date.fromisoformat(_strict_date(text, "input_as_of_invalid"))
    iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso_text)
    except ValueError as exc:
        raise ResearchContractError("input_as_of_invalid") from exc
    if parsed.tzinfo is None:
        raise ResearchContractError("input_as_of_timezone_required")
    return parsed.astimezone(SHANGHAI_TZ).date()


def _as_of_datetime(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ResearchContractError("timestamp_with_timezone_required")
    text = value.strip()
    iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso_text)
    except ValueError as exc:
        raise ResearchContractError("timestamp_invalid") from exc
    if parsed.tzinfo is None:
        raise ResearchContractError("timestamp_with_timezone_required")
    return parsed


def _finite_nullable(value: Any, error: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ResearchContractError(error)
    result = float(value)
    if not math.isfinite(result):
        raise ResearchContractError(error)
    return result


def _nonempty_hash(value: Any, error: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ResearchContractError(error)
    lowered = value.lower()
    if any(char not in "0123456789abcdef" for char in lowered):
        raise ResearchContractError(error)
    return lowered


def _slot_key(value: Any, error_prefix: str) -> SlotKey:
    if not isinstance(value, dict):
        raise ResearchContractError(f"{error_prefix}:slot_must_be_object")
    code = value.get("code")
    exchange = value.get("exchange")
    if not isinstance(code, str) or len(code) != 6 or not code.isdigit():
        raise ResearchContractError(f"{error_prefix}:code_invalid")
    exchange = _required_text(exchange, f"{error_prefix}:exchange_invalid")
    anchor = _strict_date(value.get("anchor_date"), f"{error_prefix}:anchor_date_invalid")
    target = _strict_date(value.get("target_date"), f"{error_prefix}:target_date_invalid")
    if target <= anchor:
        raise ResearchContractError(f"{error_prefix}:target_not_after_anchor")
    horizon = value.get("horizon_sessions")
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon not in (1, 2, 3):
        raise ResearchContractError(f"{error_prefix}:horizon_invalid")
    return SlotKey(code, exchange, anchor, target, int(horizon))


def _validate_manifest(manifest: Any, records_sha256: str, manifest_directory: Path) -> tuple[dict[str, Any], list[SlotKey], dict[str, dict[str, str]], dict[str, Any], set[tuple[str, str, str, str, int]], dict[str, Any]]:
    if not isinstance(manifest, dict):
        raise ResearchContractError("manifest_must_be_object")
    schema_version = _required_text(manifest.get("schema_version"), "manifest_schema_version_missing")
    if schema_version != SCHEMA_VERSION:
        raise ResearchContractError("manifest_schema_version_unsupported")
    _required_text(manifest.get("experiment_id"), "manifest_experiment_id_missing")
    dataset_kind = manifest.get("dataset_kind")
    if not isinstance(dataset_kind, str) or dataset_kind not in {"development", "validation", "confirmation"}:
        raise ResearchContractError("manifest_dataset_kind_invalid")
    declared_hash = _nonempty_hash(manifest.get("input_sha256"), "manifest_input_sha256_invalid")
    if declared_hash != records_sha256:
        raise ResearchContractError("manifest_input_sha256_mismatch")
    factor_version = _required_text(manifest.get("factor_version"), "manifest_factor_version_missing")
    if factor_version != P0_FACTOR_VERSION:
        raise ResearchContractError("manifest_factor_version_unsupported")

    raw_date_blocks = manifest.get("date_blocks")
    if not isinstance(raw_date_blocks, dict) or set(raw_date_blocks) != {"development", "validation", "confirmation"}:
        raise ResearchContractError("manifest_all_split_date_blocks_required")
    normalized_blocks: dict[str, dict[str, str]] = {}
    for split_name in ("development", "validation", "confirmation"):
        raw_block = raw_date_blocks[split_name]
        if not isinstance(raw_block, dict):
            raise ResearchContractError("split_date_block_invalid")
        start_text = _strict_date(raw_block.get("start_date"), f"{split_name}_block_start_invalid")
        end_text = _strict_date(raw_block.get("end_date"), f"{split_name}_block_end_invalid")
        start_day = date.fromisoformat(start_text)
        end_day = date.fromisoformat(end_text)
        if end_day <= start_day:
            raise ResearchContractError("split_date_block_range_invalid")
        normalized_blocks[split_name] = {
            "block_id": _required_text(raw_block.get("block_id"), f"{split_name}_block_id_missing"),
            "start_date": start_text,
            "end_date": end_text,
        }
    ordered_blocks = sorted(normalized_blocks.values(), key=lambda item: item["start_date"])
    if any(left["end_date"] > right["start_date"] for left, right in zip(ordered_blocks, ordered_blocks[1:])):
        raise ResearchContractError("split_date_blocks_overlap")
    development = normalized_blocks["development"]
    validation = normalized_blocks["validation"]
    confirmation = normalized_blocks["confirmation"]
    if not (
        development["start_date"] < validation["start_date"] < confirmation["start_date"]
        and development["end_date"] <= validation["start_date"]
        and validation["end_date"] <= confirmation["start_date"]
    ):
        raise ResearchContractError("split_date_blocks_not_in_development_validation_confirmation_order")

    date_block = manifest.get("date_block")
    if not isinstance(date_block, dict):
        raise ResearchContractError("manifest_date_block_missing")
    block_id = _required_text(date_block.get("block_id"), "date_block_id_missing")
    block_start = date.fromisoformat(_strict_date(date_block.get("start_date"), "date_block_start_invalid"))
    block_end = date.fromisoformat(_strict_date(date_block.get("end_date"), "date_block_end_invalid"))
    if block_end <= block_start:
        raise ResearchContractError("date_block_range_invalid")
    expected_block = normalized_blocks[dataset_kind]
    if date_block.get("block_id") != expected_block["block_id"] or block_start.isoformat() != expected_block["start_date"] or block_end.isoformat() != expected_block["end_date"]:
        raise ResearchContractError("selected_date_block_not_in_frozen_split_schedule")
    registration = manifest.get("split_registration")
    if not isinstance(registration, dict):
        raise ResearchContractError("split_registration_missing")
    registration_payload = registration.get("payload")
    if not isinstance(registration_payload, dict):
        raise ResearchContractError("split_registration_payload_missing")
    registration_hash = _nonempty_hash(registration.get("sha256"), "split_registration_sha256_invalid")
    canonical_registration = json.dumps(
        registration_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if hashlib.sha256(canonical_registration).hexdigest() != registration_hash:
        raise ResearchContractError("split_registration_sha256_mismatch")
    canonical_blocks = json.dumps(
        normalized_blocks, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if registration_payload.get("date_blocks_sha256") != hashlib.sha256(canonical_blocks).hexdigest():
        raise ResearchContractError("split_schedule_not_bound_to_registration")
    if (
        registration_payload.get("dataset_kind") != dataset_kind
        or registration_payload.get("block_id") != block_id
        or registration_payload.get("start_date") != block_start.isoformat()
        or registration_payload.get("end_date") != block_end.isoformat()
        or registration_payload.get("anchor_assignment_rule") != "anchor_date_in_half_open_block"
        or registration_payload.get("purge_rule") != "target_date_ge_end_purge"
        or registration_payload.get("experiment_id") != manifest["experiment_id"]
        or registration_payload.get("records_sha256") != declared_hash
        or registration_payload.get("factor_version") != factor_version
    ):
        raise ResearchContractError("split_registration_does_not_match_manifest")
    metric_contract = registration_payload.get("metric_contract")
    if not isinstance(metric_contract, dict):
        raise ResearchContractError("split_registration_metric_contract_missing")
    if (
        metric_contract.get("primary_metric") != "MAE_pp"
        or metric_contract.get("horizons_sessions") != [1, 2, 3]
        or metric_contract.get("direction_threshold_return") != DIRECTION_THRESHOLD
    ):
        raise ResearchContractError("split_registration_metric_contract_mismatch")
    for field in ("minimum_meaningful_improvement_pp", "tail_degradation_tolerance_pp"):
        value = _finite_nullable(metric_contract.get(field), f"split_registration_{field}_invalid")
        if value is None or value < 0:
            raise ResearchContractError(f"split_registration_{field}_invalid")
    for field in ("minimum_effective_n", "minimum_date_blocks"):
        value = metric_contract.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ResearchContractError(f"split_registration_{field}_invalid")
    registered_at = _as_of_datetime(registration_payload.get("registered_at"))
    block_start_in_shanghai = datetime.combine(block_start, time.min, tzinfo=SHANGHAI_TZ)
    if dataset_kind in {"validation", "confirmation"} and registered_at.astimezone(SHANGHAI_TZ) >= block_start_in_shanghai:
        raise ResearchContractError("split_registration_not_pre_registered")
    if dataset_kind in {"validation", "confirmation"} and not _required_text(
        registration_payload.get("registration_id"), "split_registration_id_missing"
    ):
        raise ResearchContractError("split_registration_id_missing")

    source_sha = manifest.get("source_dataset_sha256")
    spec_sha = manifest.get("frozen_spec_sha256")
    window_sha = manifest.get("window_set_sha256")
    if source_sha is not None:
        source_sha = _nonempty_hash(source_sha, "source_dataset_sha256_invalid")
    if spec_sha is not None:
        spec_sha = _nonempty_hash(spec_sha, "frozen_spec_sha256_invalid")
    if window_sha is not None:
        window_sha = _nonempty_hash(window_sha, "window_set_sha256_invalid")
    known_600460_lineage = (
        source_sha == KNOWN_600460_SOURCE_SHA256
        or spec_sha == KNOWN_600460_FROZEN_SPEC_SHA256
        or window_sha == KNOWN_600460_WINDOW_SET_SHA256
    )
    if known_600460_lineage and dataset_kind != "development":
        raise ResearchContractError("known_600460_development_lineage_cannot_be_validation_or_confirmation")
    declared_lineage = {
        "source_dataset_sha256": source_sha,
        "frozen_spec_sha256": spec_sha,
        "window_set_sha256": window_sha,
        "p5_records_jsonl_sha256": records_sha256,
    }
    measured_lineage: dict[str, str] = {}
    lineage_paths = manifest.get("source_lineage_files")
    if lineage_paths is not None:
        if not isinstance(lineage_paths, dict) or set(lineage_paths) != {
            "source_dataset", "frozen_spec", "window_set"
        }:
            raise ResearchContractError("source_lineage_files_contract_invalid")
        expected_lineage = {
            "source_dataset": source_sha,
            "frozen_spec": spec_sha,
            "window_set": window_sha,
        }
        for name, raw_path in lineage_paths.items():
            if expected_lineage[name] is None:
                raise ResearchContractError("source_lineage_hash_missing_for_path")
            path = Path(_required_text(raw_path, f"source_lineage_{name}_path_missing")).expanduser()
            if not path.is_absolute():
                path = manifest_directory / path
            measured = _sha256_file(path.resolve())
            measured_lineage[f"{name}_sha256"] = measured
            if measured != expected_lineage[name]:
                raise ResearchContractError(f"source_lineage_{name}_sha256_mismatch")
    if dataset_kind in {"validation", "confirmation"}:
        if any(value is None for value in (source_sha, spec_sha, window_sha)):
            raise ResearchContractError("validation_confirmation_source_lineage_required")
        if set(measured_lineage) != {"source_dataset_sha256", "frozen_spec_sha256", "window_set_sha256"}:
            raise ResearchContractError("validation_confirmation_source_lineage_files_required")

    universe_refs = manifest.get("universe_refs")
    if not isinstance(universe_refs, list) or not universe_refs:
        raise ResearchContractError("manifest_universe_refs_missing")
    universes_by_anchor: dict[str, dict[str, str]] = {}
    for item in universe_refs:
        if not isinstance(item, dict):
            raise ResearchContractError("universe_ref_must_be_object")
        anchor = _strict_date(item.get("anchor_date"), "universe_anchor_date_invalid")
        as_of_value = item.get("universe_as_of")
        as_of_date = _as_of_date(as_of_value)
        as_of = str(as_of_value).strip()
        if as_of_date > date.fromisoformat(anchor):
            raise ResearchContractError("universe_as_of_after_anchor")
        universe_id = _required_text(item.get("universe_id"), "universe_id_missing")
        universe_hash = _nonempty_hash(item.get("universe_hash"), "universe_hash_invalid")
        if anchor in universes_by_anchor:
            raise ResearchContractError("duplicate_universe_anchor_date")
        universes_by_anchor[anchor] = {
            "universe_id": universe_id,
            "universe_as_of": as_of,
            "universe_hash": universe_hash,
        }

    raw_slots = manifest.get("requested_slots")
    if not isinstance(raw_slots, list) or not raw_slots:
        raise ResearchContractError("manifest_requested_slots_missing")
    slots: list[SlotKey] = []
    purged: set[tuple[str, str, str, str, int]] = set()
    seen: set[tuple[str, str, str, str, int]] = set()
    seen_security_horizon: set[tuple[str, str, str, int]] = set()
    for index, item in enumerate(raw_slots):
        key = _slot_key(item, f"requested_slot_{index}")
        if key.as_tuple() in seen:
            raise ResearchContractError("duplicate_requested_slot")
        seen.add(key.as_tuple())
        security_horizon = (key.code, key.exchange, key.anchor_date, key.horizon_sessions)
        if security_horizon in seen_security_horizon:
            raise ResearchContractError("duplicate_requested_security_anchor_horizon")
        seen_security_horizon.add(security_horizon)
        if key.anchor_date not in universes_by_anchor:
            raise ResearchContractError("requested_slot_universe_missing")
        anchor_day = date.fromisoformat(key.anchor_date)
        target_day = date.fromisoformat(key.target_date)
        if not (block_start <= anchor_day < block_end):
            raise ResearchContractError("requested_slot_anchor_outside_date_block")
        if target_day >= block_end:
            purged.add(key.as_tuple())
        if (
            dataset_kind != "development"
            and key.code == "600460"
            and key.horizon_sessions == 3
            and anchor_day <= KNOWN_600460_LAST_SEEN
        ):
            raise ResearchContractError("known_600460_seen_windows_are_development_only")
        slots.append(key)
    return manifest, slots, universes_by_anchor, {
        "block_id": block_id,
        "start_date": block_start.isoformat(),
        "end_date": block_end.isoformat(),
        "registration_sha256": registration_hash,
        "registration_id": registration_payload.get("registration_id"),
        "registered_at": registered_at.isoformat(),
        "all_split_blocks": normalized_blocks,
    }, purged, {
        "manifest_declared_source_lineage": declared_lineage,
        "measured_source_lineage_sha256": measured_lineage,
        "source_lineage_verification_status": (
            "verified" if set(measured_lineage) == {"source_dataset_sha256", "frozen_spec_sha256", "window_set_sha256"}
            else "declared_unverified"
        ),
        "split_registration_status": "declared_unverified_no_trusted_attestation_verifier",
        "metric_contract": metric_contract,
    }


def _validate_records(
    rows: list[dict[str, Any]],
    slots: list[SlotKey],
    universes_by_anchor: dict[str, dict[str, str]],
    manifest: dict[str, Any],
) -> tuple[dict[tuple[str, str, str, str, int], dict[str, Any]], Counter[str]]:
    requested = {slot.as_tuple() for slot in slots}
    records_by_key: dict[tuple[str, str, str, str, int], dict[str, Any]] = {}
    for index, row in enumerate(rows, 1):
        key = _slot_key(row, f"record_{index}")
        tuple_key = key.as_tuple()
        if tuple_key not in requested:
            raise ResearchContractError("unknown_record_slot")
        if tuple_key in records_by_key:
            raise ResearchContractError("duplicate_record_slot")
        if row.get("factor_version") != manifest["factor_version"]:
            raise ResearchContractError("record_factor_version_mismatch")
        input_ref = _required_ref(row.get("input_ref"), "record_input_ref_missing")
        forecast_ref = _required_ref(row.get("forecast_ref"), "record_forecast_ref_missing")
        input_as_of = _as_of_date(row.get("input_as_of"))
        if input_as_of > date.fromisoformat(key.anchor_date):
            raise ResearchContractError("record_input_as_of_after_anchor")
        label_state = _required_text(row.get("label_state"), "record_label_state_invalid")
        if label_state not in LABEL_STATES:
            raise ResearchContractError("record_label_state_invalid")
        target_resolution = row.get("target_resolution")
        if target_resolution not in TARGET_RESOLUTIONS:
            raise ResearchContractError("record_target_resolution_invalid")

        universe = universes_by_anchor[key.anchor_date]
        if any(row.get(field) != value for field, value in universe.items()):
            raise ResearchContractError("record_universe_ref_mismatch")

        for field in ("actual_return", "b1_point_return", "anchor_price", "factor_values"):
            if field not in row:
                raise ResearchContractError("record_nullable_field_missing")
        actual_return = _finite_nullable(row.get("actual_return"), "record_actual_return_nonfinite_or_invalid")
        b1_return = _finite_nullable(row.get("b1_point_return"), "record_b1_return_nonfinite_or_invalid")
        anchor_price = _finite_nullable(row.get("anchor_price"), "record_anchor_price_nonfinite_or_invalid")
        if anchor_price is not None and anchor_price <= 0:
            raise ResearchContractError("record_anchor_price_not_positive")
        factor_values = row.get("factor_values")
        if factor_values is None:
            factor_values = {name: None for name in P0_FACTOR_KEYS}
        if not isinstance(factor_values, dict) or set(factor_values) != set(P0_FACTOR_KEYS):
            raise ResearchContractError("record_factor_values_contract_invalid")
        normalized_factors = {
            name: _finite_nullable(factor_values[name], "record_factor_value_nonfinite_or_invalid")
            for name in P0_FACTOR_KEYS
        }
        records_by_key[tuple_key] = {
            **row,
            "input_ref": input_ref,
            "forecast_ref": forecast_ref,
            "input_as_of": input_as_of.isoformat(),
            "label_state": label_state,
            "target_resolution": target_resolution,
            "actual_return": actual_return,
            "b1_point_return": b1_return,
            "anchor_price": anchor_price,
            "factor_values": normalized_factors,
        }

    counters = Counter()
    for slot in slots:
        row = records_by_key.get(slot.as_tuple())
        if row is None:
            counters["missing_record"] += 1
            continue
        counters[f"label_state:{row['label_state']}"] += 1
        counters[f"target_resolution:{row['target_resolution']}"] += 1
        if row["b1_point_return"] is not None:
            counters["b1_forecast_available"] += 1
        else:
            counters["b1_forecast_missing"] += 1
        if row["label_state"] == "mature" and row["target_resolution"] == "confirmed":
            if row["actual_return"] is None:
                counters["mature_confirmed_actual_missing"] += 1
            else:
                counters["mature_confirmed_actual_available"] += 1
    return records_by_key, counters


def _is_effective(
    row: dict[str, Any] | None,
    slot: SlotKey | None = None,
    purged_slots: set[tuple[str, str, str, str, int]] | None = None,
) -> bool:
    return bool(
        row
        and (slot is None or purged_slots is None or slot.as_tuple() not in purged_slots)
        and row["label_state"] == "mature"
        and row["target_resolution"] == "confirmed"
        and row["actual_return"] is not None
    )


def _percentile_linear(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _metrics(pairs: list[tuple[float, float, float | None]]) -> dict[str, Any]:
    if not pairs:
        return {
            "n": 0,
            "mae_pp": None,
            "rmse_pp": None,
            "absolute_error_p95_pp": None,
            "mae_rmb": None,
            "rmse_rmb": None,
            "direction_prediction_coverage": None,
            "directional_mature_n": 0,
            "direction_hits_n": 0,
            "direction_hit_rate": None,
        }
    absolute_errors = [abs(prediction - actual) for prediction, actual, _ in pairs]
    squared_errors = [(prediction - actual) ** 2 for prediction, actual, _ in pairs]
    rmb_errors = [abs(prediction - actual) * anchor for prediction, actual, anchor in pairs if anchor is not None]
    rmb_squared = [(abs(prediction - actual) * anchor) ** 2 for prediction, actual, anchor in pairs if anchor is not None]
    direction_predictions = [prediction for prediction, _, _ in pairs if abs(prediction) >= DIRECTION_THRESHOLD]
    direction_pairs = [
        (prediction, actual) for prediction, actual, _ in pairs
        if abs(prediction) >= DIRECTION_THRESHOLD and abs(actual) >= DIRECTION_THRESHOLD
    ]
    hits = sum((prediction > 0) == (actual > 0) for prediction, actual in direction_pairs)
    n = len(pairs)
    return {
        "n": n,
        "mae_pp": 100.0 * sum(absolute_errors) / n,
        "rmse_pp": 100.0 * math.sqrt(sum(squared_errors) / n),
        "absolute_error_p95_pp": 100.0 * float(_percentile_linear(absolute_errors, 0.95)),
        "mae_rmb": sum(rmb_errors) / len(rmb_errors) if rmb_errors else None,
        "rmse_rmb": math.sqrt(sum(rmb_squared) / len(rmb_squared)) if rmb_squared else None,
        "direction_prediction_coverage": len(direction_predictions) / n,
        "directional_mature_n": len(direction_pairs),
        "direction_hits_n": hits,
        "direction_hit_rate": hits / len(direction_pairs) if direction_pairs else None,
    }


def _factor_coverage(rows: list[dict[str, Any] | None]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key in P0_FACTOR_KEYS:
        available = sum(
            bool(row is not None and row["factor_values"].get(key) is not None)
            for row in rows
        )
        output[key] = {
            "available_slots": available,
            "missing_slots": len(rows) - available,
            "coverage": available / len(rows) if rows else None,
        }
    return output


def _c1_prediction(b1_return: float | None, lam: float) -> float | None:
    if b1_return is None or not math.isfinite(b1_return) or b1_return <= -1.0:
        return None
    try:
        value = math.expm1(lam * math.log1p(b1_return))
    except (OverflowError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _overlap_summary(slots: list[SlotKey]) -> dict[str, Any]:
    by_security: dict[tuple[str, str], list[SlotKey]] = defaultdict(list)
    for slot in slots:
        by_security[(slot.code, slot.exchange)].append(slot)
    overlapping: set[tuple[str, str, str, str, int]] = set()
    pair_count = 0
    for security_slots in by_security.values():
        ordered = sorted(security_slots, key=lambda item: (item.anchor_date, item.target_date, item.horizon_sessions))
        for index, left in enumerate(ordered):
            left_start = date.fromisoformat(left.anchor_date)
            left_end = date.fromisoformat(left.target_date)
            for right in ordered[index + 1:]:
                right_start = date.fromisoformat(right.anchor_date)
                if right_start >= left_end:
                    break
                right_end = date.fromisoformat(right.target_date)
                if max(left_start, right_start) < min(left_end, right_end):
                    pair_count += 1
                    overlapping.add(left.as_tuple())
                    overlapping.add(right.as_tuple())
    return {
        "overlap_interval_convention": "(anchor_date, target_date] calendar-date approximation; same (code, exchange) intervals only",
        "overlapping_slot_count": len(overlapping),
        "overlapping_pair_count": pair_count,
        "overlapping_slots_fraction": len(overlapping) / len(slots) if slots else None,
        "statement": "重叠窗口可能共享未来收益区间；槽位不是独立样本。该离线基准不据此作显著性或效果确认。",
    }


def _build_report(
    manifest: dict[str, Any],
    slots: list[SlotKey],
    records_by_key: dict[tuple[str, str, str, str, int], dict[str, Any]],
    counters: Counter[str],
    manifest_path: Path,
    records_path: Path,
    manifest_sha256: str,
    records_sha256: str,
    script_sha256: str,
    command: str,
    factor_diagnostics: dict[str, Any],
    date_block: dict[str, Any],
    purged_slots: set[tuple[str, str, str, str, int]],
    lineage_audit: dict[str, Any],
) -> dict[str, Any]:
    horizons: dict[str, Any] = {}
    for horizon in (1, 2, 3):
        horizon_slots = [slot for slot in slots if slot.horizon_sessions == horizon]
        rows = [records_by_key.get(slot.as_tuple()) for slot in horizon_slots]
        matured_n = sum(bool(row and row["label_state"] == "mature") for row in rows)
        confirmed_n = sum(bool(row and row["target_resolution"] == "confirmed") for row in rows)
        effective = [row for slot, row in zip(horizon_slots, rows) if _is_effective(row, slot, purged_slots)]

        b0_pairs = [(0.0, row["actual_return"], row["anchor_price"]) for row in effective]
        b1_pairs = [
            (row["b1_point_return"], row["actual_return"], row["anchor_price"])
            for row in effective if row["b1_point_return"] is not None
        ]
        b0_metrics = _metrics(b0_pairs)
        b1_metrics = _metrics(b1_pairs)
        b1_by_slot = {
            slot.as_tuple(): row["b1_point_return"]
            for slot, row in zip(horizon_slots, rows)
            if row is not None and row["b1_point_return"] is not None
        }
        b0_by_slot = {slot.as_tuple(): 0.0 for slot, row in zip(horizon_slots, rows) if _is_effective(row, slot, purged_slots)}
        actual_by_slot = {slot.as_tuple(): row for slot, row in zip(horizon_slots, rows) if _is_effective(row, slot, purged_slots)}
        b1_valid_keys = set(b1_by_slot) & set(actual_by_slot)
        b1_b0_pairs = [
            (b1_by_slot[key], 0.0, actual_by_slot[key]["actual_return"], actual_by_slot[key]["anchor_price"])
            for key in sorted(b1_valid_keys)
        ]
        paired_b1_b0 = _paired_delta(b1_b0_pairs)

        c1_results: dict[str, Any] = {}
        for lam in LAMBDA_CANDIDATES:
            candidate_by_slot: dict[tuple[str, str, str, str, int], float] = {}
            for slot in horizon_slots:
                row = records_by_key.get(slot.as_tuple())
                if row is None:
                    continue
                candidate = _c1_prediction(row["b1_point_return"], lam)
                if candidate is not None:
                    candidate_by_slot[slot.as_tuple()] = candidate
            c1_pairs = [
                (candidate_by_slot[slot.as_tuple()], row["actual_return"], row["anchor_price"])
                for slot, row in zip(horizon_slots, rows)
                if slot.as_tuple() in candidate_by_slot and _is_effective(row, slot, purged_slots)
            ]
            c1_metrics = _metrics(c1_pairs)
            common = set(candidate_by_slot) & set(b1_by_slot) & set(actual_by_slot)
            paired = [
                (candidate_by_slot[key], b1_by_slot[key], actual_by_slot[key]["actual_return"], actual_by_slot[key]["anchor_price"])
                for key in sorted(common)
            ]
            paired_vs_b0 = [
                (candidate_by_slot[key], 0.0, actual_by_slot[key]["actual_return"], actual_by_slot[key]["anchor_price"])
                for key in sorted(common)
            ]
            c1_results[f"{lam:.2f}"] = {
                "lambda": lam,
                "prediction_available_slots": len(candidate_by_slot),
                "prediction_missing_slots": len(horizon_slots) - len(candidate_by_slot),
                "metrics": c1_metrics,
                "paired_vs_B0": _paired_delta(paired_vs_b0),
                "paired_vs_B1": _paired_delta(paired),
            }

        label_counts = Counter(
            row["label_state"] if row is not None else "no_record"
            for row in rows
        )
        target_counts = Counter(
            row["target_resolution"] if row is not None else "no_record"
            for row in rows
        )
        valid_anchor_pairs = sum(bool(row and row["anchor_price"] is not None) for row in rows)
        rows_with_any_factor = sum(bool(row and any(value is not None for value in row["factor_values"].values())) for row in rows)
        horizons[str(horizon)] = {
            "requested_slot_denominator": len(horizon_slots),
            "purged_cross_boundary_count": sum(slot.as_tuple() in purged_slots for slot in horizon_slots),
            "eligible_after_purge_denominator": len(horizon_slots) - sum(slot.as_tuple() in purged_slots for slot in horizon_slots),
            "record_row_count": sum(row is not None for row in rows),
            "missing_record_count": sum(row is None for row in rows),
            "label_state_counts": {
                **{state: label_counts.get(state, 0) for state in LABEL_STATES},
                **{state: count for state, count in sorted(label_counts.items()) if state not in LABEL_STATES and state != "no_record"},
                "no_record": label_counts.get("no_record", 0),
            },
            "target_resolution_counts": {state: target_counts.get(state, 0) for state in (*TARGET_RESOLUTIONS, "no_record")},
            "mature_label_count": matured_n,
            "unmatured_or_nonmature_label_count": len(horizon_slots) - matured_n,
            "confirmed_target_count": confirmed_n,
            "unconfirmed_or_missing_target_count": len(horizon_slots) - confirmed_n,
            "effective_scoring_denominator": len(effective),
            "mature_confirmed_missing_actual_count": sum(
                bool(row and row["label_state"] == "mature" and row["target_resolution"] == "confirmed" and row["actual_return"] is None)
                for row in rows
            ),
            "prediction_available": {
                "B0_slots": len(horizon_slots),
                "B1_slots": sum(bool(row and row["b1_point_return"] is not None) for row in rows),
                "B1_missing_slots": sum(bool(row and row["b1_point_return"] is None) for row in rows) + sum(row is None for row in rows),
            },
            "anchor_price_available_slots": valid_anchor_pairs,
            "any_p0_factor_available_slots": rows_with_any_factor,
            "p0_factor_coverage": _factor_coverage(rows),
            "metrics": {
                "B0": b0_metrics,
                "B1": b1_metrics,
                "paired_B1_minus_B0": paired_b1_b0,
                "C1": c1_results,
            },
        }

    return {
        "report_schema_version": SCHEMA_VERSION,
        "experiment_id": manifest["experiment_id"],
        "dataset_kind": manifest["dataset_kind"],
        "effect_status": "not_confirmed",
        "effect_status_reason": "本工具只输出描述性基准；split登记内容只做结构与哈希自洽校验，真实性需外部审计，且本工具不计算预登记的日期块改善区间/确认门槛，不能声称效果改善或选出赢家。",
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "command": command,
        "code": {"path": "scripts/research_daily_forecast.py", "sha256": script_sha256},
        "factor_version": manifest["factor_version"],
        "input": {
            "manifest_path": str(manifest_path),
            "records_path": str(records_path),
            "manifest_file_sha256": manifest_sha256,
            "records_file_sha256": records_sha256,
            "manifest_input_sha256_verified_against_records_bytes": True,
            "input_contract_note": "manifest.input_sha256 必须等于 records JSONL 原始字节的 SHA-256。",
            "source_lineage_files": manifest.get("source_lineage_files"),
            **lineage_audit,
        },
        "requested_slot_denominator": len(slots),
        "record_row_count": len(records_by_key),
        "missing_record_count": len(slots) - len(records_by_key),
        "record_counters": dict(sorted(counters.items())),
        "date_block": date_block,
        "lineage_audit": lineage_audit,
        "purged_cross_boundary_slot_count": len(purged_slots),
        "purged_cross_boundary_slots": [list(key) for key in sorted(purged_slots)],
        "direction_threshold_return": DIRECTION_THRESHOLD,
        "return_unit": "decimal_fraction",
        "error_units": {"mae_pp": "percentage_points", "rmse_pp": "percentage_points", "absolute_error_p95_pp": "percentage_points", "mae_rmb": "RMB_per_share", "rmse_rmb": "RMB_per_share"},
        "c1_formula": "expm1(lambda * log1p(B1_return)); B1_return <= -1 or nonfinite is unavailable for every lambda",
        "c1_lambda_candidates": list(LAMBDA_CANDIDATES),
        "direction_threshold_definition": "预测和实际绝对收益均至少0.5%时判有方向；覆盖率为预测有方向数/有效成熟标签数；命中分母为预测与实际都有方向数。",
        "overlap": _overlap_summary(slots),
        "factor_diagnostics": factor_diagnostics,
        "horizons": horizons,
        "method_limitations": [
            "B0/B1/C1 仅作同期限、同标签配对的描述性比较；不自动选择赢家，不更改默认模型或阈值。",
            "每个有效样本要求 label_state=mature、target_resolution=confirmed 且 actual_return 有限。其余槽位保留在请求分母，不填零。",
            "方向命中不是收益、交易成本或策略可执行性的证明。",
            "没有计算显著性、置信区间或独立样本推断。",
            "截面因子IC/RankIC、五分位收益、覆盖与换手由冻结P0因子诊断适配器计算；本CLI不重算因子公式。",
            "date_block 为全局半开区间；anchor 必须位于块内。target_date >= end_date 的标签跨界槽位留在总分母并显式 purge，且不会进入误差评分或因子诊断。",
            "validation/confirmation 需要哈希自洽、且声明在日期块开始前登记的分割载荷；载荷来源真实性仍需外部审计，因此效果状态继续为 not_confirmed。",
            "已知 600460 三日历史窗口 lineage 只允许标记为 development；已查看样本不可用作验证或确认。",
        ],
    }


def _paired_delta(pairs: list[tuple[float, float, float, float | None]]) -> dict[str, Any]:
    if not pairs:
        return {
            "n": 0,
            "candidate_minus_reference_mae_pp": None,
            "candidate_minus_reference_rmse_pp": None,
            "candidate_mae_pp": None,
            "reference_mae_pp": None,
            "candidate_rmse_pp": None,
            "reference_rmse_pp": None,
        }
    candidate_abs = [abs(candidate - actual) for candidate, _, actual, _ in pairs]
    reference_abs = [abs(reference - actual) for _, reference, actual, _ in pairs]
    candidate_sq = [(candidate - actual) ** 2 for candidate, _, actual, _ in pairs]
    reference_sq = [(reference - actual) ** 2 for _, reference, actual, _ in pairs]
    count = len(pairs)
    candidate_mae = 100.0 * sum(candidate_abs) / count
    reference_mae = 100.0 * sum(reference_abs) / count
    candidate_rmse = 100.0 * math.sqrt(sum(candidate_sq) / count)
    reference_rmse = 100.0 * math.sqrt(sum(reference_sq) / count)
    return {
        "n": count,
        "candidate_minus_reference_mae_pp": candidate_mae - reference_mae,
        "candidate_minus_reference_rmse_pp": candidate_rmse - reference_rmse,
        "candidate_mae_pp": candidate_mae,
        "reference_mae_pp": reference_mae,
        "candidate_rmse_pp": candidate_rmse,
        "reference_rmse_pp": reference_rmse,
    }


def _markdown_report(report: dict[str, Any]) -> str:
    lines = [
        f"# Daily Forecast Research Report · {report['experiment_id']}",
        "",
        f"- Effect status: **{report['effect_status']}** — {report['effect_status_reason']}",
        f"- Dataset kind: `{report['dataset_kind']}` · factor version: `{report['factor_version']}`",
        f"- Date block: `{report['date_block']['block_id']}` [{report['date_block']['start_date']}, {report['date_block']['end_date']}) · purged cross-boundary slots: **{report['purged_cross_boundary_slot_count']}**",
        f"- Generated at (UTC): `{report['generated_at_utc']}`",
        f"- Code SHA-256: `{report['code']['sha256']}`",
        f"- Manifest SHA-256: `{report['input']['manifest_file_sha256']}`",
        f"- Records SHA-256: `{report['input']['records_file_sha256']}`",
        f"- Command: `{report['command']}`",
        f"- Requested slots: **{report['requested_slot_denominator']}** · record rows: **{report['record_row_count']}** · missing rows: **{report['missing_record_count']}**",
        "",
        "Only mature + confirmed labels with a finite actual return enter error metrics. All other requested slots remain in the denominator and are reported by state.",
        "",
        "## Per-horizon denominators and descriptive metrics",
        "",
        "| Horizon | Slots | Rows | Missing rows | Mature | Confirmed | Effective n | B1 available | B0 MAE pp | B1 MAE pp | B1−B0 paired n | B1−B0 ΔMAE pp |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for horizon in ("1", "2", "3"):
        item = report["horizons"][horizon]
        metrics = item["metrics"]
        paired = metrics["paired_B1_minus_B0"]
        lines.append(
            "| {h} | {slots} | {rows} | {missing} | {mature} | {confirmed} | {effective} | {b1} | {b0mae} | {b1mae} | {pairn} | {delta} |".format(
                h=horizon,
                slots=item["requested_slot_denominator"],
                rows=item["record_row_count"],
                missing=item["missing_record_count"],
                mature=item["mature_label_count"],
                confirmed=item["confirmed_target_count"],
                effective=item["effective_scoring_denominator"],
                b1=item["prediction_available"]["B1_slots"],
                b0mae=_fmt(metrics["B0"]["mae_pp"]),
                b1mae=_fmt(metrics["B1"]["mae_pp"]),
                pairn=paired["n"],
                delta=_fmt(paired["candidate_minus_reference_mae_pp"]),
            )
        )
    lines.extend(["", "## C1 pre-registered shrinkage candidates", ""])
    for horizon in ("1", "2", "3"):
        lines.append(f"### Horizon {horizon}")
        lines.append("")
        lines.append("| λ | Candidate available | Effective n | MAE pp | RMSE pp | P95 absolute error pp | Paired n vs B0/B1 | ΔMAE pp vs B1 |")
        lines.append("|---:|---:|---:|---:|---:|---:|---:|---:|")
        for lam, item in report["horizons"][horizon]["metrics"]["C1"].items():
            metrics = item["metrics"]
            paired = item["paired_vs_B1"]
            lines.append(
                f"| {lam} | {item['prediction_available_slots']} | {metrics['n']} | {_fmt(metrics['mae_pp'])} | {_fmt(metrics['rmse_pp'])} | {_fmt(metrics['absolute_error_p95_pp'])} | {paired['n']} | {_fmt(paired['candidate_minus_reference_mae_pp'])} |"
            )
        lines.append("")
    diagnostics = report["factor_diagnostics"]
    lines.extend(["## Frozen P0 cross-sectional factor diagnostics", ""])
    lines.append(
        f"Requested eligible slots: {diagnostics['requested_slot_count']} · record rows: {diagnostics['record_row_count']} · missing: {diagnostics['missing_record_count']} · purged before diagnostics: {diagnostics['excluded_purged_cross_boundary_slots']} · effect status: `{diagnostics['effect_status']}`."
    )
    lines.append("")
    lines.append("| Anchor | Horizon | Factor | Status / reasons | Requested | Paired | Coverage | Pearson IC | RankIC | Bottom q return | Top q return | Spread | Top turnover | Bottom turnover |")
    lines.append("|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for group in diagnostics["groups"]:
        lines.append(
            "| {anchor} | {horizon} | {factor} | {status}{reasons} | {requested} | {paired} | {coverage} | {pearson} | {rank} | {bottom} | {top} | {spread} | {top_turnover} | {bottom_turnover} |".format(
                anchor=group["anchor_date"], horizon=group["horizon_sessions"], factor=group["factor_key"],
                status=group["status"],
                reasons=(" / " + ",".join(group.get("reason_codes", []))) if group.get("reason_codes") else "",
                requested=group["requested_slots"], paired=group["paired_n"], coverage=_fmt(group["coverage"]),
                pearson=_fmt(group["pearson_ic"]), rank=_fmt(group["spearman_rank_ic"]),
                bottom=_fmt(group["bottom_group_return"]), top=_fmt(group["top_group_return"]),
                spread=_fmt(group["top_bottom_spread"]),
                top_turnover=_fmt(group["top_turnover"]["one_way_turnover"]),
                bottom_turnover=_fmt(group["bottom_turnover"]["one_way_turnover"]),
            )
        )
    lines.extend([
        "## Overlap and interpretation limits",
        "",
        f"- {report['overlap']['statement']}",
        f"- Overlap definition: `{report['overlap']['overlap_interval_convention']}`; overlapping slots: {report['overlap']['overlapping_slot_count']}/{report['requested_slot_denominator']}; overlapping pairs: {report['overlap']['overlapping_pair_count']}.",
        "- This report is descriptive only. It does not choose a winner, assert statistical significance, or confirm predictive improvement.",
        "- Direction metrics use the frozen 0.5% threshold; price errors are in RMB per share only where a positive anchor price exists.",
        "- Factor diagnostics use the separate frozen P5 adapter. Purged cross-boundary slots remain in the full denominator but are excluded from both forecast scoring and factor diagnostics.",
        "",
    ])
    return "\n".join(lines)


def _fmt(value: Any) -> str:
    return "unavailable" if value is None else f"{float(value):.6f}"


def _allowed_output_dir(value: str, repository_root: Path) -> Path:
    allowed_root = (repository_root / "lab_tmp" / "p5_research_20261027").resolve()
    output_dir = Path(value).expanduser()
    if not output_dir.is_absolute():
        output_dir = repository_root / output_dir
    output_dir = output_dir.resolve()
    try:
        output_dir.relative_to(allowed_root)
    except ValueError as exc:
        raise ResearchContractError("output_directory_outside_p5_lab") from exc
    if output_dir == allowed_root:
        raise ResearchContractError("output_directory_must_be_explicit_child")
    return output_dir


def _write_reports(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        json_path = output_dir / "research_daily_forecast.json"
        markdown_path = output_dir / "research_daily_forecast.md"
        json_text = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
        json_path.write_text(json_text, encoding="utf-8", newline="\n")
        markdown_path.write_text(_markdown_report(report), encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ResearchContractError("report_write_failed") from exc
    return json_path, markdown_path


def run(manifest_path: Path, records_path: Path, output_dir: Path, command: str) -> tuple[Path, Path]:
    if not manifest_path.is_file() or not records_path.is_file():
        raise ResearchContractError("explicit_input_file_missing")
    manifest_path = manifest_path.resolve()
    records_path = records_path.resolve()
    manifest_sha256 = _sha256_file(manifest_path)
    records_sha256 = _sha256_file(records_path)
    manifest = _read_json(manifest_path)
    manifest, slots, universes_by_anchor, date_block, purged_slots, lineage_audit = _validate_manifest(
        manifest, records_sha256, manifest_path.parent
    )
    rows = _read_jsonl(records_path)
    records_by_key, counters = _validate_records(rows, slots, universes_by_anchor, manifest)
    eligible_slots = [slot for slot in slots if slot.as_tuple() not in purged_slots]
    eligible_keys = {slot.as_tuple() for slot in eligible_slots}
    if eligible_slots:
        diagnostic_manifest = dict(manifest)
        diagnostic_manifest["requested_slots"] = [
            slot for slot in manifest["requested_slots"]
            if _slot_key(slot, "diagnostic_slot").as_tuple() in eligible_keys
        ]
        diagnostic_rows = [row for row in rows if _slot_key(row, "diagnostic_record").as_tuple() in eligible_keys]
        factor_diagnostics = diagnose_factors(diagnostic_manifest, diagnostic_rows)
    else:
        factor_diagnostics = {
            "requested_slot_count": 0,
            "record_row_count": 0,
            "missing_record_count": 0,
            "groups": [],
            "effect_status": "not_confirmed",
            "effect_status_reason": "all requested slots were purged at the date-block boundary",
        }
    factor_diagnostics["excluded_purged_cross_boundary_slots"] = len(purged_slots)
    script_path = Path(__file__).resolve()
    script_sha256 = _sha256_file(script_path)
    report = _build_report(
        manifest,
        slots,
        records_by_key,
        counters,
        manifest_path,
        records_path,
        manifest_sha256,
        records_sha256,
        script_sha256,
        command,
        factor_diagnostics,
        date_block,
        purged_slots,
        lineage_audit,
    )
    return _write_reports(report, output_dir)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="explicit local frozen manifest JSON path")
    parser.add_argument("--records", required=True, help="explicit local frozen records JSONL path")
    parser.add_argument("--out", required=True, help="explicit output directory under lab_tmp/p5_research_20261027/")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(args_list)
    repository_root = Path(__file__).resolve().parents[1]
    try:
        manifest_path = Path(args.manifest).expanduser()
        records_path = Path(args.records).expanduser()
        if not manifest_path.is_absolute():
            manifest_path = repository_root / manifest_path
        if not records_path.is_absolute():
            records_path = repository_root / records_path
        output_dir = _allowed_output_dir(args.out, repository_root)
        command = shlex.join([Path(sys.argv[0]).name, *args_list])
        json_path, markdown_path = run(manifest_path, records_path, output_dir, command)
    except ResearchContractError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    print(f"JSON: {json_path}")
    print(f"Markdown: {markdown_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
