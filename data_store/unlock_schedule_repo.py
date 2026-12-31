"""Point-in-time local snapshots for restricted-share unlock schedules.

Collection is an EOD-only operation. Review paths use
read_unlock_schedule_window and never make a provider request. A snapshot is
trusted only when pagination, identity, receipt time, content hash, ratio unit,
and the requested as-of date all validate.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

from data_store.connection import get_conn, readonly_conn
from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

SOURCE_ID = "eastmoney_rpt_lift_stage"
SNAPSHOT_SCHEMA = "unlock-schedule-snapshot-v2"
SOURCE_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
SOURCE_COLUMNS = "SECURITY_CODE,FREE_DATE,FREE_SHARES,FREE_RATIO"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_DDL = """
CREATE TABLE IF NOT EXISTS stock_unlock_schedule (
    code                TEXT NOT NULL,
    as_of_date          TEXT NOT NULL,
    source_id           TEXT NOT NULL,
    received_at         TEXT NOT NULL,
    completeness_status TEXT NOT NULL,
    upcoming_count      INTEGER NOT NULL DEFAULT 0,
    next_unlock_date    TEXT,
    next_unlock_ratio   REAL,
    payload_hash        TEXT NOT NULL,
    raw_json            TEXT,
    PRIMARY KEY (code, as_of_date)
)
"""


class UnlockScheduleContractError(ValueError):
    """The source response cannot prove a complete, correctly bound snapshot."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _normalize_code(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    digits = "".join(char for char in text if char.isdigit())
    return digits if len(digits) == 6 else None


