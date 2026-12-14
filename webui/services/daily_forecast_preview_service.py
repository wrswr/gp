"""Read-only, explicitly unconfirmed P3/model research preview from visible K-lines."""
from __future__ import annotations

from datetime import date, datetime, time, timezone
import hashlib
import json
import logging
import math
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from analysis.daily_forecast_service import DailyForecastService
from analysis.quant_contracts import build_kline_input_contract
from research.c6_p3_adapter import (
    assess_p3_f2_crosswalk,
    assess_target_contract_compatibility,
)


SCHEMA_VERSION = "lumo-daily-forecast-preview-v1"
MAX_RECORDS = 500
SHANGHAI = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)


def _canonical_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _record_day(row: Mapping[str, Any]) -> date:
    value = next((row.get(key) for key in ("date", "timestamp", "datetime", "time")
                  if row.get(key) not in (None, "")), None)
    if value is None:
        raise ValueError("daily_bar_date_missing")
    text = value.isoformat() if isinstance(value, date) else str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValueError("daily_bar_date_invalid") from exc


def _preview_exchange(code: str) -> tuple[str | None, str]:
    """Derive an explicitly unverified exchange identity for display-only output."""
    text = code.strip().upper()
    suffix = text.rsplit(".", 1)[-1] if "." in text else ""
    suffix_map = {"SH": "SSE", "SSE": "SSE", "SZ": "SZSE", "SZSE": "SZSE",
                  "BJ": "BSE", "BSE": "BSE"}
    if suffix:
        return suffix_map.get(suffix), "caller_code_suffix_unverified"
    digits = "".join(character for character in text if character.isdigit())
    if len(digits) != 6:
        return None, "exchange_identity_missing"
    if digits.startswith(("60", "68", "90")):
        return "SSE", "exchange_inferred_from_code_prefix_unverified"
    if digits.startswith(("00", "30")):
        return "SZSE", "exchange_inferred_from_code_prefix_unverified"
    if digits.startswith(("4", "8")):
        return "BSE", "exchange_inferred_from_code_prefix_unverified"
    return None, "exchange_identity_missing"


