"""Offline cross-sectional diagnostics for the frozen daily P0 factors.

This module only consumes the already registered factor values in frozen
records.  It does not calculate factors, load files, access a data provider, or
mutate its inputs.  Call :func:`diagnose_factors` with a validated manifest and
the JSONL records parsed by the caller.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter, defaultdict
from typing import Any, Iterable

from analysis.factors.registry import DAILY_FACTOR_REGISTRY, DAILY_FACTOR_VERSION


DIAGNOSTICS_SCHEMA_VERSION = "lumo-p0-factor-diagnostics-v1"
MANIFEST_SCHEMA_VERSION = "daily-forecast-research-v1"
FACTOR_KEYS = tuple(DAILY_FACTOR_REGISTRY)
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ALLOWED_DATASET_KINDS = {"development", "validation", "confirmation"}
_ALLOWED_LABEL_STATES = {"pending", "mature", "unavailable", "missing", "ambiguous", "unknown"}
_ALLOWED_TARGET_RESOLUTIONS = {"confirmed", "unconfirmed"}
_ALLOWED_HORIZONS = {1, 2, 3}


class FactorDiagnosticsError(ValueError):
    """Input contract error with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"factor_diagnostics:{code}: {message}")


def _fail(code: str, message: str) -> None:
    raise FactorDiagnosticsError(code, message)


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail("invalid_contract", f"{field} must be a non-empty string")
    return value.strip()


def _iso_date(value: Any, field: str) -> str:
    if not isinstance(value, str):
        _fail("invalid_date", f"{field} must be an ISO date")
    text = value.strip()
    try:
        parsed = dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        _fail("invalid_date", f"{field} must be an ISO date")
    if parsed.isoformat() != text:
        _fail("invalid_date", f"{field} must be an ISO date")
    return text


def _reference(value: Any, field: str) -> Any:
    """Require a non-empty ref while retaining its JSON-compatible value."""
    def validate_json(item: Any, path: str) -> None:
        if item is None or isinstance(item, (str, bool, int)):
            return
        if isinstance(item, float):
            if not math.isfinite(item):
                _fail("invalid_number", f"{path} must contain only finite numbers")
            return
        if isinstance(item, list):
            for index, child in enumerate(item):
                validate_json(child, f"{path}[{index}]")
            return
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    _fail("invalid_contract", f"{path} object keys must be strings")
                validate_json(child, f"{path}.{key}")
            return
        _fail("invalid_contract", f"{path} contains a non-JSON value")

    if value is None or value == "":
        _fail("invalid_contract", f"{field} is required")
    if isinstance(value, (dict, list)) and not value:
        _fail("invalid_contract", f"{field} is required")
    validate_json(value, field)
    return value


def _number(value: Any, field: str, *, nullable: bool) -> float | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail("invalid_number", f"{field} must be a finite number or null")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        _fail("invalid_number", f"{field} must be a finite number or null")
    if not math.isfinite(result):
        _fail("invalid_number", f"{field} must be a finite number or null")
    return result


