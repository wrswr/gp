"""Reproducible, read-only five-pillar forecast ablations (never production admission)."""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping

from analysis.forecast_track_service import compute_composite_3d_forecast

SCHEMA_VERSION = "lumo-five-pillar-shadow-ablation-v2"
LEGACY_SCHEMA_VERSION = "lumo-five-pillar-shadow-ablation-v1"
VARIANTS = (
    "current",
    "remove_duplicate_ret5_keep_half_score_atr",
    "score_times_atr_no_ret5",
    "symmetric_market_depression",
    "disable_market_depression_compression",
    "remove_catalyst_keep_external",
    "remove_external_keep_catalyst",
    "remove_catalyst_external",
    "combined",
)
VARIANT_DEFINITIONS = {
    "current": "现有生产口径，所有输入与系数保持不变",
    "remove_duplicate_ret5_keep_half_score_atr": "仅移除 drift 中重复 ret5 项；保留 0.5*(score*ATR) 系数",
    "score_times_atr_no_ret5": "移除 drift ret5 项并将 score*ATR 系数改为 1.0；与上一单变量组的 0.5 系数版本分别报告",
    "symmetric_market_depression": "低迷环境对正负 raw drift 均乘 0.75",
    "disable_market_depression_compression": "完全关闭低迷环境的单边压缩",
    "remove_catalyst_keep_external": "仅移除 catalyst_boost，保留 external_boost",
    "remove_external_keep_catalyst": "仅移除 external_boost，保留 catalyst_boost",
    "remove_catalyst_external": "同时移除催化与外围 boost",
    "combined": "历史 shadow 组合：score*ATR 保留 0.5 系数、低迷压缩 0.75、移除 catalyst 与 external；不代表第五节 5/6/8 口径",
}
PROPOSAL_5_6_8_VERSION = "lumo-forecast-5-6-8-reference-v1"
PROPOSAL_VARIANTS = (
    "proposal_5_6_reference",
)
PROPOSAL_VARIANT_DEFINITIONS = {
    "proposal_5_6_reference":
        "辅助参考：raw_drift=score*atr_pct，低迷时正负方向均乘 0.85，T+1 去除 catalyst_boost 并保留 external_boost，催化只显示标签",
}


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _review_class(value: float, neutral_band_pp: float) -> str:
    if abs(value) <= neutral_band_pp + 1e-9:
        return "neutral"
    return "up" if value > 0 else "down"


