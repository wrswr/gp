"""Offline, fail-closed input adapter for the isolated P6 Qlib research package.

This module validates a frozen batch and produces task-specific *input
contracts*. It never fetches data, installs dependencies, trains a model, or
turns a rank score into a probability. Model execution belongs to the isolated
runner.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Sequence


SCHEMA_VERSION = "p6.qlib-adapter.v1"
SUPPORTED_HORIZONS = (1, 2, 3)
TASK_DAILY_RETURN = "daily_return"
TASK_CROSS_SECTION_RANK = "cross_section_rank"
PREDICTION_ORIGIN_RETROSPECTIVE = "retrospective_reconstruction"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_BATCH_REQUIRED = (
    "schema_version",
    "batch_id",
    "provider",
    "source_ref",
    "source_hash",
    "input_hash",
    "data_as_of",
    "prediction_origin_at",
    "generated_at",
    "rows",
    "requested_dates",
    "universe_id",
    "universe_as_of",
    "universe_hash",
    "universe_members",
    "feature_version",
    "feature_hash",
    "target_definition",
    "task_type",
    "horizon",
    "training_end",
    "date_splits",
    "parameter_budget",
    "run_budget",
)
_ROW_REQUIRED = (
    "code",
    "trading_date",
    "available_at",
    "sample_origin_at",
    "label_end_date",
    "split",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "adjustment",
    "adjustment_version",
    "currency",
    "price_unit",
    "volume_unit",
    "status",
)
_QUOTE_FIELDS = ("open", "high", "low", "close", "volume")
_HASH_FIELDS = ("source_hash", "input_hash", "universe_hash", "feature_hash")
_ALLOWED_STATUSES = {"available", "missing", "suspended"}
_ALLOWED_SPLITS = ("train", "validation", "confirmation")


class BatchValidationError(ValueError):
    """Stable, machine-readable validation failure."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _json_value(value: Any) -> Any:
    """Convert supported values into deterministic JSON-safe primitives."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise BatchValidationError("NON_FINITE_VALUE")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise BatchValidationError("NON_FINITE_VALUE")
        return format(value, "f")
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise BatchValidationError("TIMEZONE_REQUIRED")
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise BatchValidationError("NON_STRING_KEY")
        return {key: _json_value(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    raise BatchValidationError("UNSUPPORTED_VALUE_TYPE", type(value).__name__)


def canonical_json(value: Any) -> str:
    """Return canonical UTF-8 JSON text for hashing frozen batch contents."""
    return json.dumps(
        _json_value(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def sha256_of(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _parse_time(value: Any, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise BatchValidationError("INVALID_TIMESTAMP", field) from exc
    else:
        raise BatchValidationError("INVALID_TIMESTAMP", field)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BatchValidationError("TIMEZONE_REQUIRED", field)
    return parsed.astimezone(timezone.utc)


def _parse_date(value: Any, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise BatchValidationError("INVALID_DATE", field) from exc
    raise BatchValidationError("INVALID_DATE", field)


def _number(value: Any, field: str, *, positive: bool = False) -> float:
    if isinstance(value, bool):
        raise BatchValidationError("INVALID_NUMERIC_FIELD", field)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise BatchValidationError("INVALID_NUMERIC_FIELD", field) from exc
    if not math.isfinite(number):
        raise BatchValidationError("NON_FINITE_VALUE", field)
    if positive and number <= 0:
        raise BatchValidationError("NON_POSITIVE_PRICE", field)
    return number


def _expect_hash(batch: Mapping[str, Any], field: str, expected: str) -> None:
    declared = batch.get(field)
    if not isinstance(declared, str) or not _SHA256_RE.fullmatch(declared):
        raise BatchValidationError("INVALID_HASH_FORMAT", field)
    if declared.lower() != expected:
        raise BatchValidationError("HASH_MISMATCH", field)


def _normalized_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    units: set[tuple[str, str, str, str, str]] = set()
    for index, raw in enumerate(rows):
        if not isinstance(raw, Mapping):
            raise BatchValidationError("INVALID_ROW", str(index))
        missing = [name for name in _ROW_REQUIRED if name not in raw and name not in _QUOTE_FIELDS]
        if missing:
            raise BatchValidationError("ROW_FIELD_MISSING", f"{index}:{','.join(missing)}")
        code = raw["code"]
        if not isinstance(code, str) or not code.strip():
            raise BatchValidationError("INVALID_SECURITY_CODE", str(index))
        code = code.strip()
        day = _parse_date(raw["trading_date"], f"rows[{index}].trading_date")
        key = (code, day.isoformat())
        # Preserve duplicate rows for slot-level rejection. The adapter must
        # reject the affected rank date without losing other requested dates.
        seen.add(key)
        status = raw["status"]
        if not isinstance(status, str) or status not in _ALLOWED_STATUSES:
            raise BatchValidationError("INVALID_ROW_STATUS", f"{index}:{status}")
        availability = _parse_time(raw["available_at"], f"rows[{index}].available_at")
        sample_origin = _parse_time(raw["sample_origin_at"], f"rows[{index}].sample_origin_at")
        label_end = _parse_date(raw["label_end_date"], f"rows[{index}].label_end_date")
        split = raw["split"]
        if split not in _ALLOWED_SPLITS:
            raise BatchValidationError("SPLIT_UNSUPPORTED", f"{index}:{split}")
        if sample_origin.date() != day:
            raise BatchValidationError("SAMPLE_ORIGIN_DATE_MISMATCH", f"{code}:{day.isoformat()}")
        if label_end < day:
            raise BatchValidationError("LABEL_END_BEFORE_SAMPLE", f"{code}:{day.isoformat()}")
        item = dict(raw)
        item["code"] = code
        item["trading_date"] = day.isoformat()
        item["available_at"] = availability
        item["sample_origin_at"] = sample_origin
        item["label_end_date"] = label_end.isoformat()
        item["split"] = split
        for field in _QUOTE_FIELDS:
            item.setdefault(field, None)
        for field in ("open", "high", "low", "close"):
            if raw.get(field) is not None:
                try:
                    item[field] = _number(raw[field], f"rows[{index}].{field}", positive=True)
                except BatchValidationError as exc:
                    item[field] = None if exc.code == "NON_FINITE_VALUE" else raw[field]
        if raw.get("volume") is not None:
            try:
                item["volume"] = _number(raw["volume"], f"rows[{index}].volume")
            except BatchValidationError as exc:
                item["volume"] = None if exc.code == "NON_FINITE_VALUE" else raw["volume"]
        if _row_market_data_valid(item):
            if item["volume"] < 0:
                item["volume"] = None
            elif item["high"] < max(item["open"], item["close"], item["low"]):
                item["high"] = None
            elif item["low"] > min(item["open"], item["close"], item["high"]):
                item["low"] = None
        for field in ("adjustment", "adjustment_version", "currency", "price_unit", "volume_unit"):
            if not isinstance(raw[field], str) or not raw[field].strip():
                raise BatchValidationError("ROW_FIELD_INVALID", f"{index}:{field}")
            item[field] = raw[field].strip()
        units.add(tuple(item[field] for field in (
            "adjustment", "adjustment_version", "currency", "price_unit", "volume_unit"
        )))
        normalized.append(item)
    normalized.sort(key=lambda row: (row["trading_date"], row["code"]))
    return normalized


def _row_market_data_valid(row: Mapping[str, Any]) -> bool:
    try:
        values = {field: _number(row.get(field), field, positive=field != "volume") for field in _QUOTE_FIELDS}
    except BatchValidationError:
        return False
    if values["volume"] < 0:
        return False
    if values["high"] < max(values["open"], values["close"], values["low"]):
        return False
    if values["low"] > min(values["open"], values["close"], values["high"]):
        return False
    return True


def _normalized_members(members: Any) -> list[str]:
    if not isinstance(members, (list, tuple)) or not members:
        raise BatchValidationError("UNIVERSE_MEMBERS_INVALID")
    result: list[str] = []
    for item in members:
        if not isinstance(item, str) or not item.strip():
            raise BatchValidationError("UNIVERSE_MEMBER_INVALID")
        result.append(item.strip())
    if len(set(result)) != len(result):
        raise BatchValidationError("UNIVERSE_MEMBER_DUPLICATE")
    return sorted(result)


def _normalized_requested_dates(raw_dates: Any) -> list[str]:
    if not isinstance(raw_dates, (list, tuple)) or not raw_dates:
        raise BatchValidationError("REQUESTED_DATES_INVALID")
    parsed = [_parse_date(value, "requested_dates").isoformat() for value in raw_dates]
    if parsed != sorted(set(parsed)):
        raise BatchValidationError("REQUESTED_DATES_INVALID", "must be unique and ascending")
    return parsed


def _validate_split_intervals(raw_splits: Any) -> dict[str, tuple[date, date]]:
    if not isinstance(raw_splits, Mapping) or set(raw_splits) != set(_ALLOWED_SPLITS):
        raise BatchValidationError("DATE_SPLITS_INVALID", "expected train/validation/confirmation")
    parsed: dict[str, tuple[date, date]] = {}
    for name in _ALLOWED_SPLITS:
        interval = raw_splits[name]
        if not isinstance(interval, Mapping) or set(interval) != {"start", "end"}:
            raise BatchValidationError("DATE_SPLIT_INTERVAL_INVALID", name)
        start = _parse_date(interval["start"], f"date_splits.{name}.start")
        end = _parse_date(interval["end"], f"date_splits.{name}.end")
        if start > end:
            raise BatchValidationError("DATE_SPLIT_INTERVAL_INVALID", name)
        parsed[name] = (start, end)
    train_end = parsed["train"][1]
    validation_start, validation_end = parsed["validation"]
    confirmation_start = parsed["confirmation"][0]
    if not (train_end < validation_start and validation_end < confirmation_start):
        raise BatchValidationError("DATE_SPLITS_OVERLAP_OR_OUT_OF_ORDER")
    return parsed


def _validate_trading_calendar(batch: Mapping[str, Any], rows: Sequence[Mapping[str, Any]],
                               task: str, horizon: Any,
                               requested_dates: Sequence[str]) -> list[str]:
    raw_calendar = batch.get("trading_calendar")
    calendar_ref = batch.get("trading_calendar_ref")
    calendar_hash = batch.get("trading_calendar_hash")
    if not isinstance(raw_calendar, (list, tuple)) or not raw_calendar:
        raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE")
    if not isinstance(calendar_ref, str) or not calendar_ref.strip():
        raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE")
    calendar: list[str] = []
    try:
        calendar = [_parse_date(day, "trading_calendar").isoformat() for day in raw_calendar]
    except BatchValidationError as exc:
        raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE") from exc
    if calendar != sorted(set(calendar)):
        raise BatchValidationError("TRADING_CALENDAR_INVALID")
    expected_hash = sha256_of(calendar)
    if not isinstance(calendar_hash, str) or not _SHA256_RE.fullmatch(calendar_hash):
        raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE")
    if calendar_hash.lower() != expected_hash:
        raise BatchValidationError("HASH_MISMATCH", "trading_calendar_hash")
    index = {day: position for position, day in enumerate(calendar)}
    for trading_day in requested_dates:
        if trading_day not in index:
            raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE", trading_day)
        if task == TASK_DAILY_RETURN and index[trading_day] + int(horizon) >= len(calendar):
            raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE", f"{trading_day}:h{horizon}")
    for row in rows:
        trading_day = row["trading_date"]
        label_end = row["label_end_date"]
        if trading_day not in index or label_end not in index:
            raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE", f"{trading_day}:{label_end}")
        if task == TASK_DAILY_RETURN:
            target_index = index[trading_day] + int(horizon)
            if target_index >= len(calendar):
                raise BatchValidationError("TRADING_CALENDAR_UNAVAILABLE", f"{trading_day}:h{horizon}")
            if calendar[target_index] != label_end:
                raise BatchValidationError("LABEL_END_DATE_MISMATCH", f"{trading_day}:h{horizon}")
    return calendar


def validate_batch(batch: Mapping[str, Any]) -> dict[str, Any]:
    """Validate hashes, point-in-time rules, rows and frozen universe.

    Returns normalized data on success. Invalid batches raise
    :class:`BatchValidationError` with a stable ``code`` suitable for audit.
    Hash rules: ``source_hash`` hashes the normalized row array;
    ``universe_hash`` hashes the sorted member array; ``input_hash`` hashes the
    entire batch except its own declaration, with rows and members normalized.
    """
    if not isinstance(batch, Mapping):
        raise BatchValidationError("BATCH_NOT_MAPPING")
    missing = [name for name in _BATCH_REQUIRED if name not in batch]
    if missing:
        raise BatchValidationError("BATCH_FIELD_MISSING", ",".join(missing))
    if batch["schema_version"] != SCHEMA_VERSION:
        raise BatchValidationError("SCHEMA_VERSION_UNSUPPORTED")
    for field in ("batch_id", "provider", "source_ref", "universe_id", "feature_version", "target_definition"):
        if not isinstance(batch[field], str) or not batch[field].strip():
            raise BatchValidationError("BATCH_FIELD_INVALID", field)
    for field in ("source_hash", "input_hash", "universe_hash", "feature_hash"):
        if not isinstance(batch[field], str) or not _SHA256_RE.fullmatch(batch[field]):
            raise BatchValidationError("INVALID_HASH_FORMAT", field)
    if not isinstance(batch["rows"], (list, tuple)):
        raise BatchValidationError("ROWS_EMPTY_OR_INVALID")

    normalized_rows = _normalized_rows(batch["rows"])
    normalized_members = _normalized_members(batch["universe_members"])
    requested_dates = _normalized_requested_dates(batch["requested_dates"])
    universe_as_of = _parse_date(batch["universe_as_of"], "universe_as_of")
    data_as_of = _parse_time(batch["data_as_of"], "data_as_of")
    prediction_origin = _parse_time(batch["prediction_origin_at"], "prediction_origin_at")
    generated_at = _parse_time(batch["generated_at"], "generated_at")
    training_end = _parse_date(batch["training_end"], "training_end")
    split_intervals = _validate_split_intervals(batch["date_splits"])
    for requested_day in requested_dates:
        day = date.fromisoformat(requested_day)
        if sum(start <= day <= end for start, end in split_intervals.values()) != 1:
            raise BatchValidationError("REQUESTED_DATE_OUTSIDE_SPLITS", requested_day)
    if data_as_of > prediction_origin:
        raise BatchValidationError("DATA_AS_OF_AFTER_PREDICTION_ORIGIN")
    if data_as_of > generated_at or prediction_origin > generated_at:
        raise BatchValidationError("BATCH_TIME_AFTER_GENERATION")
    if training_end >= prediction_origin.date():
        raise BatchValidationError("TRAINING_END_NOT_BEFORE_ORIGIN")
    if not split_intervals["train"][0] <= training_end <= split_intervals["train"][1]:
        raise BatchValidationError("TRAINING_END_OUTSIDE_TRAIN_SPLIT")
    row_splits_by_date: dict[str, str] = {}
    for row in normalized_rows:
        if row["trading_date"] not in requested_dates:
            raise BatchValidationError("ROW_DATE_NOT_REQUESTED", row["trading_date"])
        if row["available_at"] > row["sample_origin_at"]:
            raise BatchValidationError("FUTURE_AVAILABLE_AT", f"{row['code']}:{row['trading_date']}")
        if _parse_date(row["trading_date"], "trading_date") > data_as_of.date():
            raise BatchValidationError("ROW_AFTER_DATA_AS_OF", f"{row['code']}:{row['trading_date']}")
        if row["sample_origin_at"] > prediction_origin or row["sample_origin_at"] > generated_at:
            raise BatchValidationError("SAMPLE_ORIGIN_AFTER_BATCH_TIME", f"{row['code']}:{row['trading_date']}")
        trading_day = _parse_date(row["trading_date"], "trading_date")
        matching_splits = [
            name for name, (start, end) in split_intervals.items()
            if start <= trading_day <= end
        ]
        if len(matching_splits) != 1:
            raise BatchValidationError("SAMPLE_DATE_OUTSIDE_SPLITS", f"{row['code']}:{trading_day}")
        if row["split"] != matching_splits[0]:
            raise BatchValidationError("SAMPLE_SPLIT_MISMATCH", f"{row['code']}:{trading_day}")
        previous = row_splits_by_date.setdefault(row["trading_date"], row["split"])
        if previous != row["split"]:
            raise BatchValidationError("SAME_DATE_SPLIT_MISMATCH", row["trading_date"])
    if universe_as_of > prediction_origin.date():
        raise BatchValidationError("UNIVERSE_AS_OF_AFTER_ORIGIN")

    row_codes = {row["code"] for row in normalized_rows}
    if not row_codes.issubset(set(normalized_members)):
        raise BatchValidationError("ROW_OUTSIDE_FROZEN_UNIVERSE")
    task = batch["task_type"]
    if task not in (TASK_DAILY_RETURN, TASK_CROSS_SECTION_RANK):
        raise BatchValidationError("TASK_TYPE_UNSUPPORTED")
    if task == TASK_CROSS_SECTION_RANK:
        pass  # Per-date completeness is handled against the full request manifest below.
    horizon = batch["horizon"]
    if task == TASK_DAILY_RETURN:
        if isinstance(horizon, bool) or horizon not in SUPPORTED_HORIZONS:
            raise BatchValidationError("HORIZON_UNSUPPORTED")
        expected_target = f"close[t+{horizon}]/close[t]-1"
        if batch["target_definition"] != expected_target:
            raise BatchValidationError("TARGET_DEFINITION_MISMATCH")
    elif horizon is not None:
        raise BatchValidationError("RANK_HORIZON_MUST_BE_NULL")

    if not isinstance(batch["parameter_budget"], Mapping) or not isinstance(batch["run_budget"], Mapping):
        raise BatchValidationError("BUDGET_INVALID")
    calendar = _validate_trading_calendar(batch, normalized_rows, task, horizon, requested_dates)

    confirmation_start = split_intervals["confirmation"][0]
    sample_states: list[str] = []
    sample_reasons: list[str | None] = []
    for row in normalized_rows:
        label_end = _parse_date(row["label_end_date"], "label_end_date")
        split_end = split_intervals[row["split"]][1]
        if row["split"] in ("train", "validation") and label_end >= confirmation_start:
            raise BatchValidationError("CONFIRMATION_WINDOW_LEAKAGE", f"{row['code']}:{row['trading_date']}")
        sample_day = _parse_date(row["trading_date"], "trading_date")
        if row["split"] == "train" and (sample_day > training_end or label_end > training_end):
            sample_states.append("purged_boundary")
            sample_reasons.append("training_cutoff_exceeded")
        elif label_end > split_end:
            sample_states.append("purged_boundary")
            sample_reasons.append("label_crosses_split_boundary")
        elif label_end > data_as_of.date():
            sample_states.append("immature")
            sample_reasons.append("label_not_mature_as_of_data_cutoff")
        elif row["status"] in ("missing", "suspended"):
            sample_states.append("missing")
            sample_reasons.append("row_marked_missing_or_suspended")
        else:
            sample_states.append("valid")
            sample_reasons.append(None)

    _expect_hash(batch, "source_hash", sha256_of(normalized_rows))
    _expect_hash(batch, "universe_hash", sha256_of(normalized_members))
    canonical_batch = dict(batch)
    canonical_batch["rows"] = normalized_rows
    canonical_batch["universe_members"] = normalized_members
    canonical_batch["requested_dates"] = requested_dates
    canonical_batch["universe_as_of"] = universe_as_of.isoformat()
    canonical_batch["data_as_of"] = data_as_of
    canonical_batch["prediction_origin_at"] = prediction_origin
    canonical_batch["generated_at"] = generated_at
    canonical_batch["training_end"] = training_end.isoformat()
    canonical_batch["date_splits"] = {
        name: {"start": bounds[0].isoformat(), "end": bounds[1].isoformat()}
        for name, bounds in split_intervals.items()
    }
    canonical_batch["trading_calendar"] = calendar
    canonical_batch.pop("input_hash", None)
    _expect_hash(batch, "input_hash", sha256_of(canonical_batch))
    return {
        "batch": canonical_batch,
        "input_hash": batch["input_hash"].lower(),
        "source_hash": batch["source_hash"].lower(),
        "universe_hash": batch["universe_hash"].lower(),
        "task_type": task,
        "horizon": horizon,
        "rows": normalized_rows,
        "requested_dates": requested_dates,
        "sample_states": sample_states,
        "sample_reasons": sample_reasons,
        "universe_members": normalized_members,
    }


def _qlib_available() -> bool:
    try:
        return importlib.util.find_spec("qlib") is not None
    except (ImportError, ValueError):
        return False


def _denominator_summary(task: Any, horizon: Any, states: Sequence[str],
                         *, blocked: bool = False, rejected: bool = False) -> dict[str, Any]:
    requested = len(states)
    counts = {name: 0 for name in ("valid", "blocked", "rejected", "purged", "missing", "immature")}
    if rejected:
        counts["rejected"] = requested
    else:
        counts["valid"] = sum(state == "valid" for state in states)
        counts["blocked"] = sum(state == "blocked" for state in states)
        counts["rejected"] = sum(state == "rejected" for state in states)
        counts["purged"] = sum(state in ("purged", "purged_boundary") for state in states)
        counts["immature"] = sum(state == "immature" for state in states)
        counts["missing"] = sum(state == "missing" for state in states)
    if task == TASK_DAILY_RETURN:
        by_horizon = {str(value): 0 for value in SUPPORTED_HORIZONS}
        if horizon in SUPPORTED_HORIZONS:
            by_horizon[str(horizon)] = requested
        return {"daily_return": {"requested": requested, "by_horizon": by_horizon, **counts},
                "effect_status": "not_confirmed"}
    if task == TASK_CROSS_SECTION_RANK:
        rank_counts = {key: value for key, value in counts.items() if key != "immature"}
        rank_counts["immature"] = counts["immature"]
        return {"cross_section_rank": {"requested": requested, **rank_counts},
                "effect_status": "not_confirmed"}
    return {"requested": requested, **counts, "effect_status": "not_confirmed"}


def _manifest_requested_count(batch: Any) -> int | None:
    components = _manifest_components(batch)
    if components is None:
        return None
    members, requested_dates = components
    return len(members) * len(requested_dates)


def _manifest_components(batch: Any) -> tuple[list[str], list[str]] | None:
    if not isinstance(batch, Mapping):
        return None
    try:
        members = _normalized_members(batch.get("universe_members"))
        requested_dates = _normalized_requested_dates(batch.get("requested_dates"))
    except BatchValidationError:
        return None
    return members, requested_dates


def adapt_batch(batch: Mapping[str, Any], *, qlib_available: bool | None = None) -> dict[str, Any]:
    """Return a task-specific offline input contract or an audited rejection.

    ``qlib_available`` exists for deterministic callers; production callers
    should omit it so availability is determined from the local environment.
    A valid batch with missing Qlib is explicitly blocked and yields no model
    outputs, never a fallback prediction. Even with Qlib present, model
    execution remains blocked until the isolated runner implements it.
    """
    try:
        validated = validate_batch(batch)
    except BatchValidationError as exc:
        manifest = _manifest_components(batch)
        requested = len(manifest[0]) * len(manifest[1]) if manifest is not None else None
        task = batch.get("task_type") if isinstance(batch, Mapping) else None
        result = {
            "status": "rejected",
            "error_code": exc.code,
            "error_detail": exc.detail,
            "task_type": task,
            "input_hash": batch.get("input_hash") if isinstance(batch, Mapping) else None,
            "missing_reasons": [exc.code],
            "outputs": [],
            "sample_dispositions": [],
        }
        if requested is None:
            result["denominator_status"] = "unknown_manifest_invalid"
        else:
            result["sample_dispositions"] = [
                {"code": code, "trading_date": day,
                 "status": "rejected", "reason": exc.code}
                for day in manifest[1] for code in manifest[0]
            ]
            result["denominator_summary"] = _denominator_summary(
                task, batch.get("horizon") if isinstance(batch, Mapping) else None,
                ["rejected"] * requested, rejected=True,
            )
        return result

    task = validated["task_type"]
    members = validated["universe_members"]
    requested_dates = validated["requested_dates"]
    row_indices: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(validated["rows"]):
        row_indices.setdefault((row["trading_date"], row["code"]), []).append(index)
    rows_by_index = validated["rows"]
    row_states = validated["sample_states"]
    row_reasons = validated["sample_reasons"]
    dispositions: list[dict[str, Any]] = []
    eligible_slots: list[tuple[str, str, Mapping[str, Any]]] = []
    date_errors: list[dict[str, str]] = []

    # Resolve expected slots from the manifest before consulting Qlib. Rank
    # completeness failures are scoped to a date, so healthy dates survive.
    for trading_day in requested_dates:
        day_rows: list[tuple[str, Mapping[str, Any], str]] = []
        date_cause: str | None = None
        if task == TASK_CROSS_SECTION_RANK:
            for code in members:
                indices = row_indices.get((trading_day, code), [])
                if len(indices) != 1:
                    date_cause = "INCOMPLETE_UNIVERSE_FOR_RANKING" if len(indices) == 0 else "DUPLICATE_SECURITY_DATE"
                    break
                row = rows_by_index[indices[0]]
                if row["status"] != "available":
                    date_cause = "INCOMPLETE_UNIVERSE_FOR_RANKING"
                    break
                if not _row_market_data_valid(row):
                    date_cause = "KEY_MARKET_DATA_MISSING"
                    break
                day_rows.append((code, row, row_states[indices[0]]))
            if date_cause is None:
                signatures = {
                    tuple(row[field] for field in ("adjustment", "adjustment_version", "currency", "price_unit", "volume_unit"))
                    for _, row, _ in day_rows
                }
                if len(signatures) != 1:
                    date_cause = "ADJUSTMENT_OR_UNIT_CONFLICT"
            if date_cause is None:
                purge_indices = [row_indices[(trading_day, code)][0] for code, _, _ in day_rows
                                 if row_states[row_indices[(trading_day, code)][0]] == "purged_boundary"]
                sample_states = {state for _, _, state in day_rows}
                if purge_indices:
                    date_cause = "PURGED_BOUNDARY"
                elif "immature" in sample_states:
                    date_cause = "LABEL_IMMATURE"
                elif "missing" in sample_states:
                    date_cause = "INCOMPLETE_UNIVERSE_FOR_RANKING"
            if date_cause is not None:
                if date_cause not in ("PURGED_BOUNDARY", "LABEL_IMMATURE"):
                    date_errors.append({"trading_date": trading_day, "error_code": date_cause})
                if date_cause == "PURGED_BOUNDARY":
                    disposition_status = "purged"
                    reason = row_reasons[purge_indices[0]]
                elif date_cause == "LABEL_IMMATURE":
                    disposition_status = "immature"
                    reason = "label_not_mature_as_of_data_cutoff"
                else:
                    disposition_status = "rejected"
                    reason = date_cause
                for code in members:
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": disposition_status, "reason": reason})
                continue
            for code, row, _ in day_rows:
                eligible_slots.append((trading_day, code, row))
        else:
            date_indices = [index for (day, _), indices in row_indices.items()
                            if day == trading_day for index in indices]
            signatures = {
                tuple(rows_by_index[index][field] for field in (
                    "adjustment", "adjustment_version", "currency", "price_unit", "volume_unit"
                ))
                for index in date_indices
            }
            if len(signatures) > 1:
                date_errors.append({"trading_date": trading_day, "error_code": "ADJUSTMENT_OR_UNIT_CONFLICT"})
                for code in members:
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": "rejected", "reason": "ADJUSTMENT_OR_UNIT_CONFLICT"})
                continue
            for code in members:
                indices = row_indices.get((trading_day, code), [])
                if not indices:
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": "missing", "reason": "input_row_absent"})
                    continue
                if len(indices) > 1:
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": "rejected", "reason": "DUPLICATE_SECURITY_DATE"})
                    continue
                index = indices[0]
                row = rows_by_index[index]
                state = row_states[index]
                if not _row_market_data_valid(row):
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": "missing", "reason": "KEY_MARKET_DATA_MISSING"})
                elif state == "missing":
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": "missing", "reason": "row_marked_missing_or_suspended"})
                elif state == "purged_boundary":
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": "purged", "reason": row_reasons[index]})
                elif state == "immature":
                    dispositions.append({"code": code, "trading_date": trading_day,
                                         "status": "immature", "reason": row_reasons[index]})
                else:
                    eligible_slots.append((trading_day, code, row))

    qlib_ok = _qlib_available() if qlib_available is None else bool(qlib_available)
    error_code = "DEPENDENCY_UNAVAILABLE" if not qlib_ok else "MODEL_EXECUTION_NOT_IMPLEMENTED"
    missing_reasons = ["qlib_not_installed"] if not qlib_ok else ["model_execution_not_implemented"]
    source = validated["batch"]
    metadata = {
        "task_type": task,
        "model_id": None,
        "model_hash": None,
        "factor_version": source["feature_version"],
        "factor_hash": source["feature_hash"],
        "input_hash": validated["input_hash"],
        "universe_hash": validated["universe_hash"],
        "training_end": source["training_end"],
        "target_definition": source["target_definition"],
        "horizon": validated["horizon"],
        "prediction_origin": PREDICTION_ORIGIN_RETROSPECTIVE,
        "status": "blocked",
        "missing_reasons": missing_reasons,
        "resource_usage": None,
        "run_id": None,
    }
    prepared_rows: list[dict[str, Any]] = []
    for trading_day, code, row in eligible_slots:
        dispositions.append({"code": code, "trading_date": trading_day,
                             "status": "blocked", "reason": error_code})
        prepared = {
            "code": code, "trading_date": trading_day,
            "prediction_origin_at": row["sample_origin_at"],
            "label_end_date": row["label_end_date"], "split": row["split"],
            **metadata,
        }
        if task == TASK_DAILY_RETURN:
            prepared["unit"] = "decimal_return"
        prepared_rows.append(prepared)
    # Keep slot order deterministic (manifest date order, then frozen member order).
    member_order = {code: index for index, code in enumerate(members)}
    date_order = {day: index for index, day in enumerate(requested_dates)}
    dispositions.sort(key=lambda item: (date_order[item["trading_date"]], member_order[item["code"]]))
    slot_states = [item["status"] for item in dispositions]
    return {
        "status": "blocked",
        "error_code": error_code,
        "error_codes": sorted({item["error_code"] for item in date_errors}),
        "date_errors": date_errors,
        "task_type": task,
        "input_hash": validated["input_hash"],
        "universe_hash": validated["universe_hash"],
        "requested_dates": requested_dates,
        "prediction_origin": PREDICTION_ORIGIN_RETROSPECTIVE,
        "missing_reasons": missing_reasons,
        "prepared_rows": prepared_rows,
        "sample_dispositions": dispositions,
        "denominator_summary": _denominator_summary(task, validated["horizon"], slot_states),
        "output_contract": (
            {"task_type": TASK_DAILY_RETURN, "horizon": validated["horizon"],
             "field": "predicted_return", "unit": "decimal_return"}
            if task == TASK_DAILY_RETURN else
            {"task_type": TASK_CROSS_SECTION_RANK, "fields": ["rank_score", "rank_position"],
             "ranking_scope": "frozen_same_day_universe"}
        ),
    }


__all__ = [
    "BatchValidationError",
    "SCHEMA_VERSION",
    "TASK_CROSS_SECTION_RANK",
    "TASK_DAILY_RETURN",
    "adapt_batch",
    "canonical_json",
    "sha256_of",
    "validate_batch",
]
