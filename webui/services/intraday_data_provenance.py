"""Trust policy for intraday data completeness claims."""
from __future__ import annotations

import datetime as dt


# No current market-data adapter provides an audited continuity watermark.
# Add a provider only after its documented response semantics are reviewed.
TRUSTED_COMPLETENESS_SOURCES: frozenset[str] = frozenset()
TRUST_POLICY_VERSION = "intraday-provenance-v2"

# Provider names may be added only after their timestamp semantics have been
# documented and reviewed. An empty registry deliberately admits no source to
# confirmatory intraday scoring yet.
TRUSTED_BAR_TIMESTAMP_BASIS: dict[str, str] = {}


def _parse_timestamp(value: object, tz: dt.tzinfo | None = None) -> dt.datetime | None:
    text = str(value or "").strip().replace("T", " ")
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None and tz is not None:
        return parsed.replace(tzinfo=tz)
    if parsed.tzinfo is not None and tz is not None:
        return parsed.astimezone(tz)
    return parsed


def _source_key(value: object) -> str:
    return str(value or "").strip().lower()


def _basis_key(value: object) -> str:
    key = str(value or "").strip().lower().replace("-", "_")
    if key in {"end", "bar_end", "endpoint", "end_time"}:
        return "end"
    if key in {"start", "bar_start", "startpoint", "start_time"}:
        return "start"
    return ""


def _first_value(row: dict, *keys: str):
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return value
    return None


