"""Rights-gated structured adapter for Tushare pledge / holder-trade data.

No production risk gate imports this module. The registry currently has no
written rights evidence and the local token is empty, so normal calls fail
before constructing a provider client. Empty SDK frames are `unverified`,
never evidence that no corporate-action events exist.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from datetime import date, datetime, timezone
from typing import Any, Callable

import pandas as pd

from data_store.corporate_action_repo import append_snapshot
from data_store.pledge_stat_repo import append_observation as append_pledge_stat_observation
from data_store.source_rights_gate import DEFAULT_REGISTRY_PATH, require_source_rights

SOURCE_ID = "tushare_pro"
CONTRACT_VERSION = "tushare-corporate-actions-fields-v1-unverified"
ENDPOINTS = {
    "pledge_detail": "pledge_detail",
    "stk_holdertrade": "stk_holdertrade",
    "pledge_stat": "pledge_stat",
}
SOURCE_DOCUMENTATION = {
    "pledge_detail": "https://tushare.pro/document/2?doc_id=111",
    "stk_holdertrade": "https://tushare.pro/document/2?doc_id=175",
    "pledge_stat": "https://tushare.pro/document/2?doc_id=110",
}


class CorporateActionContractError(ValueError):
    pass


def _tushare_endpoint_call(token: str, endpoint: str, params: dict[str, Any], timeout_seconds: float):
    """Child-process entry point; never reports the token or provider payload."""
    try:
        from tushare.pro.client import DataApi

        client = DataApi(token, timeout=timeout_seconds)
        method = getattr(client, endpoint)
        return method(**params)
    except BaseException as exc:  # noqa: BLE001 - keep provider errors redacted
        raise RuntimeError(f"Tushare {endpoint} call failed ({type(exc).__name__})") from None


def _code(value: Any) -> str:
    code = str(value or "").strip().upper().split(".", 1)[0]
    if not re.fullmatch(r"\d{6}", code):
        raise CorporateActionContractError("security_code_invalid")
    return code


def _date(value: Any, field: str, *, required: bool = False) -> str | None:
    text = str(value or "").strip()
    if not text:
        if required:
            raise CorporateActionContractError(f"{field}_missing")
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) == 8:
        text = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError as exc:
        raise CorporateActionContractError(f"{field}_invalid") from exc


def _number(value: Any, field: str) -> float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CorporateActionContractError(f"{field}_invalid") from exc
    if not math.isfinite(result):
        raise CorporateActionContractError(f"{field}_invalid")
    return result


def _receipt_timestamp_now() -> str:
    """Stamp the process clock after a provider response has returned."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _records(frame: pd.DataFrame, dataset: str, code: str) -> list[dict[str, Any]]:
    required = {
        "pledge_detail": {"ts_code", "ann_date", "end_date", "pledged_amount", "p_total_ratio"},
        "stk_holdertrade": {"ts_code", "ann_date", "in_de", "change_vol"},
    }[dataset]
    missing = sorted(required - set(map(str, frame.columns)))
    if missing:
        raise CorporateActionContractError("required_fields_missing:" + ",".join(missing))

    out = []
    for record in frame.to_dict(orient="records"):
        if _code(record.get("ts_code")) != code:
            raise CorporateActionContractError("provider_security_identity_mismatch")
        announcement = _date(record.get("ann_date"), "ann_date", required=True)
        raw_payload = {str(k): (None if pd.isna(v) else v) for k, v in record.items()}
        source_record_id = hashlib.sha256(
            json.dumps(raw_payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()
        if dataset == "pledge_detail":
            out.append({
                "code": code,
                "dataset": dataset,
                "event_kind": "pledge_record",
                "event_date": announcement,
                "source_record_id": source_record_id,
                "quantity_value": _number(record.get("pledged_amount"), "pledged_amount"),
                "quantity_unit": "10k_shares",
                "ratio_value": _number(record.get("p_total_ratio"), "p_total_ratio"),
                "ratio_unit": "percent",
                "raw_payload": raw_payload,
            })
        else:
            direction = str(record.get("in_de") or "").strip().upper()
            event_kind = {"IN": "holder_increase", "DE": "holder_reduction"}.get(direction, "holder_trade_unknown_direction")
            out.append({
                "code": code,
                "dataset": dataset,
                "event_kind": event_kind,
                "event_date": announcement,
                "source_record_id": source_record_id,
                "quantity_value": _number(record.get("change_vol"), "change_vol"),
                # The source field's unit is not verified by the current
                # evidence package; preserve the source number without scaling.
                "quantity_unit": "unverified",
                "ratio_value": None,
                "ratio_unit": "unverified",
                "raw_payload": raw_payload,
            })
    return out


class TushareCorporateActionAdapter:
    """Fetch/store one code window after exact rights checks."""

    def __init__(self, client_factory: Callable[[], Any] | None = None):
        self._client_factory = client_factory

    def collect_code(
        self, code: str, dataset: str, *, start_date: str, end_date: str,
        received_at: str, purpose: str = "historical_research", conn=None,
        total_timeout_seconds: float = 45.0,
    ) -> dict[str, Any]:
        code6 = _code(code)
        if dataset == "pledge_stat":
            raise CorporateActionContractError("pledge_stat_requires_exact_date_entrypoint")
        if dataset not in ENDPOINTS:
            raise CorporateActionContractError("dataset_not_supported")
        start = _date(start_date, "start_date", required=True)
        end = _date(end_date, "end_date", required=True)
        if start > end:
            raise CorporateActionContractError("date_window_invalid")

        # Rights are checked before client construction or any network call.
        require_source_rights(
            SOURCE_ID, "corporate_actions", purpose,
            frequency="snapshot", operations=("data_access", "local_storage"),
            # The owner-confirmed display/research switch is not sufficient
            # for storing and structuring a new source dataset. This adapter
            # requires documented provider/contract evidence in the registry.
            registry_path=DEFAULT_REGISTRY_PATH,
        )
        try:
            budget = float(total_timeout_seconds)
        except (TypeError, ValueError, OverflowError) as exc:
            raise CorporateActionContractError("total_timeout_seconds_invalid") from exc
        if not math.isfinite(budget) or budget <= 0:
            raise CorporateActionContractError("total_timeout_seconds_invalid")
        deadline_at = time.monotonic() + budget
        endpoint_name = ENDPOINTS[dataset]
        params = {
            "ts_code": f"{code6}.{_exchange(code6)}",
            "start_date": start.replace("-", ""),
            "end_date": end.replace("-", ""),
        }
        if self._client_factory is None:
            if os.environ.get("TUSHARE_ENABLED", "1").strip().lower() in {"0", "false", "no", "off", "disabled"}:
                raise CorporateActionContractError("provider_disabled")
            from data_store.tushare_client import _load_token

            token = _load_token()
            if not token:
                raise CorporateActionContractError("provider_credentials_not_configured")
            from data_store.akshare_adapter import AkshareAdapter

            remaining = deadline_at - time.monotonic()
            frame = AkshareAdapter._call_default_provider_isolated(
                "_tushare_endpoint_call",
                (token, endpoint_name, params, min(15.0, remaining)),
                {}, deadline_at, module_name=__name__,
            )
        else:
            # Injected clients are for offline tests and controlled integration
            # only. Production default clients always use a killable process.
            client = self._client_factory()
            endpoint = getattr(client, endpoint_name, None)
            if not callable(endpoint):
                result = {
                    "status": "not_covered", "coverage_complete": False,
                    "reason_code": "provider_endpoint_not_available",
                }
                return append_snapshot(
                    code=code6, dataset=dataset, source_id=SOURCE_ID,
                    source_contract_version=CONTRACT_VERSION, received_at=received_at,
                    data_status="not_covered", coverage_complete=False,
                    window_start=start, window_end=end, reason_code=result["reason_code"],
                    source_payload={"source_documentation": SOURCE_DOCUMENTATION[dataset]}, conn=conn,
                )
            frame = endpoint(**params)
        if not isinstance(frame, pd.DataFrame):
            rows = []
            status = "invalid"
            reason = "provider_response_not_dataframe"
            payload = {"type": type(frame).__name__}
        else:
            payload = frame.to_dict(orient="records")
            rows = _records(frame, dataset, code6) if not frame.empty else []
            if frame.empty:
                # SDK empty output lacks a page/coverage manifest. It cannot
                # distinguish a complete zero-event window from no coverage.
                status = "unverified"
                reason = "provider_empty_response_without_coverage_manifest"
            else:
                status = "observed"
                reason = "provider_rows_received_coverage_not_proven"
        return append_snapshot(
            code=code6, dataset=dataset, source_id=SOURCE_ID,
            source_contract_version=CONTRACT_VERSION, received_at=received_at,
            data_status=status, coverage_complete=False, rows=rows,
            window_start=start, window_end=end, reason_code=reason,
            source_payload=payload, conn=conn,
        )

    def collect_pledge_stat(
        self, ts_code: str, *, end_date: str,
        purpose: str = "historical_research", conn=None,
        total_timeout_seconds: float = 45.0,
    ) -> dict[str, Any]:
        """Collect the separate pledge-stat endpoint for one security/cutoff.

        The Tushare request contains only its documented ``ts_code`` and
        ``end_date`` inputs. ``end_date`` is the statistics date, not an
        announcement date. Responses are structured and append-only, while
        coverage remains unverified because the endpoint gives no completeness
        manifest. No production risk or admission code calls this method.
        """
        raw_code = str(ts_code or "").strip().upper()
        match = re.fullmatch(r"(\d{6})(?:\.(SH|SZ|BJ))?", raw_code)
        if not match:
            raise CorporateActionContractError("security_code_invalid")
        code6, supplied_exchange = match.groups()
        from data_store.tushare_client import to_ts_code

        canonical_ts_code = to_ts_code(code6)
        expected_exchange = canonical_ts_code.rsplit(".", 1)[1]
        if supplied_exchange and supplied_exchange != expected_exchange:
            raise CorporateActionContractError("security_exchange_mismatch")
        cutoff = _date(end_date, "end_date", required=True)

        # Keep the exact existing rights contract. Denial occurs before
        # provider construction, token loading, or a remote request.
        require_source_rights(
            SOURCE_ID, "corporate_actions", purpose,
            frequency="snapshot", operations=("data_access", "local_storage"),
            registry_path=DEFAULT_REGISTRY_PATH,
        )
        try:
            budget = float(total_timeout_seconds)
        except (TypeError, ValueError, OverflowError) as exc:
            raise CorporateActionContractError("total_timeout_seconds_invalid") from exc
        if not math.isfinite(budget) or budget <= 0:
            raise CorporateActionContractError("total_timeout_seconds_invalid")
        deadline_at = time.monotonic() + budget
        params = {"ts_code": canonical_ts_code, "end_date": cutoff.replace("-", "")}
        if self._client_factory is None:
            if os.environ.get("TUSHARE_ENABLED", "1").strip().lower() in {"0", "false", "no", "off", "disabled"}:
                raise CorporateActionContractError("provider_disabled")
            from data_store.tushare_client import _load_token

            token = _load_token()
            if not token:
                raise CorporateActionContractError("provider_credentials_not_configured")
            from data_store.akshare_adapter import AkshareAdapter

            remaining = deadline_at - time.monotonic()
            if remaining <= 0:
                raise CorporateActionContractError("provider_deadline_exceeded")
            frame = AkshareAdapter._call_default_provider_isolated(
                "_tushare_endpoint_call",
                (token, ENDPOINTS["pledge_stat"], params, min(15.0, remaining)),
                {}, deadline_at, module_name=__name__,
            )
        else:
            client = self._client_factory()
            endpoint = getattr(client, ENDPOINTS["pledge_stat"], None)
            if not callable(endpoint):
                return append_pledge_stat_observation(
                    code=code6, query_end_date=cutoff, source_id=SOURCE_ID,
                    source_contract_version=CONTRACT_VERSION,
                    received_at=_receipt_timestamp_now(),
                    data_status="unavailable", rows=(), reason_code="provider_endpoint_not_available",
                    source_payload={"source_documentation": SOURCE_DOCUMENTATION["pledge_stat"]}, conn=conn,
                )
            frame = endpoint(**params)

        # Receipt time is process-generated after the response returns. The
        # public adapter method has no caller-supplied timestamp parameter.
        response_received_at = _receipt_timestamp_now()

        if not isinstance(frame, pd.DataFrame):
            return append_pledge_stat_observation(
                code=code6, query_end_date=cutoff, source_id=SOURCE_ID,
                source_contract_version=CONTRACT_VERSION, received_at=response_received_at,
                data_status="invalid", rows=(), reason_code="provider_response_not_dataframe",
                source_payload={"response_type": type(frame).__name__}, conn=conn,
            )
        if len(frame.index) > 1000:
            raise CorporateActionContractError("provider_row_limit_exceeded")
        required = {"ts_code", "end_date", "pledge_count", "unrest_pledge", "rest_pledge", "total_share", "pledge_ratio"}
        missing = sorted(required - set(map(str, frame.columns)))
        if missing and not frame.empty:
            raise CorporateActionContractError("required_fields_missing:" + ",".join(missing))
        source_rows = frame.to_dict(orient="records") if not frame.empty else []
        if frame.empty:
            return append_pledge_stat_observation(
                code=code6, query_end_date=cutoff, source_id=SOURCE_ID,
                source_contract_version=CONTRACT_VERSION, received_at=response_received_at,
                data_status="unverified", rows=(),
                reason_code="provider_empty_response_without_coverage_manifest",
                source_payload={"columns": list(map(str, frame.columns)), "rows": []}, conn=conn,
            )
        # Validate provider security identity and date in the adapter before
        # storage. The repository independently repeats these invariants.
        for source_row in source_rows:
            provider_code = str(source_row.get("ts_code") or "").strip().upper()
            provider_match = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", provider_code)
            if not provider_match or provider_match.group(1) != code6 or provider_match.group(2) != expected_exchange:
                raise CorporateActionContractError("provider_security_identity_mismatch")
            if _date(source_row.get("end_date"), "end_date", required=True) != cutoff:
                raise CorporateActionContractError("provider_end_date_mismatch")
        result = append_pledge_stat_observation(
            code=code6, query_end_date=cutoff, source_id=SOURCE_ID,
            source_contract_version=CONTRACT_VERSION, received_at=response_received_at,
            data_status="observed", rows=source_rows,
            reason_code="provider_rows_received_coverage_not_proven",
            source_payload={"rows": source_rows},
            conn=conn,
        )
        return result


def _exchange(code: str) -> str:
    if code.startswith(("6",)):
        return "SH"
    if code.startswith(("8", "4", "9")):
        return "BJ"
    return "SZ"