def _horizon(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in _ALLOWED_HORIZONS:
        _fail("invalid_horizon", f"{field} must be one of 1, 2, 3")
    return value


def _slot_key(row: dict[str, Any], prefix: str) -> tuple[str, str, str, str, int]:
    code = _required_text(row.get("code"), f"{prefix}.code")
    exchange = _required_text(row.get("exchange"), f"{prefix}.exchange")
    anchor = _iso_date(row.get("anchor_date"), f"{prefix}.anchor_date")
    target = _iso_date(row.get("target_date"), f"{prefix}.target_date")
    horizon = _horizon(row.get("horizon_sessions"), f"{prefix}.horizon_sessions")
    if target <= anchor:
        _fail("invalid_slot_date", f"{prefix} target_date must be later than anchor_date")
    return code, exchange, anchor, target, horizon


def _parse_as_of(value: Any, field: str) -> str:
    """Validate an ISO date or timestamp without changing its frozen spelling."""
    if not isinstance(value, str) or not value.strip():
        _fail("invalid_contract", f"{field} must be a non-empty ISO date or timestamp")
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        _iso_date(text, field)
        return text
    try:
        dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        _fail("invalid_contract", f"{field} must be a non-empty ISO date or timestamp")
    return text


def _as_of_date(value: Any, field: str) -> dt.date:
    text = _parse_as_of(value, field)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return dt.date.fromisoformat(text)
    parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        _fail("invalid_contract", f"{field} datetime must include a timezone")
    return parsed.date()


def _validate_manifest(manifest: Any) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, str]]]:
    if not isinstance(manifest, dict):
        _fail("invalid_contract", "manifest must be an object")
    schema_version = _required_text(manifest.get("schema_version"), "manifest.schema_version")
    if schema_version != MANIFEST_SCHEMA_VERSION:
        _fail("wrong_schema_version", "manifest.schema_version is unsupported")
    experiment_id = _required_text(manifest.get("experiment_id"), "manifest.experiment_id")
    dataset_kind = _required_text(manifest.get("dataset_kind"), "manifest.dataset_kind")
    if dataset_kind not in _ALLOWED_DATASET_KINDS:
        _fail("invalid_contract", "manifest.dataset_kind must be development, validation, or confirmation")
    input_sha256 = _required_text(manifest.get("input_sha256"), "manifest.input_sha256")
    if not _HASH_RE.fullmatch(input_sha256):
        _fail("invalid_hash", "manifest.input_sha256 must be a 64-character SHA-256")
    factor_version = _required_text(manifest.get("factor_version"), "manifest.factor_version")
    if factor_version != DAILY_FACTOR_VERSION:
        _fail("wrong_factor_version", "manifest.factor_version does not match the frozen P0 registry")

    raw_refs = manifest.get("universe_refs")
    if not isinstance(raw_refs, list):
        _fail("invalid_contract", "manifest.universe_refs must be a list")
    if not raw_refs:
        _fail("empty_universe_refs", "manifest.universe_refs must not be empty")
    universe_by_date: dict[str, dict[str, str]] = {}
    for index, raw in enumerate(raw_refs):
        prefix = f"manifest.universe_refs[{index}]"
        if not isinstance(raw, dict):
            _fail("invalid_contract", f"{prefix} must be an object")
        anchor = _iso_date(raw.get("anchor_date"), f"{prefix}.anchor_date")
        universe_as_of = _parse_as_of(raw.get("universe_as_of"), f"{prefix}.universe_as_of")
        if _as_of_date(universe_as_of, f"{prefix}.universe_as_of") > dt.date.fromisoformat(anchor):
            _fail("universe_as_of_after_anchor", f"{prefix}.universe_as_of is later than anchor_date")
        ref = {
            "universe_id": _required_text(raw.get("universe_id"), f"{prefix}.universe_id"),
            "universe_as_of": universe_as_of,
            "universe_hash": _required_text(raw.get("universe_hash"), f"{prefix}.universe_hash").lower(),
        }
        if not _HASH_RE.fullmatch(ref["universe_hash"]):
            _fail("invalid_hash", f"{prefix}.universe_hash must be a 64-character SHA-256")
        if anchor in universe_by_date:
            _fail("duplicate_universe_ref", f"duplicate universe ref for anchor_date {anchor}")
        universe_by_date[anchor] = ref

    raw_slots = manifest.get("requested_slots")
    if not isinstance(raw_slots, list):
        _fail("invalid_contract", "manifest.requested_slots must be a list")
    if not raw_slots:
        _fail("empty_requested_slots", "manifest.requested_slots must not be empty")
    slots: list[dict[str, Any]] = []
    seen_slots: set[tuple[str, str, str, str, int]] = set()
    seen_security_horizon: set[tuple[str, str, str, int]] = set()
    for index, raw in enumerate(raw_slots):
        prefix = f"manifest.requested_slots[{index}]"
        if not isinstance(raw, dict):
            _fail("invalid_contract", f"{prefix} must be an object")
        key = _slot_key(raw, prefix)
        if key in seen_slots:
            _fail("duplicate_slot", f"duplicate requested slot {key}")
        # A security cannot occupy two slots for the same anchor/horizon with
        # different target dates; that would double-count it in one cross-section.
        security_horizon = (key[0], key[1], key[2], key[4])
        if security_horizon in seen_security_horizon:
            _fail("duplicate_slot", f"duplicate security/anchor/horizon slot {security_horizon}")
        if key[2] not in universe_by_date:
            _fail("missing_universe_ref", f"no universe ref for anchor_date {key[2]}")
        seen_slots.add(key)
        seen_security_horizon.add(security_horizon)
        slots.append({
            "key": key,
            "code": key[0], "exchange": key[1], "anchor_date": key[2],
            "target_date": key[3], "horizon_sessions": key[4],
            "universe": universe_by_date[key[2]],
        })
    slots.sort(key=lambda item: (item["anchor_date"], item["horizon_sessions"], item["code"], item["exchange"], item["target_date"]))

    normalized = {
        "schema_version": schema_version,
        "experiment_id": experiment_id,
        "dataset_kind": dataset_kind,
        "input_sha256": input_sha256.lower(),
        "factor_version": factor_version,
    }
    return normalized, slots, universe_by_date