def confirmatory_label_admission(
    snapshot: dict,
    prediction: dict,
    actual_bar: dict,
    target_at: dt.datetime,
    current: dt.datetime,
    expected_target_at: dt.datetime | None = None,
) -> dict:
    """Decide whether an observed outcome has auditable +5m label provenance.

    The caller can always retain a price/probability score as a diagnostic. This
    gate is stricter: it requires an explicitly trusted provider timestamp
    convention, a source-reported forecast receipt before the snapshot time, an
    observed target-bar receipt, immutable forecast hashes, and the declared
    target-clock rule. It does not infer or backfill missing history.
    """
    reasons: list[str] = []
    forecast_source = _source_key(snapshot.get("data_source"))
    actual_source = _source_key(actual_bar.get("_data_source") or actual_bar.get("data_source"))
    forecast_basis = TRUSTED_BAR_TIMESTAMP_BASIS.get(forecast_source)
    actual_basis = TRUSTED_BAR_TIMESTAMP_BASIS.get(actual_source)

    if not forecast_source or forecast_source == "unknown":
        reasons.append("forecast_source_unknown")
    elif forecast_basis is None:
        reasons.append("forecast_source_time_basis_unverified")
    elif _basis_key(forecast_basis) != "end":
        reasons.append("forecast_source_bar_end_required")

    if not actual_source or actual_source == "unknown":
        reasons.append("target_source_unknown")
    elif actual_basis is None:
        reasons.append("target_source_time_basis_unverified")
    elif _basis_key(actual_basis) != "end":
        reasons.append("target_source_bar_end_required")

    observed_actual_basis = _basis_key(
        actual_bar.get("_bar_timestamp_convention")
        or actual_bar.get("bar_timestamp_convention")
        or actual_bar.get("_timestamp_basis")
    )
    if not observed_actual_basis and actual_basis is None:
        reasons.append("target_bar_time_basis_unverified")
    elif actual_basis and observed_actual_basis != _basis_key(actual_basis):
        reasons.append("target_bar_time_basis_mismatch")

    if prediction.get("target_time_basis") != "next_trading_slot":
        reasons.append("prediction_target_time_basis_unverified")
    if expected_target_at is not None and target_at != expected_target_at:
        reasons.append("prediction_target_clock_mismatch")
    declared_target = _parse_timestamp(prediction.get("target_at"), target_at.tzinfo)
    if declared_target is None or declared_target != target_at:
        reasons.append("prediction_target_timestamp_mismatch")
    actual_stamp = _parse_timestamp(actual_bar.get("date"), target_at.tzinfo)
    if actual_stamp is None or actual_stamp != target_at:
        reasons.append("target_bar_timestamp_mismatch")

    # A correctly timestamped bar is not, by itself, proof that the target
    # label is mature. Require a trusted completeness watermark carried by
    # this exact target bar, scoped to the same security and data version.
    watermark_source = _source_key(actual_bar.get("_completeness_source") or actual_source)
    watermark_state = str(actual_bar.get("_watermark_state") or "").strip().lower()
    watermark_at = _parse_timestamp(actual_bar.get("_complete_through_at"), target_at.tzinfo)
    watermark_evidence = actual_bar.get("_completeness_evidence")
    verified_at, verified_evidence = verified_completeness(
        watermark_source, watermark_state, watermark_at, watermark_evidence,
    )
    if not watermark_state or not watermark_evidence or watermark_at is None:
        reasons.append("target_completeness_watermark_missing")
    else:
        if watermark_source != actual_source:
            reasons.append("target_completeness_source_mismatch")
        if verified_at is None or verified_evidence is None:
            reasons.append("target_completeness_untrusted")
        else:
            if verified_at < target_at:
                reasons.append("target_completeness_before_target")
            if verified_at > current:
                reasons.append("target_completeness_after_review_cutoff")

    completeness_code = str(actual_bar.get("_completeness_code") or "").strip()
    if not completeness_code:
        reasons.append("target_completeness_security_missing")
    elif completeness_code != str(snapshot.get("code") or "").strip():
        reasons.append("target_completeness_security_mismatch")

    completeness_version = str(actual_bar.get("_completeness_version") or "").strip()
    actual_version = str(actual_bar.get("_data_version") or actual_bar.get("data_version") or "").strip()
    if not completeness_version:
        reasons.append("target_completeness_version_missing")
    elif actual_version and completeness_version != actual_version:
        reasons.append("target_completeness_version_mismatch")

    forecast_received = _parse_timestamp(snapshot.get("received_at"), target_at.tzinfo)
    forecast_receipt_origin = str(
        prediction.get("forecast_received_at_origin")
        or snapshot.get("received_at_origin")
        or "unknown"
    ).strip().lower()
    snapshot_as_of = _parse_timestamp(snapshot.get("as_of"), target_at.tzinfo)
    created_at = _parse_timestamp(snapshot.get("created_at"), target_at.tzinfo)
    anchor_at = _parse_timestamp(snapshot.get("anchor_bar_at"), target_at.tzinfo)
    observed_through = _parse_timestamp(snapshot.get("observed_through_at"), target_at.tzinfo)
    if forecast_received is None:
        reasons.append("forecast_receipt_missing")
    else:
        if forecast_receipt_origin not in {"source_reported", "collection_event"}:
            reasons.append(
                "forecast_receipt_local_fallback"
                if forecast_receipt_origin == "local_fallback"
                else "forecast_receipt_origin_unknown"
            )
        if snapshot_as_of is None:
            reasons.append("forecast_as_of_missing")
        elif forecast_received > snapshot_as_of:
            reasons.append("forecast_receipt_after_as_of")
        if created_at is not None and forecast_received > created_at:
            reasons.append("forecast_receipt_after_snapshot_creation")
    forecast_available = _parse_timestamp(prediction.get("forecast_source_available_at"), target_at.tzinfo)
    forecast_available_origin = str(
        prediction.get("forecast_source_available_at_origin") or "unknown"
    ).strip().lower()
    if forecast_available is None:
        reasons.append("forecast_source_available_at_missing")
    else:
        if forecast_available_origin not in {"source_reported", "collection_event"}:
            reasons.append("forecast_source_available_at_origin_unknown")
        if snapshot_as_of is not None and forecast_available > snapshot_as_of:
            reasons.append("forecast_source_available_after_as_of")
    if anchor_at is None:
        reasons.append("forecast_anchor_missing")
    elif observed_through is None:
        reasons.append("forecast_observed_through_missing")
    elif observed_through < anchor_at:
        reasons.append("forecast_input_does_not_reach_anchor")
    if snapshot_as_of is not None and snapshot_as_of >= target_at:
        reasons.append("forecast_as_of_not_before_target")

    source_actual_received = actual_bar.get("_source_received_at") or actual_bar.get("source_received_at")
    actual_receipt_value = source_actual_received or actual_bar.get("_received_at") or actual_bar.get("received_at")
    actual_received = _parse_timestamp(actual_receipt_value, target_at.tzinfo)
    actual_receipt_origin = str(
        ("source_reported" if source_actual_received else None)
        or actual_bar.get("_received_at_origin")
        or actual_bar.get("received_at_origin")
        or "unknown"
    ).strip().lower()
    if actual_received is None:
        reasons.append("target_receipt_missing")
    else:
        if actual_receipt_origin not in {"source_reported", "collection_event"}:
            reasons.append(
                "target_receipt_local_fallback"
                if actual_receipt_origin == "local_fallback"
                else "target_receipt_origin_unknown"
            )
        if actual_received < target_at:
            reasons.append("target_receipt_before_bar_close")
        if actual_received > current:
            reasons.append("target_receipt_after_review_cutoff")

    source_available_value = _first_value(
        actual_bar, "_source_available_at", "source_available_at", "_available_at", "available_at",
    )
    source_available_at = _parse_timestamp(source_available_value, target_at.tzinfo)
    source_available_origin = str(_first_value(
        actual_bar, "_source_available_at_origin", "source_available_at_origin", "_available_at_origin",
    ) or "unknown").strip().lower()
    if source_available_at is None:
        reasons.append("target_source_available_at_missing")
    else:
        if source_available_origin not in {"source_reported", "collection_event"}:
            reasons.append("target_source_available_at_origin_unknown")
        if source_available_at < target_at:
            reasons.append("target_source_available_at_before_bar_close")
        if source_available_at > current:
            reasons.append("target_source_available_at_after_review_cutoff")

    provider_revision = _first_value(actual_bar, "_source_revision", "source_revision", "_revision_id", "revision_id")
    provider_content_hash = _first_value(actual_bar, "_source_content_sha256", "source_content_sha256", "_content_sha256", "content_sha256")

    completeness_received_value = (
        actual_bar.get("_completeness_received_at")
        or actual_bar.get("completeness_received_at")
    )
    completeness_received = _parse_timestamp(
        completeness_received_value or actual_receipt_value, target_at.tzinfo,
    )
    completeness_receipt_origin = str(
        actual_bar.get("_completeness_received_at_origin")
        or actual_bar.get("completeness_received_at_origin")
        or actual_receipt_origin
    ).strip().lower()
    if completeness_received is None:
        reasons.append("target_completeness_receipt_missing")
    else:
        if completeness_receipt_origin not in {"source_reported", "collection_event"}:
            reasons.append(
                "target_completeness_receipt_local_fallback"
                if completeness_receipt_origin == "local_fallback"
                else "target_completeness_receipt_origin_unknown"
            )
        if completeness_received > current:
            reasons.append("target_completeness_receipt_after_review_cutoff")

    for field in ("input_sha256", "feature_sha256", "model_sha256"):
        value = str(snapshot.get(field) or "")
        if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value.lower()):
            reasons.append(f"{field}_missing_or_invalid")
    forecast_policy_version = str(prediction.get("trust_policy_version") or "").strip()
    if forecast_policy_version != TRUST_POLICY_VERSION:
        reasons.append("forecast_trust_policy_version_missing_or_mismatched")

    # Keep reasons deterministic for stable API output and tests.
    reasons = list(dict.fromkeys(reasons))
    return {
        "state": "admitted" if not reasons else "excluded",
        "eligible": not reasons,
        "reasons": reasons,
        "evidence": {
            "forecast_source": forecast_source or None,
            "target_source": actual_source or None,
            "forecast_received_at": snapshot.get("received_at"),
            "forecast_received_at_origin": forecast_receipt_origin,
            "forecast_source_available_at": forecast_available.isoformat() if forecast_available else None,
            "forecast_source_available_at_origin": forecast_available_origin,
            "forecast_source_revision": prediction.get("forecast_source_revision"),
            "forecast_source_content_sha256": prediction.get("forecast_source_content_sha256"),
            "target_received_at": actual_receipt_value,
            "target_received_at_origin": actual_receipt_origin,
            "target_source_available_at": source_available_at.isoformat() if source_available_at else None,
            "target_source_available_at_origin": source_available_origin,
            "target_source_revision": str(provider_revision)[:128] if provider_revision is not None else None,
            "target_source_content_sha256": str(provider_content_hash)[:128] if provider_content_hash is not None else None,
            "trust_policy_version": TRUST_POLICY_VERSION,
            "forecast_trust_policy_version": forecast_policy_version or None,
            "target_bar_timestamp_basis": observed_actual_basis or None,
            "prediction_target_time_basis": prediction.get("target_time_basis"),
            "target_completeness_source": watermark_source or None,
            "target_completeness_state": watermark_state or None,
            "target_complete_through_at": verified_at.isoformat() if verified_at else None,
            "target_completeness_evidence": verified_evidence,
            "target_completeness_code": completeness_code or None,
            "target_completeness_version": completeness_version or None,
            "target_completeness_received_at": completeness_received.isoformat() if completeness_received else None,
            "target_completeness_received_at_origin": completeness_receipt_origin or None,
        },
    }


def verified_completeness(
    source: str | None,
    state: str | None,
    complete_through_at: dt.datetime | None,
    evidence: str | None,
) -> tuple[dt.datetime | None, str | None]:
    """Return a usable completeness claim only for an explicitly trusted source."""
    source_key = str(source or "").strip().lower()
    evidence_text = str(evidence or "").strip()[:256] or None
    if (
        source_key not in TRUSTED_COMPLETENESS_SOURCES
        or state != "complete_verified"
        or not isinstance(complete_through_at, dt.datetime)
        or not evidence_text
    ):
        return None, None
    return complete_through_at, evidence_text
