"""Asynchronous, rights-gated daily OHLCV ensure jobs for the customer API.

This first endpoint contract intentionally supports only the existing daily
range fetcher. Intraday requests are rejected until a trusted timeline and a
range-capable, W0-approved provider are available.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import date
from typing import Any, Callable

from data_store.stock_universe import (
    CURRENT_STOCK_UNIVERSE_LABEL,
    current_stock_universe_rejection,
)

from webui.services.user_context import current_user_id

_IDEMPOTENCY_LOCK = threading.RLock()
_CODE_RE = re.compile(r"^\d{6}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_PURPOSES = {
    "display_history", "current_review", "historical_research",
    "prospective_validation",
}


class DataEnsureRequestError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 400):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def _date(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        return date.fromisoformat(text).isoformat()
    except (TypeError, ValueError):
        raise DataEnsureRequestError("invalid_date", f"{field} 必须是 YYYY-MM-DD 或 YYYYMMDD。") from None


def normalize_request(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise DataEnsureRequestError("invalid_request", "请求体必须是 JSON 对象。")
    dataset = str(payload.get("dataset") or "").strip().lower()
    frequency = str(payload.get("frequency") or "").strip().lower()
    if dataset != "ohlcv":
        raise DataEnsureRequestError("unsupported_dataset", "当前补齐任务仅支持 OHLCV 日线。", 422)
    if frequency != "1d":
        raise DataEnsureRequestError(
            "provider_capability_unavailable",
            "当前没有可证明的分钟线时间线与区间供应商能力，未创建任务。", 422,
        )
    code = str(payload.get("instrument") or "").strip()
    if not _CODE_RE.fullmatch(code):
        raise DataEnsureRequestError("invalid_instrument", "instrument 必须是 6 位证券代码。")
    if current_stock_universe_rejection(code):
        raise DataEnsureRequestError(
            "outside_current_stock_universe",
            f"当前版本仅支持{CURRENT_STOCK_UNIVERSE_LABEL}；该代码不在当前下载范围内。",
            422,
        )
    start, end = _date(payload.get("start"), "start"), _date(payload.get("end"), "end")
    if start > end:
        raise DataEnsureRequestError("invalid_range", "start 不能晚于 end。")
    purpose = str(payload.get("purpose") or "").strip()
    if purpose not in _PURPOSES:
        raise DataEnsureRequestError("invalid_purpose", "purpose 必须显式选择受支持的 W0 用途。")
    key = str(payload.get("idempotency_key") or "").strip()
    if not _KEY_RE.fullmatch(key):
        raise DataEnsureRequestError(
            "invalid_idempotency_key", "idempotency_key 必须为 8–128 位安全字符。"
        )
    return {
        "dataset": dataset,
        "instrument": code,
        "start": start,
        "end": end,
        "frequency": frequency,
        "purpose": purpose,
        "idempotency_key": key,
    }


def _fingerprint(request: dict[str, Any]) -> str:
    body = {key: value for key, value in request.items() if key != "idempotency_key"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _find_idempotent_job(job_service, key: str) -> dict[str, Any] | None:
    # Fast path for recent jobs. BackgroundJobService also performs an atomic
    # unbounded SQLite lookup/create before starting a worker, covering old jobs
    # and requests racing across service processes.
    scope_id = str(current_user_id() or "anonymous")
    for job in job_service.list_recent(limit=5000):
        params = job.get("params") or {}
        job_scope = job.get("scope_id")
        same_scope = job_scope == scope_id or (not job_scope and scope_id == "anonymous")
        if (
            job.get("type") == "data_ensure"
            and same_scope
            and params.get("idempotency_key") == key
        ):
            return job
    return None


def submit_data_ensure(
    job_service,
    payload: dict[str, Any],
    *,
    ensure_fn: Callable[..., tuple[Any, dict[str, Any]]] | None = None,
) -> tuple[dict[str, Any], int]:
    request = normalize_request(payload)
    request_hash = _fingerprint(request)
    key = request["idempotency_key"]
    with _IDEMPOTENCY_LOCK:
        existing = _find_idempotent_job(job_service, key)
        if existing:
            old_hash = (existing.get("params") or {}).get("request_sha256")
            if old_hash != request_hash:
                raise DataEnsureRequestError(
                    "idempotency_conflict",
                    "相同 idempotency_key 已用于不同请求。", 409,
                )
            return {"job": existing, "reused": True}, 202

        params = {**request, "request_sha256": request_hash}

        def worker(job_id: str, job_params: dict[str, Any]) -> None:
            from data_store.market_data_service import ensure_daily_with_meta

            run = ensure_fn or ensure_daily_with_meta
            job_service.update(
                job_id, status="running", started_at=job_service._now(),
                progress={"phase": "checking_coverage_and_fetching", "state": "running"},
            )
            job_service.append_log(job_id, "开始执行 W0 权限校验及日线范围补齐。")
            try:
                frame, metadata = run(
                    job_params["instrument"], job_params["start"], job_params["end"],
                    purpose=job_params["purpose"],
                )
                metadata = metadata if isinstance(metadata, dict) else {}
                coverage = metadata.get("coverage") if isinstance(metadata.get("coverage"), dict) else {}
                count = int(len(frame)) if frame is not None else 0
                complete = coverage.get("coverage_complete") is True
                if count <= 0 or not complete:
                    result = {
                        "availability": "unavailable",
                        "reason_code": "range_not_complete",
                        "message": "未取得可证明完整的日线范围；本任务已停止，不返回研判结果。",
                        "row_count": count,
                        "coverage_status": metadata.get("coverage_status", "unknown"),
                        "coverage": coverage,
                        "permission_state": metadata.get("permission_state", "unknown_or_denied"),
                        "calendar_coverage_known": metadata.get("calendar_coverage_known"),
                        "unresolved_ranges": metadata.get("unresolved_ranges", []),
                        "sources": metadata.get("sources", []),
                        "next_action": "检查来源授权、交易日历和缺失区间后重试。",
                    }
                    job_service.update(
                        job_id, status="failed", finished_at=job_service._now(),
                        result=result, error=result["reason_code"],
                        progress={"phase": "complete", "state": "unavailable"},
                    )
                    return
                result = {
                    "availability": "available",
                    "row_count": count,
                    "coverage": coverage,
                    "coverage_status": metadata.get("coverage_status"),
                    "permission_state": metadata.get("permission_state"),
                    "calendar_coverage_known": metadata.get("calendar_coverage_known"),
                    "source": metadata.get("source"),
                    "sources": metadata.get("sources", []),
                    "fetched_ranges": metadata.get("fetched_ranges", []),
                    "received_at": metadata.get("received_at"),
                    "fill_status": metadata.get("fill_status"),
                    "unresolved_ranges": metadata.get("unresolved_ranges", []),
                    "next_action": "可读取已持久化的同口径日线数据。",
                }
                job_service.update(
                    job_id, status="completed", finished_at=job_service._now(), result=result,
                    progress={"phase": "complete", "state": "available"},
                )
            except Exception as exc:  # do not leak provider URLs/credentials into API output
                blocked = exc.__class__.__name__ in {"SourceRightsBlocked", "PermissionError"}
                result = {
                    "availability": "blocked" if blocked else "unavailable",
                    "reason_code": "source_rights_blocked" if blocked else "daily_ohlcv_unavailable",
                    "message": "来源权利未通过，任务已停止。" if blocked else "线上日线未取得，任务已停止。",
                    "next_action": "补充书面来源授权并核对数据源状态。" if blocked else "检查数据源和请求区间后重试。",
                }
                job_service.update(
                    job_id, status="failed", finished_at=job_service._now(),
                    result=result, error=result["reason_code"],
                    progress={"phase": "complete", "state": result["availability"]},
                )

        start_idempotent = getattr(job_service, "start_idempotent", None)
        if callable(start_idempotent):
            job, created = start_idempotent(
                "data_ensure", params, worker,
                key_name="idempotency_key", key_value=key,
            )
            if not created:
                old_hash = (job.get("params") or {}).get("request_sha256")
                if old_hash != request_hash:
                    raise DataEnsureRequestError(
                        "idempotency_conflict",
                        "相同 idempotency_key 已用于不同请求。", 409,
                    )
                return {"job": job, "reused": True}, 202
            return {"job": job, "reused": False}, 202

        # Compatibility path for lightweight adapters/test doubles that do not
        # expose the SQLite atomic-create contract.
        job = job_service.start("data_ensure", params, worker)
        return {"job": job, "reused": False}, 202
