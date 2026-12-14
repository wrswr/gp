"""P4a orchestration for current and retrospective daily review requests.

The service only coordinates injected market data, the frozen P1 contract,
P2 factors, P3 forecast calculation and P3 snapshot storage. It does not
perform network, model-provider, calendar-table, or UI work itself.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import re
from typing import Any, Callable

from analysis.daily_forecast_service import DailyForecastService
from analysis.factors.daily import compute_daily_factors
from analysis.quant_contracts import build_kline_input_contract
from data_store.daily_forecast_repo import DailyForecastRepository, sha256_json
from webui.services.analysis_jobs import normalize_stock_codes
from webui.services.daily_forecast_application_service import _baseline_model_ref


_FORECAST_ID_RE = re.compile(r"^dfv1-[0-9a-f]{64}$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
_MODEL_IDS = {"zero-return-b0-v1", "legacy-drift-b1-v1"}
logger = logging.getLogger(__name__)


def _candidate_unavailable(
    reason: str, *, batch_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = {"status": "unavailable", "reason": reason, "formal_chain_touched": False}
    if batch_context is not None:
        result["batch_context"] = batch_context
    return result


_SAFE_FETCH_ERROR_CODES = frozenset({
    "kline_fetch_failed",
    "kline_fetcher_return_contract_invalid",
    "kline_payload_unavailable",
})


class ReviewRequestError(ValueError):
    """A client request does not satisfy the P4a API contract."""

    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


class ReviewOrchestrationService:
    """Coordinate a single review request using injected, testable seams."""

    def __init__(
        self,
        kline_fetcher: Callable[..., Any],
        daily_forecast_service: DailyForecastService,
        repository: DailyForecastRepository,
        clock: Callable[[], datetime] | None = None,
        calendar_supplier: Callable[..., dict[str, Any] | None] | None = None,
        factor_calculator: Callable[..., dict[str, Any]] | None = None,
        candidate_model_snapshot_id: str | None = None,
        candidate_model_loader: Callable[[str, str], tuple[dict[str, Any] | None, str | None]] | None = None,
        candidate_archiver: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        if not callable(kline_fetcher):
            raise TypeError("kline_fetcher_required")
        self.kline_fetcher = kline_fetcher
        self.daily_forecast_service = daily_forecast_service
        self.repository = repository
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.calendar_supplier = calendar_supplier
        self.factor_calculator = factor_calculator or compute_daily_factors
        self.candidate_model_snapshot_id = (
            candidate_model_snapshot_id.strip()
            if isinstance(candidate_model_snapshot_id, str) and candidate_model_snapshot_id.strip()
            else None
        )
        self.candidate_model_loader = candidate_model_loader
        self.candidate_archiver = candidate_archiver

    def _now(self) -> datetime:
        value = self.clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise RuntimeError("clock_must_return_timezone_aware_datetime")
        return value

    @staticmethod
    def _parse_request(request: Any) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise ReviewRequestError("request_must_be_object")
        codes = normalize_stock_codes([request.get("code")])
        if not codes:
            raise ReviewRequestError("invalid_stock_code")
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id.strip()):
            raise ReviewRequestError("invalid_request_id")
        mode = request.get("mode")
        if not isinstance(mode, str) or mode not in {"current", "historical"}:
            raise ReviewRequestError("invalid_mode")
        model_id = request.get("model_id") or "zero-return-b0-v1"
        if not isinstance(model_id, str) or model_id.strip() not in _MODEL_IDS:
            raise ReviewRequestError("unsupported_model_id")
        model_id = model_id.strip()
        anchor_date = request.get("anchor_date")
        if mode == "historical":
            if not isinstance(anchor_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", anchor_date):
                raise ReviewRequestError("historical_anchor_date_required")
            if request.get("history_start") not in (None, "") or request.get("history_end") not in (None, ""):
                raise ReviewRequestError("historical_range_not_supported_use_anchor_date")
            try:
                if datetime.strptime(anchor_date, "%Y-%m-%d").date().isoformat() != anchor_date:
                    raise ValueError
            except ValueError as exc:
                raise ReviewRequestError("invalid_anchor_date") from exc
        elif anchor_date not in (None, ""):
            raise ReviewRequestError("anchor_date_only_valid_for_historical_mode")
        exchange = request.get("exchange")
        if exchange not in (None, ""):
            if not isinstance(exchange, str) or exchange.strip().upper() not in {"SSE", "SZSE", "BSE"}:
                raise ReviewRequestError("unsupported_exchange")
            exchange = exchange.strip().upper()
        else:
            # SH/SZ main-board codes have a deterministic exchange prefix.
            # Batch review requests often omit exchange because the roster has
            # already passed the SH/SZ main-board and non-ST universe gate.
            # Resolve that identity here so the forecast chain does not turn a
            # verified daily range into identity_unconfirmed.
            code = codes[0]
            if code.startswith("6"):
                exchange = "SSE"
            elif code.startswith("0"):
                exchange = "SZSE"
            else:
                exchange = None
        batch_context = request.get("batch_context")
        if batch_context is not None:
            required_context_fields = {
                "cohort_id", "slot_id", "attempt_id", "target_version",
                "candidate_model_snapshot_id",
            }
            freeze_field = "market_input_freeze"
            freeze_context = (
                batch_context.get(freeze_field)
                if isinstance(batch_context, dict) else None
            )
            has_freeze_context = freeze_field in batch_context if isinstance(batch_context, dict) else False
            if (not isinstance(batch_context, dict)
                    or set(batch_context) not in (required_context_fields,
                                                  required_context_fields | {freeze_field})):
                raise ReviewRequestError("invalid_batch_context")
            cohort_id = batch_context.get("cohort_id")
            slot_id = batch_context.get("slot_id")
            attempt_id = batch_context.get("attempt_id")
            target_version = batch_context.get("target_version")
            candidate_model_snapshot_id = batch_context.get("candidate_model_snapshot_id")
            if (not isinstance(cohort_id, str) or not cohort_id.strip() or len(cohort_id) > 200
                    or not isinstance(slot_id, str) or not re.fullmatch(r"[0-9a-f]{64}", slot_id)
                    or not isinstance(attempt_id, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt_id)
                    or not isinstance(target_version, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", target_version)
                    or (candidate_model_snapshot_id is not None
                        and (not isinstance(candidate_model_snapshot_id, str)
                             or not re.fullmatch(r"[0-9a-f]{64}", candidate_model_snapshot_id)))):
                raise ReviewRequestError("invalid_batch_context_identity")
            expected_slot_id = sha256_json({
                "cohort_id": cohort_id, "code": codes[0],
                "target_version": target_version,
                "candidate_model_snapshot_id": candidate_model_snapshot_id,
            })
            normalized_freeze = None
            if has_freeze_context:
                if not isinstance(freeze_context, dict) or set(freeze_context) != {
                    "observation_cutoff_at", "trade_date", "market_input_ref",
                }:
                    raise ReviewRequestError("invalid_batch_market_input_freeze")
                market_ref = freeze_context.get("market_input_ref")
                try:
                    from webui.services.daily_review_batch_service import DailyReviewBatchService
                    valid_market_ref = DailyReviewBatchService._valid_market_input_ref(
                        codes[0], market_ref,
                    )
                    cutoff = datetime.fromisoformat(
                        str(freeze_context.get("observation_cutoff_at") or "").replace("Z", "+00:00")
                    )
                except (ValueError, TypeError):
                    valid_market_ref = False
                    cutoff = None
                if (not valid_market_ref or cutoff is None or cutoff.tzinfo is None
                        or cutoff.utcoffset() is None
                        or cutoff.isoformat() != market_ref.get("observation_cutoff_at")
                        or freeze_context.get("trade_date") != market_ref.get("trade_date")):
                    raise ReviewRequestError("invalid_batch_market_input_freeze")
                expected_slot_id = sha256_json({
                    "cohort_id": cohort_id, "code": codes[0],
                    "target_version": target_version,
                    "candidate_model_snapshot_id": candidate_model_snapshot_id,
                    "market_input_sha256": market_ref["input_sha256"],
                })
                normalized_freeze = {
                    "observation_cutoff_at": cutoff.isoformat(),
                    "trade_date": market_ref["trade_date"],
                    "market_input_ref": market_ref,
                }
            expected_request_id = "batch-" + sha256_json({
                "unit_id": slot_id, "attempt_id": attempt_id,
            })
            if slot_id != expected_slot_id or request_id.strip() != expected_request_id:
                raise ReviewRequestError("batch_context_binding_mismatch")
            batch_context = {
                "cohort_id": cohort_id.strip(), "slot_id": slot_id,
                "attempt_id": attempt_id, "target_version": target_version,
                "candidate_model_snapshot_id": candidate_model_snapshot_id,
            }
            if normalized_freeze is not None:
                batch_context[freeze_field] = normalized_freeze
        return {
            "code": codes[0],
            "request_id": request_id.strip(),
            "mode": mode,
            "model_id": model_id,
            "anchor_date": anchor_date if mode == "historical" else None,
            "exchange": exchange,
            "batch_context": batch_context,
        }

    @staticmethod
    def _provider_request_state(payload: Any, contract: Any) -> str:
        if not isinstance(payload, dict):
            return "unknown"
        gap = payload.get("gap_status")
        if not gap and isinstance(contract, dict):
            gap = contract.get("existing_gap_status")
        if gap in {
            "unknown_expected_timeline", "blocked_no_range_capability",
            "blocked_provider_capability_incomplete", "blocked_source_rights",
        }:
            return "not_attempted"
        coverage = payload.get("range_coverage")
        if isinstance(coverage, dict) and coverage.get("latest_refreshed") is True:
            return "attempted"
        return "unknown"

    @staticmethod
    def _record_date(row: Any) -> str | None:
        if not isinstance(row, dict):
            return None
        raw = next((row.get(key) for key in ("date", "timestamp", "timestamps", "datetime")
                    if row.get(key) not in (None, "")), None)
        if raw is None:
            return None
        text = str(raw).strip().replace("T", " ")
        return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", text) else None

    @staticmethod
    def _historical_dates_are_unambiguous(records: list[Any]) -> bool:
        for row in records:
            if not isinstance(row, dict):
                return False
            values = [row.get(key) for key in ("date", "timestamp", "timestamps", "datetime")
                      if row.get(key) not in (None, "")]
            if not values:
                return False
            normalized: set[str] = set()
            for value in values:
                text = str(value).strip().replace("T", " ")
                if not re.match(r"^\d{4}-\d{2}-\d{2}(?:$| )", text):
                    return False
                day = text[:10]
                try:
                    if datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day:
                        return False
                except ValueError:
                    return False
                normalized.add(day)
            if len(normalized) != 1:
                return False
        return True

    @staticmethod
    def _contract_summary(contract: Any) -> dict[str, Any] | None:
        if not isinstance(contract, dict):
            return None
        keys = (
            "schema_version", "code", "frequency", "purpose", "request_at",
            "received_at", "last_bar_at", "data_as_of", "source", "source_label",
            "price_adjustment", "price_adjustment_evidence", "price_adjustment_evidence_ref",
            "source_observation_refs", "source_lineage_sha256",
            "input_hash", "record_count",
            "valid_record_count", "invalid_record_count", "data_status", "analysis_allowed",
            "analysis_scope", "completeness", "reason_codes", "provisional",
            "quote_overlay_applied",
        )
        return {key: contract.get(key) for key in keys}

    def _fetch(self, code: str, mode: str, batch_context: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, Any]:
        kwargs = {
            "period": "daily",
            "limit": 500,
            "force_refresh": (mode == "current"),
            "purpose": "current_review" if mode == "current" else "display_history",
        }
        freeze = batch_context.get("market_input_freeze") if isinstance(batch_context, dict) else None
        if isinstance(freeze, dict):
            kwargs["observation_cutoff_at"] = freeze.get("observation_cutoff_at")
            kwargs["expected_trade_date"] = freeze.get("trade_date")
        try:
            result = self.kline_fetcher(code, **kwargs)
        except Exception as exc:  # provider errors become explicit data status
            return None, exc
        if not isinstance(result, tuple) or len(result) != 2:
            return None, "kline_fetcher_return_contract_invalid"
        payload, error = result
        return (payload if isinstance(payload, dict) else None), error

    @staticmethod
    def _reason_text(error: Any) -> str | None:
        if error in (None, ""):
            return None
        candidates = (
            getattr(error, "error_code", None),
            getattr(error, "state", None),
            error if isinstance(error, str) else None,
        )
        for candidate in candidates:
            if isinstance(candidate, str):
                normalized = candidate.strip().lower()
                if normalized in _SAFE_FETCH_ERROR_CODES:
                    return normalized
        return "kline_fetch_failed"

    def _calendar(self, code: str, exchange: str, anchor_date: str,
                  generated_at: datetime) -> dict[str, Any] | None:
        if self.calendar_supplier is None or exchange not in {"SSE", "SZSE", "BSE"}:
            return None
        try:
            result = self.calendar_supplier(
                code=code,
                exchange=exchange,
                anchor_date=anchor_date,
                generated_at=generated_at,
            )
        except Exception:
            return None
        return result if isinstance(result, dict) else None

    def run_review(self, request: Any) -> dict[str, Any]:
        parsed = self._parse_request(request)
        batch_context = parsed.get("batch_context")
        if (batch_context is not None
                and batch_context.get("candidate_model_snapshot_id") != self.candidate_model_snapshot_id):
            raise ReviewRequestError("batch_candidate_model_binding_mismatch")
        generated_dt = self._now()
        generated_at = generated_dt.isoformat()
        code = parsed["code"]
        mode = parsed["mode"]
        model_ref = _baseline_model_ref(
            "B0" if parsed["model_id"] == "zero-return-b0-v1" else "B1"
        )
        exchange_identity_status = (
            "code_prefix_verified" if parsed["exchange"] else "unknown"
        )
        identity_validation = "verified" if parsed["exchange"] else "unknown"
        payload, fetch_error = self._fetch(code, mode, batch_context)
        fetcher_invoked = True
        if payload is None:
            reason = self._reason_text(fetch_error) or "kline_payload_unavailable"
            return {
                "success": False,
                "request_id": parsed["request_id"], "code": code, "mode": mode,
                "exchange_identity_status": exchange_identity_status,
                "identity_validation": identity_validation,
                "generated_at": generated_at, "validation_status": "unavailable",
                "data_status": "unavailable", "reason_codes": [reason],
                "input_ref": None, "review": {"quant_evidence": None},
                "daily_forecast": None,
                "candidate_diagnostics": _candidate_unavailable(
                    reason, batch_context=batch_context,
                ),
                "batch_context": batch_context,
                "fetcher_invoked": fetcher_invoked,
                "provider_request_state": "unknown",
                "gate_state": "fetch_failed",
                "gap_status": None,
                "origin_mode": "prospective" if mode == "current" else "retrospective_reconstruction",
                "reconstructed": mode == "historical",
                "persistence": {"status": "not_attempted"},
            }

        records = payload.get("records") if isinstance(payload.get("records"), list) else None
        scheduled_source_ref = {
            "source_id": payload.get("source_id"),
            "snapshot_ids": list(payload.get("source_snapshot_ids") or []),
            "snapshot_by_date": dict(payload.get("source_snapshot_by_date") or {}),
            "snapshot_created_at_by_date": dict(payload.get("source_snapshot_created_at_by_date") or {}),
            "snapshot_input_sha256_by_date": dict(
                payload.get("source_snapshot_input_sha256_by_date") or {}
            ),
        } if mode == "current" and payload.get("source") == "eod_snapshot" else None
        contract = payload.get("input_contract")
        if not isinstance(contract, dict):
            contract = build_kline_input_contract(payload, request_at=generated_dt)
        else:
            contract = dict(contract)
        market_freeze = (
            batch_context.get("market_input_freeze")
            if isinstance(batch_context, dict) else None
        )
        if isinstance(market_freeze, dict):
            expected_market_ref = market_freeze.get("market_input_ref")
            actual_market_ref = payload.get("market_input_ref")
            try:
                from webui.services.daily_review_batch_service import DailyReviewBatchService
                actual_ref_valid = DailyReviewBatchService._valid_market_input_ref(
                    code, actual_market_ref,
                )
            except Exception:
                actual_ref_valid = False
            actual_market_hash = None
            actual_trade_date = self._record_date(records[-1]) if records else None
            try:
                import pandas as pd
                from data_store.data_coverage_repo import payload_sha256
                frozen_frame = pd.DataFrame(records or [])
                if "date" in frozen_frame.columns and "timestamps" not in frozen_frame.columns:
                    frozen_frame = frozen_frame.rename(columns={"date": "timestamps"})
                actual_market_hash = payload_sha256(frozen_frame)
            except (TypeError, ValueError, KeyError):
                actual_market_hash = None
            ref_matches = (
                actual_ref_valid
                and sha256_json(actual_market_ref) == sha256_json(expected_market_ref)
                and actual_market_hash == expected_market_ref.get("input_sha256")
                and market_freeze.get("trade_date") == expected_market_ref.get("trade_date")
                and contract.get("source") == expected_market_ref.get("source")
                and contract.get("price_adjustment") == expected_market_ref.get("adjustment_mode")
                and contract.get("price_adjustment_evidence") == expected_market_ref.get("basis_reference")
                and contract.get("data_as_of") == expected_market_ref.get("trade_date")
                and actual_trade_date == expected_market_ref.get("trade_date")
            )
            if not ref_matches:
                reason = "batch_market_input_ref_mismatch"
                return {
                    "success": False,
                    "request_id": parsed["request_id"], "code": code, "mode": mode,
                    "exchange_identity_status": exchange_identity_status,
                    "identity_validation": identity_validation,
                    "generated_at": generated_at, "validation_status": "unavailable",
                    "data_status": "unavailable", "reason_codes": [reason],
                    "input_ref": self._contract_summary(contract),
                    "market_input_ref": actual_market_ref if isinstance(actual_market_ref, dict) else None,
                    "review": {"quant_evidence": None}, "daily_forecast": None,
                    "candidate_diagnostics": _candidate_unavailable(
                        reason, batch_context=batch_context,
                    ),
                    "batch_context": batch_context,
                    "fetcher_invoked": fetcher_invoked,
                    "provider_request_state": "not_attempted",
                    "gate_state": "batch_input_identity_mismatch",
                    "gap_status": payload.get("gap_status"),
                    "origin_mode": "prospective", "reconstructed": False,
                    "persistence": {"status": "not_attempted"},
                }
        provider_request_state = self._provider_request_state(payload, contract)
        raw_reasons = contract.get("reason_codes")
        reasons = set(item for item in raw_reasons if isinstance(item, str)) if isinstance(raw_reasons, list) else set()
        if fetch_error:
            reason = self._reason_text(fetch_error)
            if reason:
                reasons.add(reason)
        if payload.get("available") is False:
            if isinstance(raw_reasons, list):
                reasons.update(item for item in raw_reasons if isinstance(item, str))
            if not reasons:
                reasons.add("kline_payload_unavailable")
        if records is None:
            reasons.add("records_missing_or_invalid_type")

        if mode == "historical" and records is not None:
            anchor_date = parsed["anchor_date"]
            if not self._historical_dates_are_unambiguous(records):
                reasons.add("historical_record_date_invalid_or_ambiguous")
                return {
                    "success": False,
                    "request_id": parsed["request_id"], "code": code, "mode": mode,
                    "exchange_identity_status": exchange_identity_status,
                    "identity_validation": identity_validation,
                    "generated_at": generated_at, "validation_status": "unavailable",
                    "data_status": "unavailable", "reason_codes": sorted(reasons),
                    "input_ref": self._contract_summary(contract),
                    "review": {"quant_evidence": None}, "daily_forecast": None,
                    "candidate_diagnostics": _candidate_unavailable(
                        "historical_record_date_invalid_or_ambiguous",
                        batch_context=batch_context,
                    ),
                    "batch_context": batch_context,
                    "origin_mode": "retrospective_reconstruction", "reconstructed": True,
                    "fetcher_invoked": fetcher_invoked,
                    "provider_request_state": provider_request_state,
                    "gate_state": "data_unavailable",
                    "gap_status": payload.get("gap_status") or contract.get("existing_gap_status"),
                    "persistence": {"status": "not_attempted"},
                }
            sliced = [row for row in records
                      if self._record_date(row) <= anchor_date]
            if not sliced or self._record_date(sliced[-1]) != anchor_date:
                reasons.add("historical_anchor_not_present_in_records")
                return {
                    "success": False,
                    "request_id": parsed["request_id"], "code": code, "mode": mode,
                    "exchange_identity_status": exchange_identity_status,
                    "identity_validation": identity_validation,
                    "generated_at": generated_at, "validation_status": "unavailable",
                    "data_status": "unavailable", "reason_codes": sorted(reasons),
                    "input_ref": self._contract_summary(contract),
                    "review": {"quant_evidence": None}, "daily_forecast": None,
                    "candidate_diagnostics": _candidate_unavailable(
                        "historical_anchor_not_present_in_records",
                        batch_context=batch_context,
                    ),
                    "batch_context": batch_context,
                    "origin_mode": "retrospective_reconstruction", "reconstructed": True,
                    "fetcher_invoked": fetcher_invoked,
                    "provider_request_state": provider_request_state,
                    "gate_state": "data_unavailable",
                    "gap_status": payload.get("gap_status") or contract.get("existing_gap_status"),
                    "persistence": {"status": "not_attempted"},
                }
            # Rebuild P1's canonical subset identity from the original payload
            # evidence. Never edit count/hash on the full-window contract.
            historical_payload = dict(payload)
            historical_payload["records"] = sliced
            historical_payload["purpose"] = "display_history"
            if historical_payload.get("source") in (None, ""):
                historical_payload["source"] = contract.get("source_label") or contract.get("source")
            if historical_payload.get("price_adjustment") in (None, ""):
                historical_payload["price_adjustment"] = contract.get("price_adjustment")
            if "adjustment_contract" not in historical_payload and contract.get("price_adjustment_evidence"):
                historical_payload["adjustment_contract"] = {
                    "adjustment_mode": contract.get("price_adjustment"),
                    "basis_reference": contract.get("price_adjustment_evidence"),
                }
            if "received_at" not in historical_payload:
                historical_payload["received_at"] = contract.get("received_at")
            if "provisional" not in historical_payload:
                historical_payload["provisional"] = contract.get("provisional")
            contract = build_kline_input_contract(historical_payload, request_at=generated_dt)
            records = sliced
            rebuilt_reasons = contract.get("reason_codes")
            if isinstance(rebuilt_reasons, list):
                reasons.update(item for item in rebuilt_reasons if isinstance(item, str))
            origin_mode = "retrospective_reconstruction"
        else:
            origin_mode = "prospective" if mode == "current" else "retrospective_reconstruction"
            if mode == "current":
                anchor = contract.get("last_bar_at") if isinstance(contract, dict) else None
                anchor_date = self._record_date({"date": anchor}) if anchor else None

        data_status = contract.get("data_status") if isinstance(contract, dict) else "unavailable"
        if payload.get("available") is False or fetch_error:
            data_status = "unavailable"
        if records is None or not records:
            data_status = "unavailable" if payload.get("available") is False else "invalid"

        p1_current_blocked = mode == "current" and contract.get("analysis_allowed") is not True
        contract_reasons = contract.get("reason_codes")
        forecast_input_blocked = (
            mode == "current"
            and isinstance(contract_reasons, list)
            and any(code in {"records_provisional", "price_adjustment_unknown"}
                    for code in contract_reasons)
        )
        quant_evidence = None
        factor_calculation_failed = False
        if records and data_status == "available" and not p1_current_blocked:
            try:
                quant_evidence = self.factor_calculator(records, input_contract=contract)
            except Exception:
                factor_calculation_failed = True
        snapshot = None
        persistence = {"status": "not_attempted"}
        validation_status = "valid"
        if data_status != "available":
            validation_status = "unavailable"
        elif p1_current_blocked:
            validation_status = "blocked"
            current_reasons = contract.get("reason_codes")
            if isinstance(current_reasons, list):
                reasons.update(item for item in current_reasons if isinstance(item, str))
            reasons.add("current_review_p1_qualification_not_satisfied")
        elif factor_calculation_failed:
            validation_status = "unavailable"
            reasons.add("factor_calculation_failed")
        elif forecast_input_blocked:
            validation_status = "unavailable"
            reasons.add("forecast_input_not_applicable")
        elif parsed["exchange"] is None:
            validation_status = "unavailable"
            reasons.add("identity_unconfirmed")
            unavailable_horizons = [
                {
                    "horizon_sessions": horizon,
                    "target_date": None,
                    "target_resolution": "unconfirmed",
                    "point_return": None,
                    "point_price": None,
                    "lower_scenario": None,
                    "upper_scenario": None,
                    "interval": None,
                    "availability": "unavailable",
                    "reason_codes": ["identity_unconfirmed"],
                    "label_state": "pending",
                }
                for horizon in (1, 2, 3)
            ]
            snapshot = {
                "forecast_id": None,
                "request_id": parsed["request_id"],
                "code": code,
                "exchange": None,
                "origin_mode": origin_mode,
                "generated_at": generated_at,
                "analysis_as_of": (
                    anchor_date if mode == "historical"
                    else contract.get("data_as_of") or anchor_date
                ),
                "data_status": "unavailable",
                "reason_codes": ["identity_unconfirmed"],
                "anchor": {"date": anchor_date, "price": None},
                "input_ref": self._contract_summary(contract),
                "model_ref": model_ref,
                "target_contract": {
                    "target_resolution": "unconfirmed",
                    "target_dates": [None, None, None],
                },
                "identity_validation": "unknown",
                "horizon_results": unavailable_horizons,
            }
        elif anchor_date is None:
            validation_status = "unavailable"
            reasons.add("anchor_date_unavailable")
        else:
            input_snapshot = {
                "code": code,
                "exchange": parsed["exchange"] or "unknown",
                "exchange_identity_status": exchange_identity_status,
                "anchor_date": anchor_date,
                "records": records,
                "origin_mode": origin_mode,
                "analysis_as_of": (
                    anchor_date if mode == "historical"
                    else contract.get("data_as_of") or anchor_date
                ),
                "input_contract": contract,
                "batch_context": batch_context,
                "market_input_freeze": market_freeze,
                "market_input_ref": (
                    market_freeze.get("market_input_ref")
                    if isinstance(market_freeze, dict) else None
                ),
            }
            calendar_ref = self._calendar(
                code, input_snapshot["exchange"], anchor_date, generated_dt
            )
            if calendar_ref is None:
                validation_status = "unavailable"
                reasons.add("target_calendar_unconfirmed")
            else:
                try:
                    snapshot = self.daily_forecast_service.predict(
                        input_snapshot,
                        model_ref,
                        generated_at=generated_at,
                        request_id=parsed["request_id"],
                        calendar_ref=calendar_ref,
                    )
                except Exception:
                    validation_status = "unavailable"
                    # Keep provider/runtime details out of the public contract.
                    # The caller can distinguish this from a normal admission or
                    # evidence block without learning implementation internals.
                    reasons.add("forecast_generation_failed")
                else:
                    reasons.update(item for item in snapshot.get("reason_codes", []) if isinstance(item, str))
                    if snapshot.get("data_status") == "unavailable":
                        validation_status = "unavailable"
                    try:
                        snapshot = self.repository.create_forecast(snapshot)
                        persistence = {"status": "saved"}
                    except Exception:
                        persistence = {"status": "persistence_failed", "reason_code": "forecast_persistence_failed"}
                        validation_status = "persistence_failed"
                        reasons.add("forecast_persistence_failed")

        if persistence.get("status") == "persistence_failed":
            gate_state = "persistence_failed"
        elif "target_calendar_unconfirmed" in reasons:
            gate_state = "target_calendar_unavailable"
        elif factor_calculation_failed:
            gate_state = "factor_calculation_failed"
        elif p1_current_blocked:
            gate_state = "gate_blocked"
        elif fetch_error or payload.get("available") is False:
            gate_state = "fetch_failed"
        elif (
            data_status == "available"
            and (validation_status == "unavailable" or (
                snapshot is not None and snapshot.get("data_status") == "unavailable"
            ))
        ):
            gate_state = "model_not_applicable"
        elif data_status != "available":
            gate_state = "data_unavailable"
        else:
            gate_state = "admitted"

        if mode == "historical":
            candidate_diagnostics = _candidate_unavailable("historical_candidate_requires_point_in_time_snapshot")
        elif gate_state != "admitted":
            candidate_diagnostics = _candidate_unavailable(gate_state)
        else:
            candidate_diagnostics = _candidate_unavailable("completed_daily_bars_unconfirmed")
        candidate_cutoff_issue = None
        if mode == "current" and gate_state == "admitted" and payload.get("source") == "eod_snapshot":
            created_by_date = payload.get("source_snapshot_created_at_by_date")
            for bar in records or []:
                day = str(bar.get("date") or "")[:10]
                raw_stamp = created_by_date.get(day) if isinstance(created_by_date, dict) else None
                try:
                    stamp = datetime.fromisoformat(raw_stamp.replace("Z", "+00:00"))
                    if stamp.utcoffset() is None:
                        raise ValueError("snapshot timestamp requires timezone")
                except (ValueError, AttributeError):
                    candidate_cutoff_issue = "scheduled_snapshot_availability_unconfirmed"
                    break
                if stamp > generated_dt:
                    candidate_cutoff_issue = "scheduled_snapshot_after_review_cutoff"
                    break
        if candidate_cutoff_issue:
            candidate_diagnostics = _candidate_unavailable(candidate_cutoff_issue)
        elif mode == "current" and gate_state == "admitted" and contract.get("provisional") is False:
            # Compare against the same server-validated bars at observation time.
            # A date-only history cutoff cannot establish a historical observation instant.
            try:
                from research.knowledge_graph.forecast import build_daily_research_candidates
                candidate_anchor_at = (
                    market_freeze.get("observation_cutoff_at")
                    if isinstance(market_freeze, dict) else generated_at
                )

                candidate_model = None
                candidate_model_issue = None
                if self.candidate_model_snapshot_id is not None:
                    if self.candidate_model_loader is None:
                        candidate_model_issue = "candidate_model_loader_not_configured"
                    else:
                        try:
                            candidate_model, candidate_model_issue = self.candidate_model_loader(
                                self.candidate_model_snapshot_id, candidate_anchor_at,
                            )
                        except Exception:
                            logger.exception(
                                "Candidate model resolution failed for request %s",
                                parsed["request_id"],
                            )
                            candidate_model_issue = "candidate_model_snapshot_load_failed"
                        if candidate_model_issue is None and (
                            not isinstance(candidate_model, dict)
                            or candidate_model.get("weight_snapshot_id") != self.candidate_model_snapshot_id
                        ):
                            candidate_model = None
                            candidate_model_issue = "candidate_model_snapshot_identity_mismatch"

                candidate_diagnostics = build_daily_research_candidates(
                    {**input_snapshot, "scheduled_source_ref": scheduled_source_ref,
                     "candidate": {"provisional": False}},
                    request_id=parsed["request_id"], generated_at=generated_at,
                    anchor_at=candidate_anchor_at, calendar_ref=calendar_ref,
                    candidate_model=candidate_model,
                )
                if candidate_model_issue is not None and isinstance(candidate_diagnostics, dict):
                    candidate_diagnostics = dict(candidate_diagnostics)
                    candidate_diagnostics["factor_model_score"] = {
                        "status": "unavailable", "reason": candidate_model_issue,
                        "requested_model_snapshot_id": self.candidate_model_snapshot_id,
                        "probability": None, "direction": "unknown",
                        "calibration_status": "unknown",
                    }
                    reason_codes = candidate_diagnostics.get("overall_reason_codes")
                    reason_codes = reason_codes if isinstance(reason_codes, list) else []
                    candidate_diagnostics["overall_reason_codes"] = sorted(set(
                        [item for item in reason_codes if isinstance(item, str)]
                        + [candidate_model_issue]
                    ))
            except Exception:
                logger.exception("Daily candidate diagnostics failed for request %s", parsed["request_id"])
                candidate_diagnostics = _candidate_unavailable("candidate_diagnostics_failed")

        knowledge_graph_archive = {"status": "not_attempted", "reason": "candidate_input_not_admitted"}
        if (self.candidate_archiver is not None and mode == "current" and gate_state == "admitted"
                and candidate_cutoff_issue is None and contract.get("provisional") is False):
            if self.candidate_model_snapshot_id is None:
                # Retrieval/archive work cannot produce an evaluated candidate
                # without a bound candidate model. Keep the missing-model state
                # explicit and avoid a synchronous semantic search that cannot
                # affect the score or the five-session frequency.
                knowledge_graph_archive = {
                    "status": "not_configured",
                    "reason": "candidate_model_snapshot_not_supplied",
                }
            else:
                try:
                    knowledge_graph_archive = self.candidate_archiver(
                        input_snapshot={**input_snapshot, "scheduled_source_ref": scheduled_source_ref,
                                        "candidate": {"provisional": False}},
                        request_id=parsed["request_id"], generated_at=generated_at,
                        calendar_ref=calendar_ref,
                        candidate_model_snapshot_id=self.candidate_model_snapshot_id,
                        batch_context=batch_context,
                    )
                    if not isinstance(knowledge_graph_archive, dict):
                        raise ValueError("candidate_archive_response_invalid")
                except Exception:
                    logger.exception("Knowledge candidate archive failed for %s", parsed["request_id"])
                    knowledge_graph_archive = {"status": "failed", "reason": "candidate_archive_failed"}
        elif self.candidate_archiver is None:
            knowledge_graph_archive = {"status": "not_configured"}
        candidate_diagnostics = dict(candidate_diagnostics or {})
        candidate_diagnostics["knowledge_graph_archive"] = knowledge_graph_archive

        if batch_context is not None:
            candidate_diagnostics = dict(candidate_diagnostics or {})
            candidate_diagnostics["batch_context"] = batch_context

        candidate_persistence = {"status": "not_saved", "reason": "forecast_not_saved"}
        if snapshot is not None and persistence.get("status") == "saved":
            event = {
                "event_type": "candidate_diagnostics",
                "request_id": parsed["request_id"],
                "generated_at": generated_at,
                "diagnostics": candidate_diagnostics,
                "batch_context": batch_context,
                "forecast_id": snapshot["forecast_id"],
                "review_input_ref": self._contract_summary(contract),
                "scheduled_source_ref": scheduled_source_ref,
                "target_contract": snapshot.get("target_contract"),
            }
            event["event_id"] = "candidate-" + sha256_json(event)
            try:
                receipt = self.repository.append_status(snapshot["forecast_id"], event)
                candidate_persistence = {
                    **receipt, "forecast_id": snapshot["forecast_id"],
                    "write_status": receipt.get("status"), "status": "saved",
                }
            except Exception:
                logger.exception("Candidate diagnostics persistence failed for request %s", parsed["request_id"])
                candidate_persistence = {"status": "failed", "reason": "candidate_diagnostics_persistence_failed"}

        return {
            "success": (
                data_status == "available"
                and not p1_current_blocked
                and snapshot is not None
                and snapshot.get("data_status") == "available"
                and persistence.get("status") == "saved"
            ),
            "request_id": parsed["request_id"],
            "code": code,
            "mode": mode,
            "exchange_identity_status": exchange_identity_status,
            "identity_validation": identity_validation,
            "generated_at": generated_at,
            "validation_status": validation_status,
            "data_status": data_status,
            "reason_codes": sorted(reasons),
            "input_ref": self._contract_summary(contract),
            "review": {"quant_evidence": quant_evidence},
            "daily_forecast": snapshot,
            "candidate_diagnostics": candidate_diagnostics,
            "batch_context": batch_context,
            "candidate_persistence": candidate_persistence,
            "origin_mode": origin_mode,
            "reconstructed": origin_mode == "retrospective_reconstruction",
            "persistence": persistence,
            "fetcher_invoked": fetcher_invoked,
            "provider_request_state": provider_request_state,
            "gate_state": gate_state,
            "gap_status": payload.get("gap_status") or contract.get("existing_gap_status"),
        }

    def get_forecast(self, forecast_id: str) -> dict[str, Any]:
        if not isinstance(forecast_id, str) or not _FORECAST_ID_RE.fullmatch(forecast_id):
            raise ReviewRequestError("invalid_forecast_id")
        snapshot = self.repository.get_forecast(forecast_id)
        exchange = snapshot.get("exchange") if isinstance(snapshot, dict) else None
        identity_status = (
            "caller_asserted_unverified"
            if exchange in {"SSE", "SZSE", "BSE"} else "unknown"
        )
        return {
            "success": True,
            "daily_forecast": snapshot,
            "exchange_identity_status": identity_status,
            "identity_validation": "unverified" if identity_status != "unknown" else "unknown",
            "events": self.repository.list_events(forecast_id),
            "labels": self.repository.list_labels(forecast_id),
        }

    def analyze(self, request: Any) -> dict[str, Any]:
        """Compatibility name for core/Robyn's public P4a entry point."""
        return self.run_review(request)

    def get(self, forecast_id: str) -> dict[str, Any]:
        """Compatibility name for read-only P3 snapshot retrieval."""
        return self.get_forecast(forecast_id)