def _validate_records(
    records: Any,
    slots: list[dict[str, Any]],
    universe_by_date: dict[str, dict[str, str]],
) -> dict[tuple[str, str, str, str, int], dict[str, Any]]:
    if not isinstance(records, list):
        _fail("invalid_contract", "records must be a list of objects")
    requested = {slot["key"]: slot for slot in slots}
    by_key: dict[tuple[str, str, str, str, int], dict[str, Any]] = {}
    for index, raw in enumerate(records):
        prefix = f"records[{index}]"
        if not isinstance(raw, dict):
            _fail("invalid_contract", f"{prefix} must be an object")
        key = _slot_key(raw, prefix)
        if key not in requested:
            _fail("unknown_slot", f"{prefix} does not match a requested slot")
        if key in by_key:
            _fail("duplicate_slot", f"duplicate record slot {key}")
        if raw.get("factor_version") != DAILY_FACTOR_VERSION:
            _fail("wrong_factor_version", f"{prefix}.factor_version does not match the frozen P0 registry")
        expected_universe = universe_by_date[key[2]]
        actual_universe = {
            "universe_id": raw.get("universe_id"),
            "universe_as_of": raw.get("universe_as_of"),
            "universe_hash": str(raw.get("universe_hash") or "").lower(),
        }
        if actual_universe != expected_universe:
            _fail("universe_ref_mismatch", f"{prefix} does not match its anchor-date universe ref")
        _reference(raw.get("input_ref"), f"{prefix}.input_ref")
        _reference(raw.get("forecast_ref"), f"{prefix}.forecast_ref")
        _parse_as_of(raw.get("input_as_of"), f"{prefix}.input_as_of")
        label_state = _required_text(raw.get("label_state"), f"{prefix}.label_state")
        target_resolution = _required_text(raw.get("target_resolution"), f"{prefix}.target_resolution")
        if label_state not in _ALLOWED_LABEL_STATES:
            _fail("invalid_label_state", f"{prefix}.label_state is unsupported")
        if target_resolution not in _ALLOWED_TARGET_RESOLUTIONS:
            _fail("invalid_target_resolution", f"{prefix}.target_resolution is unsupported")
        if _as_of_date(raw.get("input_as_of"), f"{prefix}.input_as_of") > dt.date.fromisoformat(key[2]):
            _fail("input_as_of_after_anchor", f"{prefix}.input_as_of is later than anchor_date")
        for nullable_field in ("actual_return", "b1_point_return", "anchor_price", "factor_values"):
            if nullable_field not in raw:
                _fail("invalid_contract", f"{prefix}.{nullable_field} is required (nullable)")
        actual_return = _number(raw.get("actual_return"), f"{prefix}.actual_return", nullable=True)
        b1_point_return = _number(raw.get("b1_point_return"), f"{prefix}.b1_point_return", nullable=True)
        anchor_price = _number(raw.get("anchor_price"), f"{prefix}.anchor_price", nullable=True)
        if anchor_price is not None and anchor_price <= 0:
            _fail("invalid_number", f"{prefix}.anchor_price must be positive or null")

        raw_factors = raw.get("factor_values")
        if raw_factors is None:
            factor_values: dict[str, float | None] = {name: None for name in FACTOR_KEYS}
        elif isinstance(raw_factors, dict):
            if any(not isinstance(name, str) for name in raw_factors):
                _fail("invalid_contract", f"{prefix}.factor_values keys must be strings")
            unknown = sorted(set(raw_factors) - set(FACTOR_KEYS))
            if unknown:
                _fail("unknown_factor", f"{prefix}.factor_values contains unknown factor keys")
            missing = sorted(set(FACTOR_KEYS) - set(raw_factors))
            if missing:
                _fail("invalid_contract", f"{prefix}.factor_values must include all six registered keys or be null")
            factor_values = {
                name: _number(raw_factors[name], f"{prefix}.factor_values.{name}", nullable=True)
                for name in FACTOR_KEYS
            }
        else:
            _fail("invalid_contract", f"{prefix}.factor_values must be an object or null")

        by_key[key] = {
            "key": key,
            "code": key[0], "exchange": key[1], "anchor_date": key[2],
            "target_date": key[3], "horizon_sessions": key[4],
            "label_state": label_state,
            "target_resolution": target_resolution,
            "actual_return": actual_return,
            "b1_point_return": b1_point_return,
            "anchor_price": anchor_price,
            "factor_values": factor_values,
            "universe": expected_universe,
        }
    return by_key


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mean_x = math.fsum(xs) / n
    mean_y = math.fsum(ys) / n
    dx = [x - mean_x for x in xs]
    dy = [y - mean_y for y in ys]
    ss_x = math.fsum(value * value for value in dx)
    ss_y = math.fsum(value * value for value in dy)
    if ss_x <= 0.0 or ss_y <= 0.0:
        return None
    covariance = math.fsum(x * y for x, y in zip(dx, dy))
    result = covariance / math.sqrt(ss_x * ss_y)
    return max(-1.0, min(1.0, result))