def build_five_pillar_shadow_paired_review(
    rows: list[Mapping[str, Any]], *, requested_denominator: int,
    neutral_band_pp: float = 1.5,
    variant_ids: tuple[str, ...] | None = None,
    predictions_key: str = "predicted_pp_by_variant",
) -> dict[str, Any]:
    """Score ablations only on the exact same bound, source-verified outcome rows."""
    requested = int(requested_denominator)
    if requested < 0 or requested < len(rows) or not math.isfinite(float(neutral_band_pp)) or not 0 <= float(neutral_band_pp) <= 1.5:
        raise ValueError("five_pillar_review_contract_invalid")
    selected_variants = tuple(variant_ids or VARIANTS)
    if not selected_variants or len(set(selected_variants)) != len(selected_variants):
        raise ValueError("five_pillar_review_variants_invalid")
    reasons: dict[str, int] = {}
    valid: list[dict[str, Any]] = []
    for row in rows:
        reason = None
        if row.get("pair_status") != "scored":
            reason = str(row.get("pair_reason") or "outcome_not_scored")
        elif row.get("sidecar_binding_verified") is not True:
            reason = "shadow_sidecar_binding_unverified"
        elif row.get("shadow_input_source_verified") is not True:
            reason = "shadow_input_source_lineage_unverified"
        elif row.get("source_verified") is not True:
            reason = str(row.get("pair_reason") or "outcome_source_unverified")
        actual = _finite(row.get("actual_pp"))
        predictions = row.get(predictions_key)
        if reason is None and actual is None:
            reason = "paired_actual_missing_or_invalid"
        if reason is None and not isinstance(predictions, Mapping):
            reason = "shadow_variant_predictions_missing"
        normalized: dict[str, float] = {}
        if reason is None:
            for variant in selected_variants:
                value = _finite(predictions.get(variant))
                if value is None:
                    reason = "shadow_variant_prediction_missing_or_invalid"
                    break
                normalized[variant] = value
        if reason is not None:
            reasons[reason] = reasons.get(reason, 0) + 1
            continue
        momentum = _finite(row.get("momentum_5d_pp"))
        valid.append({"actual_pp": actual, "predicted_pp_by_variant": normalized,
                      "momentum_5d_pp": momentum})

    metrics: dict[str, dict[str, Any]] = {}
    for variant in selected_variants:
        confusion = {actual: {predicted: 0 for predicted in ("up", "down", "neutral")}
                     for actual in ("up", "down", "neutral")}
        hits = neutral_tp = predicted_neutral = actual_neutral = 0
        directional_population_n = 0
        common_directional_rows: list[dict[str, Any]] = []
        directional_hits = neutral_hits = 0
        errors: list[float] = []
        for row in valid:
            actual = row["actual_pp"]
            predicted = row["predicted_pp_by_variant"][variant]
            actual_class = _review_class(actual, float(neutral_band_pp))
            predicted_class = _review_class(predicted, float(neutral_band_pp))
            confusion[actual_class][predicted_class] += 1
            hits += actual_class == predicted_class
            predicted_neutral += predicted_class == "neutral"
            actual_neutral += actual_class == "neutral"
            neutral_tp += predicted_class == "neutral" and actual_class == "neutral"
            if actual_class != "neutral":
                directional_population_n += 1
                if row["momentum_5d_pp"] is not None:
                    common_directional_rows.append(row)
                    predicted_class_for_direction = _review_class(predicted, float(neutral_band_pp))
                    directional_hits += predicted_class_for_direction == actual_class
            if actual_class == "neutral":
                neutral_hits += predicted_class == "neutral"
            errors.append(abs(predicted - actual))
        count = len(valid)
        directional_n = len(common_directional_rows)
        momentum_hits = sum(
            _review_class(row["momentum_5d_pp"], float(neutral_band_pp))
            == _review_class(row["actual_pp"], float(neutral_band_pp))
            for row in common_directional_rows
        )
        actual_neutral_n = actual_neutral
        metrics[variant] = {
            "paired_denominator": count,
            "category_accuracy_1_5pp": hits / count if count else None,
            "directional_population_excluding_actual_neutral": directional_population_n,
            "directional_denominator_excluding_actual_neutral": directional_n,
            "directional_hits_excluding_actual_neutral": directional_hits,
            "directional_hit_rate_excluding_actual_neutral_pct":
                directional_hits / directional_n * 100.0 if directional_n else None,
            "pure_directional_denominator_nonzero_only": directional_n,
            "pure_directional_accuracy_nonzero_only": directional_hits / directional_n if directional_n else None,
            "neutral_hits": neutral_hits,
            "neutral_denominator_actual_neutral": actual_neutral_n,
            "neutral_hit_rate_pct": neutral_hits / actual_neutral_n * 100.0 if actual_neutral_n else None,
            "momentum_5d_baseline_denominator": directional_n,
            "momentum_5d_baseline_hits": momentum_hits,
            "momentum_5d_baseline_hit_rate_pct": momentum_hits / directional_n * 100.0 if directional_n else None,
            "momentum_5d_baseline_status": "same_directional_denominator" if directional_n == directional_population_n
                else "incomplete_same_denominator_inputs",
            "random_baseline_theoretical_hit_rate_pct": 50.0,
            "mae_pp": math.fsum(errors) / count if count else None,
            "confusion_actual_rows_predicted_columns": confusion,
            "neutral_precision": neutral_tp / predicted_neutral if predicted_neutral else None,
            "neutral_recall": neutral_tp / actual_neutral if actual_neutral else None,
        }
    return {
        "schema_version": "lumo-five-pillar-paired-outcome-review-v2",
        "status": "scored_source_verified_pairs" if valid else "insufficient_evidence",
        "requested_denominator": requested,
        "valid_pair_denominator": len(valid),
        "coverage": len(valid) / requested if requested else None,
        "neutral_band_abs_pp": float(neutral_band_pp),
        "exact_flat_outcome_count": sum(row["actual_pp"] == 0 for row in valid),
        "unpaired_reason_counts": dict(sorted(reasons.items())),
        "variant_metrics_same_pairs": metrics,
        "variant_ids": list(selected_variants),
        "variants_share_exact_denominator": len({item["paired_denominator"] for item in metrics.values()}) <= 1,
        "effect_status": "not_confirmed",
        "production_forecast_or_admission_changed": False,
    }


