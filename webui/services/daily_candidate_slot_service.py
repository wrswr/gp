"""Build independent UI status for formal forecasts and research candidates."""
from __future__ import annotations

from typing import Any


def build_daily_candidate_slot(
    code: str,
    name: str,
    item: dict[str, Any] | None,
    daily_review_error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep every requested code visible and separate forecast from candidate state.

    A research candidate is not a formal forecast. In particular, no forecast
    snapshot must remain ``no_output`` even when candidate diagnostics exist.
    """
    item = item if isinstance(item, dict) else {}
    diagnostics = item.get("candidate_diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    candidate_model = diagnostics.get("factor_model_score")
    candidate_model = candidate_model if isinstance(candidate_model, dict) else {}
    forecast = item.get("daily_forecast")
    forecast = forecast if isinstance(forecast, dict) else {}
    horizon_results = forecast.get("horizon_results")
    horizon_results = horizon_results if isinstance(horizon_results, list) else []
    horizon = next((row for row in horizon_results
                    if isinstance(row, dict) and row.get("horizon_sessions") == 3), {})
    point_return = horizon.get("point_return")
    model_ref = forecast.get("model_ref")
    model_ref = model_ref if isinstance(model_ref, dict) else {}
    forecast_model_id = str(
        model_ref.get("model_id") or model_ref.get("formula_version") or "unknown"
    )
    forecast_ready = (
        forecast.get("data_status") == "available"
        and horizon.get("availability") == "available"
        and isinstance(point_return, (int, float))
        and not isinstance(point_return, bool)
    )
    if forecast_ready:
        forecast_status = "available"
    elif not forecast:
        forecast_status = "no_output"
    elif forecast.get("data_status") == "unavailable":
        forecast_status = "unavailable"
    else:
        forecast_status = "incomplete"

    raw_direction = (
        "看涨" if forecast_ready and point_return > 0
        else "看跌" if forecast_ready and point_return < 0
        else "横盘" if forecast_ready and point_return == 0
        else "未产出"
    )
    # Keep the immutable forecast values for evaluation, but label the UI
    # direction as an unvalidated scenario rather than a confirmed signal.
    if not forecast_ready:
        direction_label = "未产出"
    elif forecast_model_id == "legacy-drift-b1-v1":
        trend = "偏涨" if point_return > 0 else "偏跌" if point_return < 0 else "中性"
        direction_label = f"观望 · B1趋势基线{trend}（未校准）"
    elif forecast_model_id == "zero-return-b0-v1":
        direction_label = "观望 · B0零漂移基线（不判断方向）"
    else:
        trend = "偏涨" if point_return > 0 else "偏跌" if point_return < 0 else "中性"
        direction_label = f"观望 · 模型情景{trend}（效果待验证）"
    forecast_reason_codes: list[str] = []
    for source in (
        horizon.get("reason_codes"), forecast.get("reason_codes"), item.get("reason_codes"),
    ):
        if isinstance(source, list):
            for reason in source:
                if isinstance(reason, str) and reason and reason not in forecast_reason_codes:
                    forecast_reason_codes.append(reason)
    if forecast_status != "available" and not forecast_reason_codes:
        forecast_reason_codes.append("daily_forecast_not_generated")

    attempt = item.get("batch_candidate_attempt")
    attempt = attempt if isinstance(attempt, dict) else {}
    persistence = item.get("persistence")
    persistence = persistence if isinstance(persistence, dict) else {}
    if attempt:
        attempt_status = attempt.get("status", "unknown")
        attempt_reason = attempt.get("reason", "reason_not_recorded")
    else:
        error = daily_review_error if isinstance(daily_review_error, dict) else {}
        attempt_status = "run_failed"
        attempt_reason = (
            error.get("status") or error.get("error_type")
            or ("daily_review_result_missing" if item else "daily_review_unavailable")
        )

    candidate_status = (
        candidate_model.get("status") or diagnostics.get("status") or "unavailable"
    )
    candidate_reason = (
        candidate_model.get("reason") or diagnostics.get("reason")
    )
    if not candidate_reason:
        overall_reasons = diagnostics.get("overall_reason_codes")
        if isinstance(overall_reasons, list):
            candidate_reason = ";".join(
                reason for reason in overall_reasons if isinstance(reason, str) and reason
            ) or None

    return {
        "code": code,
        "name": name or "名称待获取",
        # Preserve the legacy run-state fields for clients that still consume them.
        "status": attempt_status,
        "reason": attempt_reason,
        "candidate_status": candidate_status,
        "candidate_reason": candidate_reason,
        "candidate_direction": candidate_model.get("direction"),
        "candidate_model_status": candidate_model.get("status"),
        "candidate_run_status": attempt_status,
        "candidate_run_reason": attempt_reason,
        "forecast_status": forecast_status,
        "forecast_direction": raw_direction,
        "forecast_direction_label": direction_label,
        "forecast_model_id": forecast_model_id,
        "forecast_effect_validation": "unverified" if forecast_ready else "unknown",
        "forecast_reason_codes": forecast_reason_codes,
        "forecast_id": forecast.get("forecast_id"),
        "forecast_persistence_status": persistence.get("status", "unknown"),
        "attempt_id": attempt.get("attempt_id"),
        "event_sha256": attempt.get("event_sha256"),
    }