def _average_ranks(values: list[float]) -> list[float]:
    ordered = sorted(range(len(values)), key=lambda index: (values[index], index))
    ranks = [0.0] * len(values)
    start = 0
    while start < len(ordered):
        end = start + 1
        while end < len(ordered) and values[ordered[end]] == values[ordered[start]]:
            end += 1
        # One-based average rank for tied values.
        average = ((start + 1) + end) / 2.0
        for position in range(start, end):
            ranks[ordered[position]] = average
        start = end
    return ranks


def _mean(values: Iterable[float]) -> float | None:
    items = list(values)
    if not items:
        return None
    return math.fsum(items) / len(items)


def _unavailable_group(
    *, anchor_date: str, horizon: int, factor_key: str, universe: dict[str, str],
    requested_n: int, factor_available_n: int, mature_confirmed_n: int,
    paired_n: int, reason_codes: list[str],
) -> dict[str, Any]:
    return {
        "anchor_date": anchor_date,
        "horizon_sessions": horizon,
        "factor_key": factor_key,
        "tie_break": "factor ascending, then code and exchange ascending",
        "factor_version": DAILY_FACTOR_VERSION,
        "universe_id": universe["universe_id"],
        "universe_as_of": universe["universe_as_of"],
        "universe_hash": universe["universe_hash"],
        "status": "unavailable",
        "reason_codes": sorted(set(reason_codes)),
        "requested_slots": requested_n,
        "factor_available_n": factor_available_n,
        "mature_confirmed_n": mature_confirmed_n,
        "paired_n": paired_n,
        "coverage": (paired_n / requested_n) if requested_n else 0.0,
        "ic_status": "unavailable",
        "ic_reason_codes": sorted(set(reason_codes)),
        "ic_n": 0,
        "pearson_ic": None,
        "spearman_rank_ic": None,
        "bottom_group_n": 0,
        "bottom_group_return": None,
        "top_group_n": 0,
        "top_group_return": None,
        "top_bottom_spread": None,
        "top_turnover": {"status": "unavailable", "reason_code": "current_group_unavailable", "prior_group_n": 0, "intersection_n": 0, "one_way_turnover": None},
        "bottom_turnover": {"status": "unavailable", "reason_code": "current_group_unavailable", "prior_group_n": 0, "intersection_n": 0, "one_way_turnover": None},
    }