def _iso_day(value: Any) -> str | None:
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _aware_datetime(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo is not None and stamp.utcoffset() is not None else None


def _ratio_unit(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if text in {"percent", "percentage", "%", "pct"}:
        return "percent"
    if text in {"fraction", "ratio_0_1", "unit_interval"}:
        return "fraction"
    return None


def _unit_evidence(value: Any, unit: str | None) -> dict[str, str] | None:
    if not isinstance(value, dict) or unit is None:
        return None
    evidence_ref = str(value.get("evidence_ref") or "").strip()
    evidence_hash = str(value.get("evidence_sha256") or "").strip().lower()
    evidence_unit = _ratio_unit(value.get("unit"))
    field = str(value.get("field") or "").strip()
    verified_by = str(value.get("verified_by") or "").strip()
    verified_at = _aware_datetime(value.get("verified_at"))
    if (not evidence_ref or not _HASH_RE.fullmatch(evidence_hash)
            or evidence_unit != unit or field != "FREE_RATIO" or not verified_by
            or verified_at is None):
        return None
    return {
        "evidence_ref": evidence_ref,
        "evidence_sha256": evidence_hash,
        "unit": unit,
        "field": field,
        "verified_by": verified_by,
        "verified_at": verified_at.astimezone(timezone.utc).isoformat(),
    }


def registered_ratio_unit_contract(
    registry_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read a human-verified unit declaration; absent/invalid evidence blocks collection."""
    path = Path(registry_path) if registry_path is not None else (
        Path(__file__).resolve().parents[1] / "config" / "source_rights_registry.json"
    )
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
        source = registry["sources"]["eastmoney"]
        dataset = source["datasets"]["unlock_schedule"]
        raw = dataset["ratio_unit_contract"]
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
        return {"status": "blocked", "reason": "unlock_ratio_unit_contract_not_registered"}
    if not isinstance(raw, dict):
        return {"status": "blocked", "reason": "unlock_ratio_unit_contract_not_registered"}
    unit = _ratio_unit(raw.get("unit"))
    evidence = _unit_evidence(raw.get("evidence"), unit)
    if unit is None or evidence is None:
        return {"status": "blocked", "reason": "unlock_ratio_unit_contract_evidence_invalid"}
    return {"status": "ready", "ratio_unit": unit, "ratio_unit_evidence": evidence}


def _ratio_percent(value: Any, unit: str | None) -> float | None:
    normalized_unit = _ratio_unit(unit)
    if normalized_unit is None or value is None:
        return None
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number * 100.0 if normalized_unit == "fraction" else number


def normalize_unlock_ratio_percent(
    value: Any, unit: str | None, evidence: Any = None,
) -> float | None:
    """Normalize only with an explicit, auditable source-unit declaration."""
    if _unit_evidence(evidence, _ratio_unit(unit)) is None:
        return None
    return _ratio_percent(value, unit)


def _canonical_raw_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _payload_digest(raw_json: str) -> str:
    return hashlib.sha256(raw_json.encode("utf-8")).hexdigest()


def _row_identity(row: dict[str, Any]) -> str:
    for field in ("ID", "UNLOCK_ID", "LIFT_ID", "EVENT_ID"):
        value = str(row.get(field) or "").strip()
        if value:
            return f"{field}:{value}"
    return "row:" + hashlib.sha256(_canonical_raw_json(row).encode("utf-8")).hexdigest()


def _validate_source_rows(code: str, rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        raise UnlockScheduleContractError("source_rows_not_list")
    clean: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise UnlockScheduleContractError("source_row_not_object")
        if _normalize_code(row.get("SECURITY_CODE")) != code:
            raise UnlockScheduleContractError("source_row_code_mismatch")
        if _iso_day(row.get("FREE_DATE")) is None:
            raise UnlockScheduleContractError("source_row_free_date_invalid")
        identity = _row_identity(row)
        digest = hashlib.sha256(_canonical_raw_json(row).encode("utf-8")).hexdigest()
        prior = seen.get(identity)
        if prior is not None:
            if prior != digest:
                raise UnlockScheduleContractError("source_row_identity_conflict")
            raise UnlockScheduleContractError("source_duplicate_rows")
        seen[identity] = digest
        clean.append(dict(row))
    return clean


def _page_integer(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise UnlockScheduleContractError(f"pagination_{field}_invalid")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise UnlockScheduleContractError(f"pagination_{field}_invalid") from exc
    if number < 0 or str(value).strip() != str(number):
        raise UnlockScheduleContractError(f"pagination_{field}_invalid")
    return number


def _parse_page(body: Any, *, requested_page: int, requested_page_size: int) -> tuple[dict[str, int], list[dict[str, Any]]]:
    if not isinstance(body, dict) or body.get("success") is not True:
        code = body.get("code") if isinstance(body, dict) else None
        raise UnlockScheduleContractError(f"provider_page_not_successful:{code or 'unknown'}")
    result = body.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise UnlockScheduleContractError("provider_page_payload_invalid")
    count = _page_integer(result.get("count"), "count")
    pages = _page_integer(result.get("pages"), "pages")
    page_size = _page_integer(result.get("pageSize", requested_page_size), "page_size")
    if page_size <= 0 or page_size > requested_page_size:
        raise UnlockScheduleContractError("pagination_page_size_mismatch")
    reported_page = result.get("pageNumber")
    if reported_page is not None and _page_integer(reported_page, "page_number") != requested_page:
        raise UnlockScheduleContractError("pagination_page_number_mismatch")
    expected_pages = max(1, math.ceil(count / page_size))
    if pages != expected_pages:
        raise UnlockScheduleContractError("pagination_page_count_mismatch")
    if pages > 1000:
        raise UnlockScheduleContractError("pagination_page_count_exceeds_safety_limit")
    if requested_page > pages:
        raise UnlockScheduleContractError("pagination_page_number_out_of_range")
    expected_rows = max(0, min(page_size, count - (requested_page - 1) * page_size))
    if len(result["data"]) != expected_rows:
        raise UnlockScheduleContractError("pagination_page_row_count_mismatch")
    return {"count": count, "pages": pages, "page_size": page_size}, result["data"]


def ensure_table(conn=None) -> None:
    db = conn or get_conn()
    db.execute(_DDL)
    db.commit()


def collect_unlock_schedule_eod(
    code: str,
    *,
    as_of_date: str | None = None,
    timeout: float = 8.0,
    page_size: int = 100,
    ratio_unit: str | None = None,
    ratio_unit_evidence: dict[str, Any] | None = None,
    request_get: Callable[..., Any] | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Fetch and persist a complete paginated response; never guess ratio units."""
    code6 = _normalize_code(code)
    if code6 is None:
        raise ValueError(f"invalid stock code: {code!r}")
    try:
        as_of = date.fromisoformat(
            str(as_of_date or datetime.now(ZoneInfo("Asia/Shanghai")).date()).strip()[:10]
        ).isoformat()
    except ValueError as exc:
        raise ValueError("unlock_as_of_date_invalid") from exc
    if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 1000:
        raise ValueError("unlock_page_size_invalid")
    unit = _ratio_unit(ratio_unit)
    unit_evidence = _unit_evidence(ratio_unit_evidence, unit)
    if unit is None or unit_evidence is None:
        return {"code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
                "status": "blocked_contract", "completeness_status": "unverified",
                "reason": "unlock_ratio_unit_contract_missing_or_unverified",
                "persisted": False, "provider_requests": 0}
    try:
        require_source_rights(
            "eastmoney", "unlock_schedule", "current_review",
            operations=("offline_research",),
        )
    except SourceRightsBlocked as exc:
        return {"code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
                "status": "blocked_source_rights", "completeness_status": "unverified",
                "reason": exc.reason_code, "persisted": False, "provider_requests": 0}

    if request_get is None:
        import requests
        request_get = requests.get
    collection_started_at = _utc_now()
    params = {
        "reportName": "RPT_LIFT_STAGE",
        "columns": SOURCE_COLUMNS,
        "filter": f'(SECURITY_CODE="{code6}")',
        "pageSize": str(page_size),
        "pageNumber": "1",
        "sortColumns": "FREE_DATE",
        "sortTypes": "1",
    }
    provider_requests = 0
    try:
        provider_requests += 1
        response = request_get(
            SOURCE_URL,
            params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout,
        )
        response.raise_for_status()
        envelope, page_rows = _parse_page(
            response.json(), requested_page=1, requested_page_size=page_size,
        )
        all_rows = list(page_rows)
        for page_number in range(2, envelope["pages"] + 1):
            page_params = {**params, "pageNumber": str(page_number)}
            provider_requests += 1
            response = request_get(
                SOURCE_URL,
                params=page_params, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout,
            )
            response.raise_for_status()
            next_envelope, next_rows = _parse_page(
                response.json(), requested_page=page_number, requested_page_size=page_size,
            )
            if next_envelope != envelope:
                raise UnlockScheduleContractError("pagination_manifest_changed_between_pages")
            all_rows.extend(next_rows)
    except UnlockScheduleContractError as exc:
        return {"code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
                "status": "unavailable", "completeness_status": "unverified",
                "reason": str(exc), "persisted": False,
                "provider_requests": provider_requests}
    except Exception as exc:
        return {"code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
                "status": "unavailable", "completeness_status": "unverified",
                "reason": f"provider_request_failed:{type(exc).__name__}", "persisted": False,
                "provider_requests": provider_requests}
    if len(all_rows) != envelope["count"]:
        return {"code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
                "status": "unavailable", "completeness_status": "unverified",
                "reason": "pagination_total_row_count_mismatch", "persisted": False,
                "provider_requests": provider_requests}
    try:
        validated_rows = _validate_source_rows(code6, all_rows)
    except UnlockScheduleContractError as exc:
        return {"code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
                "status": "unavailable", "completeness_status": "unverified",
                "reason": str(exc), "persisted": False,
                "provider_requests": provider_requests}

    upcoming = [row for row in validated_rows if (_iso_day(row.get("FREE_DATE")) or "") >= as_of]
    upcoming.sort(key=lambda row: (_iso_day(row.get("FREE_DATE")) or "", _row_identity(row)))
    ratios = [_ratio_percent(row.get("FREE_RATIO"), unit) for row in upcoming]
    if unit is None:
        completeness = "unverified_unit"
    elif any(value is None for value in ratios):
        completeness = "unverified_ratio"
    elif upcoming:
        completeness = "verified_upcoming"
    else:
        completeness = "verified_empty"
    next_date = _iso_day(upcoming[0].get("FREE_DATE")) if upcoming else None
    next_ratio = ratios[0] if upcoming and completeness == "verified_upcoming" else None

    received_at = _utc_now()
    raw_payload = {
        "schema_version": SNAPSHOT_SCHEMA,
        "code": code6,
        "as_of_date": as_of,
        "source_id": SOURCE_ID,
        "collection_started_at": collection_started_at,
        "received_at": received_at,
        "request_contract": {
            "url": SOURCE_URL,
            "report_name": "RPT_LIFT_STAGE",
            "columns": SOURCE_COLUMNS,
            "filter": f'(SECURITY_CODE="{code6}")',
            "sort_columns": "FREE_DATE",
            "sort_types": "1",
        },
        "ratio_unit": unit,
        "ratio_unit_evidence": unit_evidence,
        "pagination": {
            "page_size": envelope["page_size"],
            "reported_pages": envelope["pages"],
            "fetched_pages": envelope["pages"],
            "reported_row_count": envelope["count"],
            "fetched_row_count": len(all_rows),
            "unique_row_count": len(validated_rows),
            "duplicate_count": 0,
            "complete": True,
        },
        "rows": validated_rows,
    }
    raw_json = _canonical_raw_json(raw_payload)
    payload_hash = _payload_digest(raw_json)
    database = conn if conn is not None else get_conn()
    ensure_table(database)
    existing = database.execute(
        "SELECT completeness_status FROM stock_unlock_schedule WHERE code=? AND as_of_date=?",
        (code6, as_of),
    ).fetchone()
    prior_status = str(existing[0] or "") if existing else ""
    if prior_status in {"verified_upcoming", "verified_empty"} and completeness not in {
            "verified_upcoming", "verified_empty"}:
        return {"code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
                "received_at": received_at, "status": "unverified",
                "completeness_status": completeness,
                "reason": "unverified_snapshot_not_allowed_to_replace_verified",
                "persisted": False, "payload_hash": payload_hash,
                "provider_requests": provider_requests}
    database.execute(
        """INSERT OR REPLACE INTO stock_unlock_schedule
           (code, as_of_date, source_id, received_at, completeness_status,
            upcoming_count, next_unlock_date, next_unlock_ratio, payload_hash, raw_json)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (code6, as_of, SOURCE_ID, received_at, completeness, len(upcoming),
         next_date, next_ratio, payload_hash, raw_json),
    )
    database.commit()
    verified = completeness in {"verified_upcoming", "verified_empty"}
    return {
        "code": code6, "as_of_date": as_of, "source_id": SOURCE_ID,
        "received_at": received_at,
        "status": "available" if verified else "unverified",
        "completeness_status": completeness,
        "upcoming_count": len(upcoming), "next_unlock_date": next_date,
        "next_unlock_ratio": next_ratio, "ratio_unit": unit,
        "payload_hash": payload_hash, "persisted": True,
        "provider_requests": provider_requests,
    }


@contextmanager
def _read_connection(
    *, conn=None, db_path: str | Path | None = None,
) -> Iterator[sqlite3.Connection | None]:
    if conn is not None:
        yield conn
        return
    if db_path is not None:
        path = Path(db_path).expanduser()
        if not path.is_file():
            yield None
            return
        local_conn = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
            isolation_level=None,
            timeout=15.0,
        )
        local_conn.row_factory = sqlite3.Row
        local_conn.execute("PRAGMA busy_timeout=15000")
        local_conn.execute("PRAGMA query_only=ON")
        try:
            yield local_conn
        finally:
            local_conn.close()
        return
    with readonly_conn() as local_conn:
        yield local_conn


def _unavailable(code: str, as_of: str | None, reason: str) -> dict[str, Any]:
    return {
        "code": code, "as_of_date": as_of, "status": "unavailable",
        "completeness_status": "unverified", "risk_status": "unknown",
        "reason": reason, "upcoming_count": None, "next_unlock_date": None,
        "next_unlock_ratio": None, "window_max_unlock_date": None,
        "window_max_unlock_ratio": None, "events": [],
    }


def read_unlock_schedule_window(
    code: str,
    *,
    as_of_date: str | None,
    observation_cutoff_at: str | datetime | None,
    window_days: int | None = None,
    db_path: str | Path | None = None,
    conn=None,
) -> dict[str, Any]:
    """Read a complete schedule at an exact date/cutoff, without network IO.

    window_days=None preserves the existing all-reported-future scope. A
    finite window is used only when a consumer supplies one explicitly.
    """
    code6 = _normalize_code(code)
    if code6 is None:
        return _unavailable("", None, "stock_code_invalid")
    as_of = _iso_day(as_of_date)
    if as_of is None:
        return _unavailable(code6, None, "unlock_as_of_date_missing_or_invalid")
    cutoff = _aware_datetime(observation_cutoff_at)
    if cutoff is None:
        return _unavailable(code6, as_of, "unlock_observation_cutoff_missing_or_timezone_unknown")
    if window_days is not None and (
            isinstance(window_days, bool) or not isinstance(window_days, int) or window_days < 0):
        return _unavailable(code6, as_of, "unlock_window_days_invalid")
    try:
        with _read_connection(conn=conn, db_path=db_path) as database:
            if database is None:
                return _unavailable(code6, as_of, "unlock_database_missing")
            table = database.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_unlock_schedule'"
            ).fetchone()
            if not table:
                return _unavailable(code6, as_of, "unlock_snapshot_table_missing")
            row = database.execute(
                """SELECT code, as_of_date, source_id, received_at, completeness_status,
                          upcoming_count, next_unlock_date, next_unlock_ratio, payload_hash, raw_json
                   FROM stock_unlock_schedule WHERE code=? AND as_of_date=? LIMIT 1""",
                (code6, as_of),
            ).fetchone()
    except (sqlite3.Error, OSError, ValueError) as exc:
        return _unavailable(code6, as_of, f"unlock_snapshot_read_failed:{type(exc).__name__}")
    if not row:
        return _unavailable(code6, as_of, "unlock_snapshot_missing_for_as_of_date")
    if str(row[0] or "") != code6 or str(row[1] or "") != as_of or str(row[2] or "") != SOURCE_ID:
        return _unavailable(code6, as_of, "unlock_snapshot_identity_mismatch")
    received = _aware_datetime(row[3])
    if received is None:
        return _unavailable(code6, as_of, "unlock_snapshot_received_at_invalid")
    if received.astimezone(timezone.utc) > cutoff.astimezone(timezone.utc):
        return _unavailable(code6, as_of, "unlock_snapshot_received_after_cutoff")
    raw_json = row[9]
    if not isinstance(raw_json, str) or not _HASH_RE.fullmatch(str(row[8] or "")):
        return _unavailable(code6, as_of, "unlock_snapshot_payload_missing")
    if _payload_digest(raw_json) != str(row[8]):
        return _unavailable(code6, as_of, "unlock_snapshot_payload_hash_mismatch")
    try:
        payload = json.loads(raw_json)
    except (TypeError, ValueError):
        return _unavailable(code6, as_of, "unlock_snapshot_json_invalid")
    if (not isinstance(payload, dict) or payload.get("schema_version") != SNAPSHOT_SCHEMA
            or payload.get("code") != code6 or payload.get("as_of_date") != as_of
            or payload.get("source_id") != SOURCE_ID or payload.get("received_at") != row[3]):
        return _unavailable(code6, as_of, "unlock_snapshot_legacy_or_manifest_mismatch")
    started = _aware_datetime(payload.get("collection_started_at"))
    if started is None or started.astimezone(timezone.utc) > received.astimezone(timezone.utc):
        return _unavailable(code6, as_of, "unlock_snapshot_collection_time_invalid")
    pagination = payload.get("pagination")
    rows = payload.get("rows")
    if not isinstance(pagination, dict) or not isinstance(rows, list):
        return _unavailable(code6, as_of, "unlock_snapshot_pagination_manifest_missing")
    request_contract = payload.get("request_contract")
    if (not isinstance(request_contract, dict)
            or request_contract.get("url") != SOURCE_URL
            or request_contract.get("report_name") != "RPT_LIFT_STAGE"
            or request_contract.get("columns") != SOURCE_COLUMNS
            or request_contract.get("filter") != f'(SECURITY_CODE="{code6}")'
            or request_contract.get("sort_columns") != "FREE_DATE"
            or request_contract.get("sort_types") != "1"):
        return _unavailable(code6, as_of, "unlock_snapshot_request_contract_missing_or_mismatched")
    expected_count = pagination.get("reported_row_count")
    fetched_count = pagination.get("fetched_row_count")
    reported_pages = pagination.get("reported_pages")
    fetched_pages = pagination.get("fetched_pages")
    page_size = pagination.get("page_size")
    expected_pages = (
        max(1, math.ceil(expected_count / page_size))
        if isinstance(expected_count, int) and not isinstance(expected_count, bool)
        and isinstance(page_size, int) and not isinstance(page_size, bool) and 0 < page_size <= 1000
        else None
    )
    if (pagination.get("complete") is not True
            or isinstance(expected_count, bool) or not isinstance(expected_count, int)
            or isinstance(fetched_count, bool) or not isinstance(fetched_count, int)
            or expected_count != fetched_count or fetched_count != len(rows)
            or isinstance(reported_pages, bool) or not isinstance(reported_pages, int)
            or isinstance(fetched_pages, bool) or not isinstance(fetched_pages, int)
            or reported_pages != fetched_pages or reported_pages != expected_pages
            or pagination.get("duplicate_count") != 0
            or pagination.get("unique_row_count") != len(rows)):
        return _unavailable(code6, as_of, "unlock_snapshot_pagination_incomplete_or_duplicated")
    try:
        validated_rows = _validate_source_rows(code6, rows)
    except UnlockScheduleContractError as exc:
        return _unavailable(code6, as_of, f"unlock_snapshot_row_invalid:{exc}")
    if len(validated_rows) != len(rows):
        return _unavailable(code6, as_of, "unlock_snapshot_duplicate_rows")

    unit = _ratio_unit(payload.get("ratio_unit"))
    unit_evidence = _unit_evidence(payload.get("ratio_unit_evidence"), unit)
    future_rows = [r for r in validated_rows if (_iso_day(r.get("FREE_DATE")) or "") >= as_of]
    future_rows.sort(key=lambda r: (_iso_day(r.get("FREE_DATE")) or "", _row_identity(r)))
    all_events = []
    for source_row in future_rows:
        ratio = _ratio_percent(source_row.get("FREE_RATIO"), unit)
        all_events.append({
            "unlock_date": _iso_day(source_row.get("FREE_DATE")),
            "unlock_ratio_pct": ratio,
            "ratio_status": "verified" if ratio is not None else "unknown",
            "unlock_shares_raw": source_row.get("FREE_SHARES"),
            "source_id": SOURCE_ID,
            "row_sha256": hashlib.sha256(_canonical_raw_json(source_row).encode("utf-8")).hexdigest(),
        })
    if window_days is None:
        scoped_events = all_events
        window_end = max((event["unlock_date"] for event in all_events), default=None)
        scope = "all_reported_future_schedule"
    else:
        window_end = (date.fromisoformat(as_of) + timedelta(days=window_days)).isoformat()
        scoped_events = [event for event in all_events if event["unlock_date"] <= window_end]
        scope = f"{as_of}..{window_end}"
    ratio_complete = all(event["unlock_ratio_pct"] is not None for event in scoped_events)
    if unit is None or unit_evidence is None:
        completeness = "unverified_unit"
    elif not ratio_complete:
        completeness = "unverified_ratio"
    elif scoped_events:
        completeness = "verified_upcoming"
    else:
        completeness = "verified_empty"
    next_event = scoped_events[0] if scoped_events else None
    max_event = None
    if scoped_events and ratio_complete:
        max_event = min(
            scoped_events,
            key=lambda event: (-float(event["unlock_ratio_pct"]), event["unlock_date"]),
        )
    verified = completeness in {"verified_upcoming", "verified_empty"}
    return {
        "code": code6, "source_id": SOURCE_ID, "as_of_date": as_of,
        "received_at": row[3], "observation_cutoff_at": cutoff.isoformat(),
        "status": "available" if verified else "unverified",
        "risk_status": "verified_empty" if completeness == "verified_empty" else (
            "available" if completeness == "verified_upcoming" else "unknown"
        ),
        "completeness_status": completeness,
        "ratio_unit": unit, "ratio_unit_evidence": unit_evidence,
        "window_scope": scope, "window_start": as_of, "window_end": window_end,
        "upcoming_count": len(scoped_events),
        "next_unlock_date": next_event["unlock_date"] if next_event else None,
        "next_unlock_ratio": next_event["unlock_ratio_pct"] if next_event else None,
        "window_max_unlock_date": max_event["unlock_date"] if max_event else None,
        "window_max_unlock_ratio": max_event["unlock_ratio_pct"] if max_event else None,
        "events": scoped_events, "payload_hash": row[8],
        "reason": None if verified else completeness,
    }


def read_latest_unlock_schedule(
    code: str,
    *,
    as_of_date: str | None = None,
    observation_cutoff_at: str | datetime | None = None,
) -> dict[str, Any] | None:
    """Compatibility wrapper; both point-in-time anchors are required."""
    return read_unlock_schedule_window(
        code, as_of_date=as_of_date, observation_cutoff_at=observation_cutoff_at,
    )
