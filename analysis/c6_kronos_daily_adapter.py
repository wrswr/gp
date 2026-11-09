"""Turn server-produced Kronos daily bars into an auditable C6 forecast snapshot.

This module only builds the immutable forecast record. Callers must obtain the
input snapshot and model descriptor from trusted server-side components; HTTP
payloads must never supply either one.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any, Mapping, Sequence

from analysis.daily_forecast_service import DailyForecastService
from data_store.daily_forecast_repo import sha256_json


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"kronos_output_{name}_invalid")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"kronos_output_{name}_invalid") from exc
    if not math.isfinite(result):
        raise ValueError(f"kronos_output_{name}_invalid")
    return result


def _canonical_output_hash(rows: Sequence[Mapping[str, Any]]) -> str:
    payload = json.dumps(list(rows), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_kronos_daily_snapshot(
    input_snapshot: dict[str, Any],
    predicted_bars: Sequence[Mapping[str, Any]],
    *,
    model_ref: Mapping[str, Any],
    request_id: str,
    target_dates: list[str],
    calendar_ref: Mapping[str, Any],
    generated_at: str | datetime | None = None,
) -> dict[str, Any]:
    """Build a 1/2/3-session snapshot from trusted Kronos output.

    ``predicted_bars`` must be ordered by the verified target calendar. The
    persisted point for horizon *h* is the close at row ``h - 1``. The model
    descriptor is copied into the immutable identity and requires content
    hashes for both model and tokenizer so mutable names alone cannot identify
    an artifact.
    """
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("request_id_required")
    if not isinstance(model_ref, Mapping):
        raise ValueError("kronos_model_ref_invalid")
    descriptor = dict(model_ref)
    for field in ("model_id", "model_version"):
        if not isinstance(descriptor.get(field), str) or not descriptor[field].strip():
            raise ValueError(f"kronos_model_{field}_required")
    descriptor.setdefault("version", descriptor["model_version"])
    if not isinstance(descriptor.get("version"), str) or not descriptor["version"].strip():
        raise ValueError("kronos_model_version_required")
    for field in ("weights_sha256", "tokenizer_sha256"):
        value = descriptor.get(field)
        if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
            raise ValueError(f"kronos_model_{field}_required")
    if not isinstance(predicted_bars, Sequence) or isinstance(predicted_bars, (str, bytes)):
        raise ValueError("kronos_output_invalid")
    if len(predicted_bars) < 3:
        raise ValueError("kronos_output_requires_three_daily_bars")
    if not isinstance(target_dates, list) or len(target_dates) != 3:
        raise ValueError("three_horizon_target_dates_required")
    if not isinstance(calendar_ref, Mapping) or not calendar_ref:
        raise ValueError("calendar_confirmation_requires_reference")

    # Reuse the P3 validator for server-admitted input, date ordering, calendar
    # checks and the stable immutable identity schema.
    if isinstance(generated_at, datetime):
        generated_at = generated_at.isoformat()
    if not isinstance(generated_at, str) or not generated_at.strip():
        raise ValueError("generated_at_timezone_aware_required")
    scaffold = DailyForecastService().predict(
        input_snapshot, "zero-return-b0-v1", request_id=request_id.strip(),
        generated_at=generated_at, calendar_ref=dict(calendar_ref),
    )
    if scaffold.get("data_status") != "available":
        raise ValueError("kronos_p3_scaffold_unavailable")
    if scaffold.get("target_contract", {}).get("target_resolution") != "confirmed":
        raise ValueError("kronos_target_calendar_unconfirmed")
    if scaffold.get("target_contract", {}).get("target_dates") != target_dates:
        raise ValueError("kronos_target_dates_mismatch")
    anchor_price = scaffold["anchor"]["price"]
    output_for_hash: list[dict[str, Any]] = []
    horizons: list[dict[str, Any]] = []
    for horizon, (target_at, raw) in enumerate(zip(target_dates, predicted_bars[:3]), start=1):
        if not isinstance(raw, Mapping):
            raise ValueError("kronos_output_bar_invalid")
        close = _number(raw.get("close"), "close")
        if close <= 0:
            raise ValueError("kronos_output_close_not_positive")
        output_for_hash.append({"target_date": target_at, "close": close})
        point_return = close / anchor_price - 1.0
        horizons.append({
            "horizon_sessions": horizon,
            "target_date": target_at,
            "target_resolution": "confirmed",
            "point_return": point_return,
            "point_price": close,
            "lower_scenario": None,
            "upper_scenario": None,
            "interval": None,
            "availability": "available",
            "reason_codes": [],
            "label_state": "pending",
        })

    descriptor["prediction_output_sha256"] = _canonical_output_hash(output_for_hash)
    descriptor["prediction_method"] = "kronos_daily_close_by_verified_session"
    scaffold["model_ref"] = descriptor
    scaffold["horizon_results"] = horizons
    identity = {
        "namespace": scaffold["schema_version"],
        "request_id": scaffold["request_id"],
        "code": scaffold["code"],
        "exchange": scaffold["exchange"],
        "origin_mode": scaffold["origin_mode"],
        "anchor_date": scaffold["anchor"]["date"],
        "input_ref": scaffold["input_ref"],
        "model_ref": descriptor,
        "target_contract": scaffold["target_contract"],
    }
    # Match the immutable identity contract used by DailyForecastService.
    identity_hash = sha256_json(identity)
    scaffold["identity_hash"] = identity_hash
    scaffold["forecast_id"] = "dfv1-" + identity_hash
    scaffold.pop("content_hash", None)
    scaffold["content_hash"] = sha256_json(scaffold)
    return scaffold