def _build_group(
    anchor_date: str,
    horizon: int,
    factor_key: str,
    requested_slots: list[dict[str, Any]],
    record_map: dict[tuple[str, str, str, str, int], dict[str, Any]],
) -> tuple[
    dict[str, Any], set[tuple[str, str]] | None,
    set[tuple[str, str]] | None, set[tuple[str, str]] | None,
]:
    universe = requested_slots[0]["universe"]
    requested_n = len(requested_slots)
    factor_available_n = 0
    mature_confirmed_n = 0
    pairs: list[dict[str, Any]] = []
    reason_codes: list[str] = []
    for slot in requested_slots:
        row = record_map.get(slot["key"])
        if row is None:
            reason_codes.append("record_missing")
            continue
        factor_value = row["factor_values"][factor_key]
        if factor_value is not None:
            factor_available_n += 1
        label_ok = (
            row["label_state"] == "mature"
            and row["target_resolution"] == "confirmed"
            and row["actual_return"] is not None
        )
        if label_ok:
            mature_confirmed_n += 1
        if factor_value is not None and label_ok:
            pairs.append({
                "identity": (row["code"], row["exchange"]),
                "factor": factor_value,
                "actual_return": row["actual_return"],
            })
        else:
            if factor_value is None:
                reason_codes.append("factor_value_missing")
            if row["label_state"] != "mature":
                reason_codes.append(f"label_state_{row['label_state']}")
            if row["target_resolution"] != "confirmed":
                reason_codes.append(f"target_resolution_{row['target_resolution']}")
            if row["actual_return"] is None:
                reason_codes.append("actual_return_missing")

    paired_n = len(pairs)
    coverage = paired_n / requested_n if requested_n else 0.0
    # Use the entire requested frozen cross-section. Partial-case filtering can
    # change the universe and create survivorship/availability selection.
    if not requested_n:
        reason_codes.append("cross_section_empty")
    if paired_n != requested_n:
        if paired_n < 2:
            reason_codes.append("cross_section_insufficient")
        group = _unavailable_group(
            anchor_date=anchor_date, horizon=horizon, factor_key=factor_key,
            universe=universe, requested_n=requested_n,
            factor_available_n=factor_available_n,
            mature_confirmed_n=mature_confirmed_n,
            paired_n=paired_n, reason_codes=reason_codes,
        )
        return group, None, None, None

    factors = [item["factor"] for item in pairs]
    returns = [item["actual_return"] for item in pairs]
    if len(pairs) < 2:
        reason_codes.append("cross_section_insufficient")
    if len(set(factors)) < 2:
        reason_codes.append("factor_constant")
    if reason_codes:
        group = _unavailable_group(
            anchor_date=anchor_date, horizon=horizon, factor_key=factor_key,
            universe=universe, requested_n=requested_n,
            factor_available_n=factor_available_n,
            mature_confirmed_n=mature_confirmed_n,
            paired_n=paired_n, reason_codes=reason_codes,
        )
        return group, None, None, None

    pearson_ic = _pearson(factors, returns)
    rank_ic = _pearson(_average_ranks(factors), _average_ranks(returns))
    ic_reasons = []
    if pearson_ic is None:
        ic_reasons.append("pearson_ic_unavailable")
    if rank_ic is None:
        ic_reasons.append("rank_ic_unavailable")
    if len(set(returns)) < 2:
        ic_reasons.append("returns_constant")

    ranked = sorted(
        pairs,
        key=lambda item: (item["factor"], item["identity"][0], item["identity"][1]),
    )
    if len(ranked) < 5:
        group = _unavailable_group(
            anchor_date=anchor_date, horizon=horizon, factor_key=factor_key,
            universe=universe, requested_n=requested_n,
            factor_available_n=factor_available_n,
            mature_confirmed_n=mature_confirmed_n,
            paired_n=paired_n, reason_codes=["quintile_groups_incomplete"],
        )
        return group, None, None, None
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(5)]
    for index, item in enumerate(ranked):
        bucket_index = min(4, index * 5 // len(ranked))
        buckets[bucket_index].append(item)
    if any(not bucket for bucket in buckets):
        group = _unavailable_group(
            anchor_date=anchor_date, horizon=horizon, factor_key=factor_key,
            universe=universe, requested_n=requested_n,
            factor_available_n=factor_available_n,
            mature_confirmed_n=mature_confirmed_n,
            paired_n=paired_n, reason_codes=["quintile_groups_incomplete"],
        )
        return group, None, None, None

    bottom = buckets[0]
    top = buckets[-1]
    bottom_return = _mean(item["actual_return"] for item in bottom)
    top_return = _mean(item["actual_return"] for item in top)
    if bottom_return is None or top_return is None:
        group = _unavailable_group(
            anchor_date=anchor_date, horizon=horizon, factor_key=factor_key,
            universe=universe, requested_n=requested_n,
            factor_available_n=factor_available_n,
            mature_confirmed_n=mature_confirmed_n,
            paired_n=paired_n, reason_codes=["quintile_groups_incomplete"],
        )
        return group, None, None, None

    result = {
        "anchor_date": anchor_date,
        "horizon_sessions": horizon,
        "factor_key": factor_key,
        "factor_version": DAILY_FACTOR_VERSION,
        "universe_id": universe["universe_id"],
        "universe_as_of": universe["universe_as_of"],
        "universe_hash": universe["universe_hash"],
        "status": "available",
        "reason_codes": [],
        "requested_slots": requested_n,
        "factor_available_n": factor_available_n,
        "mature_confirmed_n": mature_confirmed_n,
        "paired_n": paired_n,
        "coverage": coverage,
        "ic_status": "available" if pearson_ic is not None and rank_ic is not None else "unavailable",
        "ic_reason_codes": sorted(set(ic_reasons)),
        "ic_n": paired_n,
        "pearson_ic": pearson_ic,
        "spearman_rank_ic": rank_ic,
        "bottom_group_n": len(bottom),
        "bottom_group_return": bottom_return,
        "top_group_n": len(top),
        "top_group_return": top_return,
        "top_bottom_spread": top_return - bottom_return,
        "top_turnover": {"status": "unavailable", "reason_code": "no_adjacent_date", "prior_group_n": 0, "intersection_n": 0, "one_way_turnover": None},
        "bottom_turnover": {"status": "unavailable", "reason_code": "no_adjacent_date", "prior_group_n": 0, "intersection_n": 0, "one_way_turnover": None},
    }
    return (
        result,
        {item["identity"] for item in top},
        {item["identity"] for item in bottom},
        {item["identity"] for item in ranked},
    )


def _apply_turnover(
    groups: list[dict[str, Any]],
    memberships: dict[
        tuple[str, int, str],
        tuple[
            set[tuple[str, str]] | None,
            set[tuple[str, str]] | None,
            set[tuple[str, str]] | None,
        ],
    ],
    requested_anchor_dates: list[str],
) -> None:
    ordered_keys = sorted({(group["horizon_sessions"], group["factor_key"]) for group in groups})
    by_key = {(group["anchor_date"], group["horizon_sessions"], group["factor_key"]): group for group in groups}
    for horizon, factor_key in ordered_keys:
        previous_date: str | None = None
        for date in requested_anchor_dates:
            key = (date, horizon, factor_key)
            current = by_key.get(key)
            if current is None:
                # This anchor was explicitly requested in the manifest, but
                # has no cross-section for this horizon. Do not bridge over it.
                previous_date = date
                continue
            current_top, current_bottom, current_members = memberships.get(key, (None, None, None))
            if previous_date is None:
                previous_date = date
                continue
            previous_key = (previous_date, horizon, factor_key)
            previous = by_key.get(previous_key)
            previous_top, previous_bottom, previous_members = memberships.get(previous_key, (None, None, None))
            if current_top is None or current_bottom is None or current_members is None:
                reason = "current_group_unavailable"
            elif previous is None:
                reason = "adjacent_requested_date_group_missing"
            elif previous_top is None or previous_bottom is None or previous_members is None:
                reason = "adjacent_group_unavailable"
            elif current["universe_hash"] != previous["universe_hash"]:
                reason = "universe_membership_hash_changed"
            elif current_members != previous_members:
                reason = "universe_member_set_mismatch"
            else:
                for label, current_set, previous_set in (
                    ("top_turnover", current_top, previous_top),
                    ("bottom_turnover", current_bottom, previous_bottom),
                ):
                    prior_n = len(previous_set)
                    intersection_n = len(current_set.intersection(previous_set))
                    if prior_n == 0:
                        current[label] = {
                            "status": "unavailable", "reason_code": "prior_group_empty",
                            "prior_group_n": 0, "intersection_n": 0, "one_way_turnover": None,
                        }
                    else:
                        current[label] = {
                            "status": "available", "reason_code": None,
                            "prior_group_n": prior_n, "intersection_n": intersection_n,
                            "one_way_turnover": 1.0 - intersection_n / prior_n,
                        }
                previous_date = date
                continue
            for label, previous_set in (
                ("top_turnover", previous_top),
                ("bottom_turnover", previous_bottom),
            ):
                current[label] = {
                    "status": "unavailable", "reason_code": reason,
                    "prior_group_n": len(previous_set) if previous_set is not None else 0,
                    "intersection_n": 0, "one_way_turnover": None,
                }
            previous_date = date


def _build_factor_relationships(
    slots: list[dict[str, Any]],
    record_map: dict[tuple[str, str, str, str, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Describe pairwise factor dependence without changing factor weights."""
    relationships: list[dict[str, Any]] = []
    for horizon in sorted({int(slot["horizon_sessions"]) for slot in slots}):
        horizon_slots = [slot for slot in slots if int(slot["horizon_sessions"]) == horizon]
        requested = len(horizon_slots)
        for left_index, left in enumerate(FACTOR_KEYS):
            for right in FACTOR_KEYS[left_index + 1:]:
                paired: list[tuple[float, float]] = []
                for slot in horizon_slots:
                    row = record_map.get(slot["key"])
                    factors = (row or {}).get("factor_values") if row else None
                    left_value = (factors or {}).get(left) if isinstance(factors, dict) else None
                    right_value = (factors or {}).get(right) if isinstance(factors, dict) else None
                    if left_value is None or right_value is None:
                        continue
                    paired.append((float(left_value), float(right_value)))
                xs = [item[0] for item in paired]
                ys = [item[1] for item in paired]
                correlation = _pearson(xs, ys)
                rank_correlation = _pearson(_average_ranks(xs), _average_ranks(ys))
                relationships.append({
                    "horizon_sessions": horizon,
                    "factor_a": left,
                    "factor_b": right,
                    "requested_slots": requested,
                    "paired_slots": len(paired),
                    "unknown_slots": requested - len(paired),
                    "coverage": len(paired) / requested if requested else None,
                    "pearson_correlation": correlation,
                    "spearman_rank_correlation": rank_correlation,
                    "status": "available" if correlation is not None and rank_correlation is not None else "unknown",
                    "metric_scope": "descriptive_only",
                })
    return relationships


def diagnose_factors(manifest: Any, records: Any) -> dict[str, Any]:
    """Return deterministic IC, quintile-return, coverage, and turnover results.

    The requested manifest slots define each cross-section denominator. Missing
    records, factor values, or immature/unconfirmed labels are counted and make
    that cross-section unavailable rather than silently shrinking its universe.
    Returns/portfolio spreads use decimal-return units; IC and turnover are
    dimensionless. No factors are recomputed.
    """
    normalized_manifest, slots, universe_by_date = _validate_manifest(manifest)
    record_map = _validate_records(records, slots, universe_by_date)

    slots_by_group: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for slot in slots:
        slots_by_group[(slot["anchor_date"], slot["horizon_sessions"])].append(slot)

    groups: list[dict[str, Any]] = []
    memberships: dict[
        tuple[str, int, str],
        tuple[
            set[tuple[str, str]] | None,
            set[tuple[str, str]] | None,
            set[tuple[str, str]] | None,
        ],
    ] = {}
    for (anchor_date, horizon), group_slots in sorted(slots_by_group.items()):
        for factor_key in FACTOR_KEYS:
            result, top_members, bottom_members, all_members = _build_group(
                anchor_date, horizon, factor_key, group_slots, record_map,
            )
            groups.append(result)
            memberships[(anchor_date, horizon, factor_key)] = (top_members, bottom_members, all_members)
    _apply_turnover(groups, memberships, sorted({slot["anchor_date"] for slot in slots}))

    request_counts = Counter(slot["horizon_sessions"] for slot in slots)
    record_counts = Counter(row["horizon_sessions"] for row in record_map.values())
    matured_counts: Counter[int] = Counter()
    confirmed_counts: Counter[int] = Counter()
    label_state_counts: dict[int, Counter[str]] = defaultdict(Counter)
    target_resolution_counts: dict[int, Counter[str]] = defaultdict(Counter)
    for slot in slots:
        row = record_map.get(slot["key"])
        horizon = slot["horizon_sessions"]
        if row is None:
            label_state_counts[horizon]["record_missing"] += 1
            target_resolution_counts[horizon]["record_missing"] += 1
            continue
        label_state_counts[horizon][row["label_state"]] += 1
        target_resolution_counts[horizon][row["target_resolution"]] += 1
        if row["label_state"] == "mature":
            matured_counts[horizon] += 1
        if row["target_resolution"] == "confirmed":
            confirmed_counts[horizon] += 1
    paired_counts = Counter(
        row["horizon_sessions"] for row in record_map.values()
        if row["label_state"] == "mature"
        and row["target_resolution"] == "confirmed"
        and row["actual_return"] is not None
    )
    by_horizon = []
    for horizon in sorted(_ALLOWED_HORIZONS):
        requested_n = request_counts[horizon]
        if not requested_n:
            continue
        by_horizon.append({
            "horizon_sessions": horizon,
            "requested_slots": requested_n,
            "record_rows": record_counts[horizon],
            "missing_records": requested_n - record_counts[horizon],
            "mature_labels": matured_counts[horizon],
            "unmatured_or_unknown_labels": requested_n - matured_counts[horizon],
            "label_state_counts": dict(sorted(label_state_counts[horizon].items())),
            "confirmed_targets": confirmed_counts[horizon],
            "unconfirmed_or_unknown_targets": requested_n - confirmed_counts[horizon],
            "target_resolution_counts": dict(sorted(target_resolution_counts[horizon].items())),
            "mature_confirmed_with_actual": paired_counts[horizon],
            "coverage": paired_counts[horizon] / requested_n,
        })

    return {
        "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
        "experiment_id": normalized_manifest["experiment_id"],
        "dataset_kind": normalized_manifest["dataset_kind"],
        "input_sha256": normalized_manifest["input_sha256"],
        "factor_version": normalized_manifest["factor_version"],
        "factor_keys": list(FACTOR_KEYS),
        "units": {
            "pearson_ic": "dimensionless correlation",
            "spearman_rank_ic": "dimensionless rank correlation",
            "returns_and_spread": "decimal_return",
            "coverage": "fraction_of_requested_slots",
            "one_way_turnover": "fraction",
        },
        "requested_slot_count": len(slots),
        "record_row_count": len(record_map),
        "missing_record_count": len(slots) - len(record_map),
        "label_counts_by_horizon": by_horizon,
        "factor_relationships_by_horizon": _build_factor_relationships(slots, record_map),
        "groups": groups,
        "effect_status": "not_confirmed",
        "effect_status_reason": "factor diagnostics are descriptive; independent pre-registered confirmation is required",
    }


__all__ = ["DIAGNOSTICS_SCHEMA_VERSION", "FACTOR_KEYS", "FactorDiagnosticsError", "diagnose_factors"]
