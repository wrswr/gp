"""Pure, user-scoped adapter from screen evidence to C1 candidate snapshots.

This module performs no I/O and does not manufacture assessment evidence. A
screen row is eligible only when the C1 contract accepts its real ``status``,
``assessment_ref``, ``score`` and ``received_at`` fields. In particular, screen
ranking fields such as ``opp_score`` are never translated into ``score``.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import math
from typing import Any

from analysis.portfolio.contracts import build_candidate_snapshot, canonical_hash


_SCHEMA = "portfolio-candidate-snapshot-v1"


def _nonempty(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}_must_be_non_empty")
    return value.strip()


def _canonical_as_of(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("as_of_must_be_timezone_aware_iso8601")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("as_of_must_be_timezone_aware_iso8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("as_of_must_be_timezone_aware_iso8601")
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _aware_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _reseal(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Recompute the C1 identity after adding the user-scope binding."""
    snapshot.pop("snapshot_id", None)
    snapshot.pop("input_hash", None)
    digest = canonical_hash(snapshot)
    snapshot["snapshot_id"] = f"candidate-v1:{digest}"
    snapshot["input_hash"] = digest
    return snapshot


def _block_missing_received_at(snapshot: dict[str, Any]) -> None:
    """Reject otherwise-ready rows without a timezone-aware receipt time."""
    counts = snapshot.get("counts")
    if isinstance(counts, dict):
        counts["received_at_missing_or_invalid_groups"] = 0
    candidates = snapshot.get("candidates")
    if not isinstance(candidates, list):
        return
    missing = [row for row in candidates
               if isinstance(row, dict) and _aware_datetime(row.get("received_at")) is None]
    if not missing:
        return
    missing_codes = {row.get("code") for row in missing}
    snapshot["candidates"] = [row for row in candidates
                              if not isinstance(row, dict) or row.get("code") not in missing_codes]
    record_outcomes = snapshot.get("record_outcomes")
    rejected_rows = 0
    if isinstance(record_outcomes, list):
        for outcome in record_outcomes:
            if (isinstance(outcome, dict) and outcome.get("status") == "eligible"
                    and outcome.get("code") in missing_codes):
                count = outcome.get("record_count", 1)
                rejected_rows += count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 1
                outcome["status"] = "rejected"
                outcome["reason_codes"] = ["received_at_missing_or_invalid"]
    exclusions = snapshot.get("exclusions")
    if not isinstance(exclusions, list):
        exclusions = []
        snapshot["exclusions"] = exclusions
    for row in missing:
        code = row.get("code")
        matching = next((item for item in (record_outcomes or [])
                         if isinstance(item, dict) and item.get("code") == code
                         and item.get("status") == "rejected"), None)
        exclusions.append({
            "code": code,
            "status": "rejected",
            "reason_codes": ["received_at_missing_or_invalid"],
            "record_count": matching.get("record_count", 1) if matching else 1,
            "record": deepcopy(matching.get("record", row)) if matching else deepcopy(row),
        })
    if isinstance(counts, dict):
        counts["eligible"] = max(0, counts.get("eligible", len(candidates)) - len(missing))
        counts["excluded"] = counts.get("excluded", 0) + len(missing)
        counts["records_rejected_groups"] = counts.get("records_rejected_groups", 0) + len(missing)
        counts["records_rejected_rows"] = counts.get("records_rejected_rows", 0) + rejected_rows
        counts["records_rejected"] = counts.get("records_rejected", 0) + rejected_rows
        counts["received_at_missing_or_invalid_groups"] = len(missing)
    snapshot["status"] = "data_incomplete"
    snapshot["reason_codes"] = sorted(set(snapshot.get("reason_codes", []))
                                       | {"records_rejected", "received_at_missing_or_invalid"})


