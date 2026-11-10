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


def _historical_price_basis(history: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(history, Mapping):
        return {
            "kind": "none",
            "value": None,
            "asof": None,
            "source": None,
            "source_status": "unavailable",
            "usable_for_execution": False,
        }
    records = history.get("records")
    latest = records[-1] if isinstance(records, list) and records else None
    return {
        "kind": "historical_close",
        "value": latest.get("close") if isinstance(latest, Mapping) else None,
        "asof": history.get("data_as_of"),
        "source": history.get("source_id") or "unknown",
        "source_status": "verified" if history.get("formal_usable_for_prediction") is True else "unverified",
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
    historical: Mapping[str, Any] | None = None,
    refresh_requested: bool = False,
) -> dict[str, Any]:
    """Build a stable response without inventing historical or live values.

    ``contract=2`` callers use this wrapper only.  A missing quote is never
    replaced by the latest historical close.  Historical mode receives an
    explicit result from the local exact-range reader; missing or unverified
    history remains unavailable/not-confirmed instead of being fabricated.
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
    elif normalized_mode in {"auto", "historical"} and isinstance(historical, Mapping):
        history_status = str(historical.get("status") or "unavailable")
        if history_status == "ready":
            status = "ready"
        elif history_status == "not_confirmed":
            status = "not_confirmed"
        else:
            status = "unavailable" if normalized_mode == "historical" else "data_insufficient"
        analysis_mode = "historical"
        reason_codes = (["realtime_quote_unavailable"] if normalized_mode == "auto" else [])
        reason_codes.extend(str(item) for item in historical.get("reason_codes", []) if item)
        status_code = 200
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

    # V2 GET is strictly read-only: it never queues or executes a refresh.
    # Keep the caller's request visible without implying that a job was created.
    refresh_status = "ignored_read_only" if refresh_requested else "not_requested"
    is_historical = (
        normalized_mode in {"auto", "historical"}
        and isinstance(historical, Mapping)
        and analysis_mode == "historical"
    )
    return {
        "success": status not in {"unavailable"},
        "contract_version": CONTRACT_VERSION,
        "analysis_mode": analysis_mode,
        "analysis_status": status,
        "analysis_asof": (
            quote.get("quote_date") if has_quote else
            historical.get("data_as_of") if is_historical else None
        ),
        "price_basis": (
            _price_basis(quote) if has_quote else
            _historical_price_basis(historical) if is_historical else
            _price_basis(None)
        ),
        "reason_codes": reason_codes,
        "refresh": {"status": refresh_status, "job_id": None},
        "stock": {"code": str(code), "name": str(name or "")},
        "evidence_sections_v1": {
            "direction": {"status": "not_qualified", "value": None, "reason_codes": reason_codes},
            "capital_flow": {"status": "unavailable", "value": None, "reason_codes": ["source_status_unknown"]},
        },
        "analysis": suite_payload,
        "history": dict(historical) if is_historical else None,
        "status_code": status_code,
    }


__all__ = ["CONTRACT_VERSION", "build_contract_v2_response"]