def run_five_pillar_shadow_ablation(
    *,
    code: str,
    bars_upto_anchor: list[dict[str, Any]],
    research_context: Mapping[str, Any] | None = None,
    verified_input_provenance: Mapping[str, Any] | None = None,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Run all preregistered shadow variants on identical already-frozen inputs.

    This produces paired forecast point changes only. It does not infer outcomes,
    source completeness, recommendation admission, or trading performance. A
    source lineage contract is intentionally reported unknown when callers do
    not supply one from the collector; local market_daily rows alone do not
    prove provider, unit, or full-coverage identity.
    """
    clean_code = str(code or "").strip()
    if not clean_code or len(clean_code) > 32 or not isinstance(bars_upto_anchor, list) or not bars_upto_anchor:
        raise ValueError("shadow_input_identity_or_bars_invalid")
    normalized_bars: list[dict[str, Any]] = []
    last_day = ""
    for row in bars_upto_anchor:
        if not isinstance(row, Mapping):
            raise ValueError("shadow_bar_invalid")
        day = str(row.get("date") or "")[:10]
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError("shadow_bar_date_invalid")
        except ValueError as exc:
            raise ValueError("shadow_bar_date_invalid") from exc
        if len(day) != 10 or day <= last_day:
            raise ValueError("shadow_bar_dates_not_strictly_increasing")
        values: dict[str, float] = {}
        for field in ("open", "high", "low", "close", "volume"):
            try:
                value = float(row.get(field))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"shadow_bar_{field}_invalid") from exc
            if not math.isfinite(value) or (field != "volume" and value <= 0) or (field == "volume" and value < 0):
                raise ValueError(f"shadow_bar_{field}_invalid")
            values[field] = value
        normalized_bars.append({"date": day, **values})
        last_day = day
    ctx = dict(research_context or {})
    for key in ("catalyst_boost", "external_boost"):
        value = ctx.get(key, 0.0)
        try:
            number = float(value or 0.0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("shadow_research_context_invalid") from exc
        if not math.isfinite(number):
            raise ValueError("shadow_research_context_invalid")
        ctx[key] = number
    if type(ctx.get("market_depressed", False)) is not bool:
        raise ValueError("shadow_research_context_invalid")
    input_sha = _sha(normalized_bars)
    context_sha = _sha(ctx)
    source_file = Path(__file__).resolve().with_name("forecast_track_service.py")
    model_sha = hashlib.sha256(source_file.read_bytes()).hexdigest()
    variants: dict[str, dict[str, Any]] = {}
    for variant in VARIANTS:
        forecast = compute_composite_3d_forecast(
            normalized_bars, code=clean_code, research_ctx=ctx,
            shadow_ablation_id=variant,
        )
        anchor = float(forecast["anchor_close"])
        variants[variant] = {
            "direction": forecast["direction"],
            "targets": {
                "1": forecast["target_1d"], "2": forecast["target_2d"], "3": forecast["target_3d"],
            },
            "point_returns_pp": {
                "1": (float(forecast["target_1d"]) / anchor - 1.0) * 100.0,
                "2": (float(forecast["target_2d"]) / anchor - 1.0) * 100.0,
                "3": (float(forecast["target_3d"]) / anchor - 1.0) * 100.0,
            },
        }
    proposal_variants: dict[str, dict[str, Any]] = {}
    for variant in PROPOSAL_VARIANTS:
        forecast = compute_composite_3d_forecast(
            normalized_bars, code=clean_code, research_ctx=ctx,
            shadow_ablation_id=variant,
        )
        anchor = float(forecast["anchor_close"])
        proposal_variants[variant] = {
            "direction": forecast["direction"],
            "targets": {
                "1": forecast["target_1d"], "2": forecast["target_2d"], "3": forecast["target_3d"],
            },
            "point_returns_pp": {
                "1": (float(forecast["target_1d"]) / anchor - 1.0) * 100.0,
                "2": (float(forecast["target_2d"]) / anchor - 1.0) * 100.0,
                "3": (float(forecast["target_3d"]) / anchor - 1.0) * 100.0,
            },
            "shadow_reference": forecast.get("shadow_reference"),
        }
    current = variants["current"]["point_returns_pp"]
    deltas = {
        variant: {horizon: values[horizon] - current[horizon]
                  for horizon in ("1", "2", "3")}
        for variant, values in ((key, item["point_returns_pp"]) for key, item in variants.items())
    }
    momentum5 = None
    if len(normalized_bars) >= 6:
        momentum5 = (normalized_bars[-1]["close"] / normalized_bars[-6]["close"] - 1.0) * 100.0
    created = generated_at or datetime.now(timezone.utc)
    if created.tzinfo is None or created.utcoffset() is None:
        raise ValueError("shadow_generation_time_timezone_required")
    created_iso = created.astimezone(timezone.utc).isoformat(timespec="seconds")
    provenance = dict(verified_input_provenance or {})
    provenance_status = "unverified_source_batch_lineage"
    provenance_reason = str(provenance.get("reason") or "input_source_contract_unavailable")
    if verified_input_provenance is not None:
        try:
            cutoff = datetime.fromisoformat(str(provenance["cutoff_at"]).replace("Z", "+00:00"))
            received_times = [
                datetime.fromisoformat(str(ref["received_at"]).replace("Z", "+00:00"))
                for ref in provenance["observation_refs"]
            ]
            source = str(provenance["source"])
            refs = provenance["observation_refs"]
            ref_days = {str(ref.get("trade_date") or "")[:10] for ref in refs}
            valid_provenance = bool(
                provenance.get("status") == "verified"
                and provenance.get("code") == clean_code
                and provenance.get("price_adjustment") == "qfq"
                and provenance.get("adjustment_anchor_date") == last_day
                and provenance.get("basis_reference") == f"front_adjusted_as_of_{last_day}"
                and str(provenance.get("adjustment_contract_id") or "").strip()
                and provenance.get("input_bars_sha256") == input_sha
                and bool(source)
                and isinstance(refs, list) and len(refs) == len(normalized_bars)
                and ref_days == {row["date"] for row in normalized_bars}
                and cutoff.tzinfo is not None and cutoff.utcoffset() is not None
                and cutoff.astimezone(timezone.utc) <= created.astimezone(timezone.utc)
                and all(
                    isinstance(ref, Mapping)
                    and ref.get("code") == clean_code
                    and str(ref.get("source") or "").strip() == source
                    and str(ref.get("batch_id") or "").strip()
                    and re.fullmatch(r"[0-9a-f]{64}", str(ref.get("payload_sha256") or "").lower())
                    and datetime.fromisoformat(str(ref["received_at"]).replace("Z", "+00:00")).tzinfo is not None
                    and datetime.fromisoformat(str(ref["received_at"]).replace("Z", "+00:00")).astimezone(timezone.utc)
                    <= cutoff.astimezone(timezone.utc)
                    for ref in refs
                )
                and len(received_times) == len(refs)
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            valid_provenance = False
        if valid_provenance:
            provenance_status = "verified_qfq_observation_batches"
            provenance_reason = ""
        elif provenance.get("status") == "verified":
            provenance_reason = "qfq_provenance_does_not_bind_exact_frozen_input"
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "code": clean_code,
        "signal_date": last_day,
        "generated_at": created_iso,
        "input_bars_sha256": input_sha,
        "research_context_sha256": context_sha,
        "model_code_sha256": model_sha,
        "variants": variants,
        "variant_definitions": VARIANT_DEFINITIONS,
        "proposal_5_6_8_reference": {
            "version": PROPOSAL_5_6_8_VERSION,
            "variants": proposal_variants,
            "variant_definitions": PROPOSAL_VARIANT_DEFINITIONS,
            "production_default_changed": False,
            "historical_forecasts_changed": False,
            "formal_admission_changed": False,
        },
        "paired_forecast_deltas_pp": deltas,
        "reproducibility_lineage": {
            "model_code_sha256": model_sha,
            "input_bars_sha256": input_sha,
            "research_context_sha256": context_sha,
            "context_timestamp": None,
            "catalyst_prompt_sha256": None,
            "catalyst_response_sha256": None,
            "status": "provider_and_ai_prompt_response_lineage_unavailable",
        },
        "input_adjustment_contract": provenance.get("adjustment_contract") if provenance_status == "verified_qfq_observation_batches" else None,
        "source_adjustment_contract_id": provenance.get("adjustment_contract_id") if provenance_status == "verified_qfq_observation_batches" else None,
        "input_source_observation_refs": provenance.get("observation_refs") if provenance_status == "verified_qfq_observation_batches" else [],
        "input_provenance_reason": provenance_reason or None,
    }
    run_id = _sha({key: value for key, value in manifest.items() if key != "generated_at"})
    return {
        **manifest,
        "run_id": run_id,
        "input_bar_count": len(normalized_bars),
        "five_session_momentum_input_pp": momentum5,
        "source_provenance_status": provenance_status,
        "performance_metrics_status": "not_scored_no_source_verified_mature_outcomes",
        "paired_outcome_denominator": 0,
        "unpaired_reason_counts": {"source_verified_mature_outcomes_not_supplied": 1},
        "production_forecast_or_admission_changed": False,
        "effect_status": "not_confirmed",
    }


def persist_immutable_shadow_run(path: str | Path, report: Mapping[str, Any]) -> dict[str, Any]:
    """Create an immutable JSON result file; never overwrite an existing run."""
    target = Path(path)
    payload = _canonical_bytes(dict(report))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(payload)
        return {"status": "created", "path": str(target), "sha256": hashlib.sha256(payload).hexdigest()}
    except FileExistsError:
        try:
            existing = target.read_bytes()
        except OSError:
            return {"status": "conflict", "reason": "existing_shadow_run_unreadable"}
        try:
            old_doc = json.loads(existing.decode("utf-8"))
            new_doc = json.loads(payload.decode("utf-8"))
            old_doc.pop("generated_at", None)
            new_doc.pop("generated_at", None)
            stable_payload_same = old_doc == new_doc
        except (UnicodeDecodeError, ValueError):
            stable_payload_same = False
        if existing == payload or stable_payload_same:
            return {"status": "idempotent", "path": str(target), "sha256": hashlib.sha256(payload).hexdigest()}
        return {"status": "conflict", "reason": "immutable_shadow_run_content_conflict"}


__all__ = ["SCHEMA_VERSION", "LEGACY_SCHEMA_VERSION", "VARIANTS", "VARIANT_DEFINITIONS",
           "PROPOSAL_5_6_8_VERSION", "PROPOSAL_VARIANTS", "PROPOSAL_VARIANT_DEFINITIONS",
           "run_five_pillar_shadow_ablation", "build_five_pillar_shadow_paired_review",
           "persist_immutable_shadow_run"]