def build_screener_candidate_snapshot(
    *,
    user_id: str,
    source_id: str,
    as_of: str,
    requested_codes: list,
    records: list,
    source_total: int | None = None,
    complete: bool = True,
    truncated: bool = False,
) -> dict[str, Any]:
    """Build a deterministic C1 snapshot for a complete screener result.

    ``source_total`` is the source's full match denominator, not the returned
    page length. A missing source total is marked inferred and blocks readiness;
    a truncated response also blocks readiness even when its full denominator
    is supplied.
    Malformed/missing rows, conflicts, future assessment timestamps, invalid
    requested codes, unrequested records, and denominator gaps remain in the
    C1 audit/counts and leave the snapshot blocked as ``data_incomplete``.

    A ready candidate must include a parseable timezone-aware ``received_at``
    no later than ``as_of``. The caller must supply the trusted user identity
    and actual assessment records. Hash validation checks payload integrity
    only; it does not authenticate the source, user assertion, or assessment
    reference against an external system.
    """
    owner = _nonempty(user_id, "user_id")
    source = _nonempty(source_id, "source_id")
    canonical_as_of = _canonical_as_of(as_of)
    if not isinstance(truncated, bool):
        raise ValueError("truncated_must_be_bool")
    if not isinstance(complete, bool):
        raise ValueError("complete_must_be_bool")
    if not isinstance(requested_codes, list):
        raise ValueError("requested_codes_must_be_list")
    if not isinstance(records, list):
        raise ValueError("records_must_be_list")

    source_total_reported = source_total is not None
    source_complete = complete and not truncated and source_total_reported
    snapshot = build_candidate_snapshot(
        source_id=source,
        source_kind="screen",
        as_of=canonical_as_of,
        requested_codes=deepcopy(requested_codes),
        records=deepcopy(records),
        source_total=source_total,
        complete=source_complete,
    )
    snapshot["user_id"] = owner
    snapshot["source"]["truncated"] = truncated
    snapshot["source"]["source_total_reported"] = deepcopy(source_total)
    snapshot["source"]["source_total_inferred"] = not source_total_reported
    _block_missing_received_at(snapshot)

    # C1 retains invalid requests and unrequested rows in the audit, but those
    # conditions cannot certify a complete screen candidate pool.
    counts = snapshot["counts"]
    snapshot["duplicate_policy"] = {
        "requested_codes": "collapse normalized duplicate codes for eligibility; preserve raw/unique/duplicate counts and request outcomes",
        "requested_raw_count": counts.get("requested_raw", 0),
        "requested_unique_count": counts.get("requested_unique", 0),
        "requested_duplicate_occurrences": counts.get("requested_duplicates", 0),
        "records": "identical rows for a requested code count once; conflicting duplicate groups are excluded",
        "records_raw_count": counts.get("records_raw", 0),
        "requested_code_groups": counts.get("records_requested_code_groups", 0),
        "duplicate_extra_rows": counts.get("records_duplicate_extra", 0),
        "conflicting_code_groups": counts.get("records_conflicting_codes", 0),
    }
    snapshot["evidence_authentication"] = {
        "source_and_user": "caller_asserted_not_authenticated",
        "assessment_ref": "caller_supplied_not_authenticated",
        "input_hash": "payload_integrity_only_not_authentication",
    }
    extra_blockers: list[str] = []
    if not source_total_reported:
        extra_blockers.append("source_total_missing")
    if counts.get("requested_invalid", 0):
        extra_blockers.append("requested_codes_invalid")
    if counts.get("records_unrequested", 0):
        extra_blockers.append("unrequested_records_present")
    if counts.get("source_total") != counts.get("requested_unique"):
        extra_blockers.append("source_total_mismatch")
    if extra_blockers:
        snapshot["status"] = "data_incomplete"
        snapshot["reason_codes"] = sorted(set(snapshot["reason_codes"]) | set(extra_blockers))

    return deepcopy(_reseal(snapshot))