def build_preview(
    code: str,
    kline_payload: Mapping[str, Any],
    *,
    model: str = "B0",
    now: datetime | None = None,
    kronos_runner: Any = None,
    kronos_model_ref: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate a display-only B0/B1 or local Kronos research preview.

    The browser-submitted rows are untrusted, so this function never persists
    them and never reports the result as confirmed. A selected Kronos model
    must run locally and never silently degrades to B0. Today's bar is eligible
    only from a fresh daily provider response received after market close.
    """
    normalized_code = str(code or "").strip()
    if not normalized_code or len(normalized_code) > 32:
        raise ValueError("stock_code_invalid")
    if not isinstance(kline_payload, Mapping):
        raise ValueError("kline_payload_invalid")
    if kline_payload.get("period") not in ("daily", "1d", "day"):
        raise ValueError("daily_forecast_preview_requires_daily_bars")
    records = kline_payload.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("daily_records_missing")
    if len(records) > MAX_RECORDS:
        raise ValueError("daily_records_limit_exceeded")
    as_of = now or datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        raise ValueError("preview_now_timezone_required")
    as_of_sh = as_of.astimezone(SHANGHAI)
    today = as_of_sh.date()
    close_at = datetime.combine(today, time(15), tzinfo=SHANGHAI)
    received_at = kline_payload.get("data_received_at")
    provider_last_bar = kline_payload.get("provider_last_bar")
    try:
        receipt = datetime.fromisoformat(str(received_at).replace("Z", "+00:00"))
    except ValueError:
        receipt = None
    include_today = (
        kline_payload.get("source") in ("sina", "efinance")
        and kline_payload.get("data_stale") is False
        and isinstance(provider_last_bar, Mapping)
        and receipt is not None and receipt.tzinfo is not None
        and close_at < receipt <= as_of
        and _record_day(provider_last_bar) == today
    )
    completed: list[dict[str, Any]] = []
    excluded_current_or_future = 0
    for index, row in enumerate(records):
        if not isinstance(row, Mapping):
            raise ValueError("daily_bar_not_object")
        day = _record_day(row)
        if day == today and include_today:
            completed.append(dict(provider_last_bar))
        elif day < today and index == len(records) - 1 and isinstance(provider_last_bar, Mapping):
            # The final chart row may still carry an overlay from a prior session.
            if _record_day(provider_last_bar) != day:
                raise ValueError("provider_last_bar_date_mismatch")
            completed.append(dict(provider_last_bar))
        elif day > today or (day == today and (as_of_sh.hour, as_of_sh.minute) < (15, 0)):
            excluded_current_or_future += 1
        else:
            completed.append(dict(row))
    if len(completed) < 21:
        raise ValueError("daily_forecast_preview_requires_21_completed_closes")

    source = str(kline_payload.get("source") or "").strip()[:120]
    if not source or source.lower() == "unknown":
        raise ValueError("daily_forecast_preview_source_unknown")
    adjustment = str(kline_payload.get("price_adjustment") or "").strip().lower()
    if adjustment not in {"raw", "qfq", "hfq", "unknown"}:
        raise ValueError("daily_forecast_preview_price_adjustment_unknown")
    exchange, exchange_reason = _preview_exchange(normalized_code)
    if exchange is None:
        raise ValueError("daily_forecast_preview_exchange_unknown")
    # A real-time quote overlay has a separate receipt clock and is never
    # evidence of when the underlying daily bars were received. Do not borrow
    # its timestamp when the daily-bar source has no receipt metadata.
    input_material = {
        "code": normalized_code,
        "period": str(kline_payload.get("period") or "unknown"),
        "source": source,
        "received_at": received_at,
        "cache_status": kline_payload.get("cache_status"),
        "cache_source": kline_payload.get("cache_source"),
        "data_stale": kline_payload.get("data_stale"),
        "provenance_status": kline_payload.get("provenance_status"),
        "declared_price_adjustment": kline_payload.get("price_adjustment"),
        "records": completed,
    }
    last_day = _record_day(completed[-1]).isoformat()
    input_payload = {
        "available": True,
        "code": normalized_code,
        "period": "daily",
        "purpose": "display_history",
        "source": source,
        "received_at": received_at,
        "price_adjustment": adjustment,
        "records": completed,
        "data_as_of": last_day,
        "data_stale": kline_payload.get("data_stale") is True,
        "provisional": False,
    }
    input_contract = build_kline_input_contract(input_payload, request_at=as_of)
    if input_contract.get("data_status") != "available":
        row_reasons = input_contract.get("row_reason_counts") or {}
        if row_reasons.get("ohlc_relationship_invalid"):
            raise ValueError("daily_bar_ohlc_inconsistent")
        if any(row_reasons.get(f"invalid_{field}") for field in ("open", "high", "low", "close")):
            raise ValueError("daily_bar_ohlc_missing_or_invalid")
        raise ValueError("daily_forecast_preview_input_invalid")
    p1_input_hash = input_contract["input_hash"]
    preview_input_hash = _canonical_hash(input_material)
    input_snapshot = {
        "code": normalized_code,
        "exchange": exchange,
        "origin_mode": "retrospective_reconstruction",
        "anchor_date": last_day,
        "analysis_as_of": last_day,
        "input_contract": input_contract,
        "records": completed,
    }
    # Use the conservative zero-drift point baseline by default. B1 remains an
    # explicit comparison model and must not be silently selected on omission.
    model_id = str(model or "B0").strip().upper()
    wants_kronos = model_id in {"KRONOS", "KRONOS-MINI"}
    if wants_kronos and not callable(kronos_runner):
        raise ValueError("local_kronos_research_runner_not_configured")
    if wants_kronos and not isinstance(kronos_model_ref, Mapping):
        raise ValueError("local_kronos_research_model_identity_unavailable")
    request_id = "preview-" + _canonical_hash({"code": normalized_code,
                                                "input_hash": preview_input_hash,
                                                "model": model_id})[:32]
    engine_model_id = {
        "B0": "zero-return-b0-v1",
        "B1": "legacy-drift-b1-v1",
        "B2": "asym-shrink-b2-v1",
        "KRONOS": "zero-return-b0-v1",
        "KRONOS-MINI": "zero-return-b0-v1",
        "ZERO-RETURN-B0-V1": "zero-return-b0-v1",
        "LEGACY-DRIFT-B1-V1": "legacy-drift-b1-v1",
        "ASYM-SHRINK-B2-V1": "asym-shrink-b2-v1",
    }.get(model_id, model_id)
    forecast = DailyForecastService().predict(
        input_snapshot,
        engine_model_id,
        generated_at=as_of.isoformat(),
        request_id=request_id,
        calendar_ref=None,
        allow_unverified_adjustment=adjustment == "unknown",
    )
    if wants_kronos:
        if forecast.get("data_status") != "available":
            raise ValueError("local_kronos_research_input_unavailable")
        try:
            from datetime import timedelta
            from data_store.official_calendar import calendar_rows

            anchor_price = float((forecast.get("anchor") or {}).get("price") or 0.0)
            if anchor_price <= 0:
                raise ValueError("local_kronos_research_anchor_price_invalid")
            anchor_d = date.fromisoformat(last_day)
            cal_rows, _ = calendar_rows(
                (anchor_d + timedelta(days=1)).isoformat(),
                (anchor_d + timedelta(days=45)).isoformat(),
            )
            target_dates = [
                f"{day[:4]}-{day[4:6]}-{day[6:8]}"
                for day, is_open in (cal_rows or []) if int(is_open) == 1
            ][:3]
            if len(target_dates) != 3:
                raise ValueError("local_kronos_research_target_calendar_unavailable")
            try:
                import torch
                seed = int(hashlib.sha256(f"{normalized_code}:{last_day}:{len(completed)}".encode("utf-8")).hexdigest()[:8], 16)
                torch.manual_seed(seed)
            except Exception:
                pass
            predicted_bars, resolved_ref = kronos_runner(completed[-240:], target_dates)
            if not isinstance(predicted_bars, list) or len(predicted_bars) < 3:
                raise ValueError("local_kronos_research_output_incomplete")
            closes = [float(bar.get("close")) for bar in predicted_bars[:3]
                      if isinstance(bar, Mapping)]
            if len(closes) != 3 or not all(math.isfinite(c) and c > 0 for c in closes):
                raise ValueError("local_kronos_research_output_invalid")
            for row, close_val, target_date in zip(forecast["horizon_results"][:3], closes, target_dates):
                row["target_date"] = target_date
                row["point_price"] = round(close_val, 4)
                row["point_return"] = round(close_val / anchor_price - 1.0, 6)
                row["availability"] = "available"
            ref_payload = dict(resolved_ref or kronos_model_ref or {})
            ref_payload["model_id"] = ref_payload.get("model_id") or "NeoQuasar/Kronos-mini"
            ref_payload["base_reference_model_id"] = engine_model_id
            ref_payload["research_only"] = True
            ref_payload["effect_status"] = "not_confirmed"
            ref_payload["prediction_method"] = "kronos_daily_preview_unconfirmed"
            forecast["model_ref"] = ref_payload
            forecast["research_only"] = True
            forecast["persisted"] = False
            if isinstance(ref_payload.get("path_distribution"), dict):
                forecast["path_distribution"] = dict(ref_payload["path_distribution"])
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 — a selected model never silently becomes B0
            logger.warning("Kronos research preview failed for %s: %s", normalized_code, exc)
            raise ValueError("local_kronos_research_inference_unavailable") from exc
    evidence_reasons = [
        "browser_supplied_rows_are_not_authenticated",
        "price_adjustment_basis_caller_supplied_unverified",
        "exchange_calendar_not_confirmed",
        "feature_availability_not_attested",
        "forecast_quality_not_validated",
        exchange_reason,
    ]
    if adjustment == "unknown":
        evidence_reasons.append("price_adjustment_basis_unknown")
    if kline_payload.get("data_stale") is True:
        evidence_reasons.append("input_data_stale")
    crosswalk = assess_p3_f2_crosswalk(forecast, {}, evidence={})
    target_crosswalk = assess_target_contract_compatibility(forecast)
    candidate_diagnostics = {
        "status": "unavailable",
        "reason": "candidate_requires_b1_drift_baseline",
        "data_provenance_status": "caller_supplied_unverified",
        "effect_status": "not_confirmed",
        "formal_chain_touched": False,
        "baseline_model_id": engine_model_id,
        "input_sha256": preview_input_hash,
        "target_version": forecast["target_contract"]["version"],
        "C1_candidates": [],
    }
    if engine_model_id == "legacy-drift-b1-v1":
        try:
            from research.knowledge_graph.forecast import build_c1_candidates

            candidates = build_c1_candidates(forecast)
            available = any(item["status"] == "available" for item in candidates)
            candidate_diagnostics.update(
                status="candidate_only" if available else "unavailable",
                reason=None if available else "preview_c1_horizons_unavailable",
                C1_candidates=candidates,
            )
        except Exception:
            logger.exception("Preview candidate diagnostics failed for request %s", request_id)
            candidate_diagnostics["reason"] = "preview_candidate_diagnostics_failed"
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "not_confirmed",
        "persisted": False,
        "data_provenance_status": "caller_supplied_unverified",
        "input_evidence": {
            "source": source,
            "received_at": received_at,
            "cache_status": kline_payload.get("cache_status"),
            "cache_source": kline_payload.get("cache_source"),
            "data_stale": kline_payload.get("data_stale"),
            "provenance_status": kline_payload.get("provenance_status"),
            "declared_price_adjustment": kline_payload.get("price_adjustment"),
            "price_adjustment": adjustment,
            "input_sha256": preview_input_hash,
            "p1_input_contract_sha256": p1_input_hash,
            "analysis_allowed": input_contract.get("analysis_allowed"),
        },
        "excluded_current_or_future_bar_count": excluded_current_or_future,
        "evidence_reasons": evidence_reasons,
        "p3_target_version": forecast["target_contract"]["version"],
        "f2_target_version": crosswalk["f2_target_version"],
        "target_contract_compatibility": target_crosswalk,
        "compatibility_status": crosswalk["evidence_status"],
        "compatibility_diagnostic": crosswalk,
        "forecast": forecast,
        "candidate_diagnostics": candidate_diagnostics,
    }
