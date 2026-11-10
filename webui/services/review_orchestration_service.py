"""P4a orchestration for current and retrospective daily review requests.

The service only coordinates injected market data, the frozen P1 contract,
P2 factors, P3 forecast calculation and P3 snapshot storage. It does not
perform network, model-provider, calendar-table, or UI work itself.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Callable

from analysis.daily_forecast_service import DailyForecastService
from analysis.factors.daily import compute_daily_factors
from analysis.quant_contracts import build_kline_input_contract
from data_store.daily_forecast_repo import DailyForecastRepository
from webui.services.analysis_jobs import normalize_stock_codes


_FORECAST_ID_RE = re.compile(r"^dfv1-[0-9a-f]{64}$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
_MODEL_IDS = {"zero-return-b0-v1", "legacy-drift-b1-v1"}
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
    ) -> None:
        if not callable(kline_fetcher):
            raise TypeError("kline_fetcher_required")
        self.kline_fetcher = kline_fetcher
        self.daily_forecast_service = daily_forecast_service
        self.repository = repository
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.calendar_supplier = calendar_supplier
        self.factor_calculator = factor_calculator or compute_daily_factors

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
        model_id = request.get("model_id") or "legacy-drift-b1-v1"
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
            exchange = None
        return {
            "code": codes[0],
            "request_id": request_id.strip(),
            "mode": mode,
            "model_id": model_id,
            "anchor_date": anchor_date if mode == "historical" else None,
            "exchange": exchange,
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
            "price_adjustment", "price_adjustment_evidence", "input_hash", "record_count",
            "valid_record_count", "invalid_record_count", "data_status", "analysis_allowed",
            "analysis_scope", "completeness", "reason_codes", "provisional",
            "quote_overlay_applied",
        )
        return {key: contract.get(key) for key in keys}

    def _fetch(self, code: str, mode: str) -> tuple[dict[str, Any] | None, Any]:
        try:
            result = self.kline_fetcher(
                code,
                period="daily",
                limit=500,
                force_refresh=(mode == "current"),
                purpose="current_review" if mode == "current" else "display_history",
            )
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
        generated_dt = self._now()
        generated_at = generated_dt.isoformat()
        code = parsed["code"]
        mode = parsed["mode"]
        exchange_identity_status = (
            "caller_asserted_unverified" if parsed["exchange"] else "unknown"
        )
        identity_validation = "unverified" if parsed["exchange"] else "unknown"
        payload, fetch_error = self._fetch(code, mode)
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
                "fetcher_invoked": fetcher_invoked,
                "provider_request_state": "unknown",
                "gate_state": "fetch_failed",
                "gap_status": None,
                "origin_mode": "prospective" if mode == "current" else "retrospective_reconstruction",
                "reconstructed": mode == "historical",
                "persistence": {"status": "not_attempted"},
            }

        records = payload.get("records") if isinstance(payload.get("records"), list) else None
        contract = payload.get("input_contract")
        if not isinstance(contract, dict):
            contract = build_kline_input_contract(payload, request_at=generated_dt)
        else:
            contract = dict(contract)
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
                "model_ref": {"model_id": parsed["model_id"]},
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
                        parsed["model_id"],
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