def validate_screener_candidate_snapshot(
    snapshot: Any, *, user_id: str, as_of: str
) -> tuple[str, ...]:
    """Return sorted blocking reason codes; an empty tuple means usable.

    Validation is fail-closed: it checks the user/time/hash binding, C1 schema,
    complete source denominator, and one eligible assessment-backed candidate
    per unique requested code, including a timezone-aware receipt time no
    later than ``as_of``. It does not claim external authenticity for source,
    user, or ``assessment_ref`` values; the input hash is an integrity digest
    only.
    """
    try:
        owner = _nonempty(user_id, "user_id")
        canonical_as_of = _canonical_as_of(as_of)
    except ValueError:
        return ("validation_context_invalid",)
    if not isinstance(snapshot, dict):
        return ("snapshot_invalid",)

    reasons: set[str] = set()
    if snapshot.get("schema_version") != _SCHEMA:
        reasons.add("schema_invalid")
    if snapshot.get("user_id") != owner:
        reasons.add("user_mismatch")
    if snapshot.get("as_of") != canonical_as_of:
        reasons.add("as_of_mismatch")
    if snapshot.get("effect_status") != "not_confirmed":
        reasons.add("effect_status_invalid")
    if snapshot.get("evidence_authentication") != {
        "source_and_user": "caller_asserted_not_authenticated",
        "assessment_ref": "caller_supplied_not_authenticated",
        "input_hash": "payload_integrity_only_not_authentication",
    }:
        reasons.add("evidence_authentication_semantics_missing_or_invalid")

    digest = snapshot.get("input_hash")
    try:
        expected = canonical_hash(
            {key: value for key, value in snapshot.items() if key not in {"snapshot_id", "input_hash"}}
        )
    except (TypeError, ValueError, OverflowError):
        expected = None
    if not isinstance(digest, str) or digest != expected:
        reasons.add("input_hash_mismatch")
    if snapshot.get("snapshot_id") != f"candidate-v1:{digest}":
        reasons.add("snapshot_id_mismatch")

    source = snapshot.get("source")
    counts = snapshot.get("counts")
    requested = snapshot.get("request_outcomes")
    candidates = snapshot.get("candidates")
    duplicate_policy = snapshot.get("duplicate_policy")
    if not isinstance(source, dict) or source.get("source_kind") != "screen":
        reasons.add("source_invalid")
    else:
        if not isinstance(source.get("source_id"), str) or not source["source_id"].strip():
            reasons.add("source_invalid")
        if source.get("complete") is not True or source.get("truncated") is not False:
            reasons.add("source_incomplete")
        reported_total = source.get("source_total_reported")
        if (source.get("source_total_inferred") is not False
                or isinstance(reported_total, bool) or not isinstance(reported_total, int)):
            reasons.add("source_total_missing")
    if not isinstance(counts, dict):
        reasons.add("counts_invalid")
    else:
        unique = counts.get("requested_unique")
        total = counts.get("source_total")
        if (isinstance(unique, bool) or not isinstance(unique, int)
                or isinstance(total, bool) or not isinstance(total, int) or total != unique
                or not isinstance(source, dict) or source.get("source_total_reported") != total):
            reasons.add("source_total_mismatch")
        for field in ("requested_invalid", "missing", "records_unrequested",
                      "records_conflicting_codes", "records_rejected_groups",
                      "records_invalid_code", "received_at_missing_or_invalid_groups"):
            value = counts.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value != 0:
                reasons.add(f"{field}_nonzero_or_invalid")
        if isinstance(unique, int) and not isinstance(unique, bool):
            if not isinstance(candidates, list) or len(candidates) != unique:
                reasons.add("candidate_denominator_mismatch")
    if not isinstance(counts, dict) or not isinstance(duplicate_policy, dict):
        reasons.add("duplicate_policy_missing")
    else:
        expected_duplicates = {
            "requested_codes": "collapse normalized duplicate codes for eligibility; preserve raw/unique/duplicate counts and request outcomes",
            "requested_raw_count": counts.get("requested_raw"),
            "requested_unique_count": counts.get("requested_unique"),
            "requested_duplicate_occurrences": counts.get("requested_duplicates"),
            "records": "identical rows for a requested code count once; conflicting duplicate groups are excluded",
            "records_raw_count": counts.get("records_raw"),
            "requested_code_groups": counts.get("records_requested_code_groups"),
            "duplicate_extra_rows": counts.get("records_duplicate_extra"),
            "conflicting_code_groups": counts.get("records_conflicting_codes"),
        }
        if duplicate_policy != expected_duplicates:
            reasons.add("duplicate_policy_mismatch")
    if not isinstance(requested, list):
        reasons.add("request_outcomes_invalid")
    else:
        if any(not isinstance(row, dict) or row.get("status") != "requested" for row in requested):
            reasons.add("requested_codes_invalid")
    if not isinstance(candidates, list):
        reasons.add("candidates_invalid")
    else:
        seen: set[str] = set()
        for row in candidates:
            if not isinstance(row, dict):
                reasons.add("candidate_row_invalid")
                continue
            code = row.get("code")
            if not isinstance(code, str) or not code or code in seen:
                reasons.add("candidate_code_invalid_or_duplicate")
            else:
                seen.add(code)
            if row.get("status") != "ready":
                reasons.add("assessment_not_ready")
            if not isinstance(row.get("assessment_ref"), str) or not row["assessment_ref"].strip():
                reasons.add("assessment_ref_missing")
            score = row.get("score")
            try:
                score_valid = (not isinstance(score, bool) and isinstance(score, (int, float))
                               and math.isfinite(float(score)))
            except (OverflowError, TypeError, ValueError):
                score_valid = False
            if not score_valid:
                reasons.add("score_missing_or_invalid")
            received = _aware_datetime(row.get("received_at"))
            cutoff = _aware_datetime(canonical_as_of)
            if received is None:
                reasons.add("received_at_missing_or_invalid")
            elif cutoff is not None and received > cutoff:
                reasons.add("received_at_future")
        if isinstance(requested, list) and all(isinstance(row, dict) for row in requested):
            requested_codes = {row.get("code") for row in requested if isinstance(row.get("code"), str)}
            if requested_codes != seen:
                reasons.add("candidate_codes_mismatch")
    if snapshot.get("status") != "ready":
        reasons.add("snapshot_not_ready")
    return tuple(sorted(reasons))

