"""Versioned, read-only response contract for the single-stock first screen."""
from __future__ import annotations

from typing import Any, Mapping


CONTRACT_VERSION = 2
_MODES = {"auto", "historical", "realtime"}


def _price_basis(quote: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(quote, Mapping):
        return {
            "kind": "none",
            "value": None,
            "asof": None,
            "source": None,
            "source_status": "unavailable",
            "usable_for_execution": False,
        }
    return {
        "kind": "quote",
        "value": quote.get("price"),
        "asof": quote.get("quote_date"),
        "source": quote.get("source") or "unknown",
        "source_status": "verified" if quote.get("online_verified") is True else "unverified",
        "usable_for_execution": False,
    }


def build_contract_v2_response(
    *,
    code: str,
    name: str = "",
    mode: str = "auto",
    quote: Mapping[str, Any] | None = None,
    quote_error: str | None = None,
    suite: Mapping[str, Any] | None = None,
    refresh_requested: bool = False,
) -> dict[str, Any]:
    """Build a stable response without inventing historical or live values.

    ``contract=2`` callers use this wrapper only.  A missing quote is never
    replaced by the latest historical close.  The historical local reader is a
    separate implementation step; until it is configured, historical mode
    reports an explicit unavailable status.
    """
    normalized_mode = str(mode or "auto").strip().lower()
    if normalized_mode not in _MODES:
        raise ValueError("mode must be auto, historical, or realtime")
    has_quote = isinstance(quote, Mapping) and quote.get("online_verified") is True
    suite_payload = dict(suite) if isinstance(suite, Mapping) else None
    suite_ready = bool(suite_payload and suite_payload.get("success") is True)

    if has_quote:
        status = "ready" if suite_ready else "partial"
        analysis_mode = "realtime"
        reason_codes: list[str] = [] if suite_ready else ["analysis_payload_partial"]
        status_code = 200
    elif normalized_mode == "realtime":
        status = "unavailable"
        analysis_mode = "realtime"
        reason_codes = ["realtime_quote_unavailable"]
        status_code = 503
    elif normalized_mode == "historical":
        status = "unavailable"
        analysis_mode = "historical"
        reason_codes = ["historical_local_reader_not_configured"]
        status_code = 200
    else:
        status = "data_insufficient"
        analysis_mode = "auto"
        reason_codes = ["realtime_quote_unavailable", "historical_local_reader_not_configured"]
        status_code = 200

    refresh_status = "requested" if refresh_requested else "not_requested"
    return {
        "success": status not in {"unavailable"},
        "contract_version": CONTRACT_VERSION,
        "analysis_mode": analysis_mode,
        "analysis_status": status,
        "analysis_asof": quote.get("quote_date") if has_quote else None,
        "price_basis": _price_basis(quote if has_quote else None),
        "reason_codes": reason_codes,
        "refresh": {"status": refresh_status, "job_id": None},
        "stock": {"code": str(code), "name": str(name or "")},
        "evidence_sections_v1": {
            "direction": {"status": "not_qualified", "value": None, "reason_codes": reason_codes},
            "capital_flow": {"status": "unavailable", "value": None, "reason_codes": ["source_status_unknown"]},
        },
        "analysis": suite_payload,
        "status_code": status_code,
    }


__all__ = ["CONTRACT_VERSION", "build_contract_v2_response"]
