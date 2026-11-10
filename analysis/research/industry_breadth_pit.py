"""Point-in-time industry breadth for the research M1 candidate.

This module is intentionally pure and read-only. Callers provide an already
frozen member snapshot and the corresponding *past* three-bar returns that
were available at the decision cutoff. It never fetches current constituents,
uses future labels, fills missing members, or changes production scoring.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timezone
import hashlib
import json
import math
import re
from typing import Any


SCHEMA_VERSION = "industry-breadth-pit-v1"
FACTOR_ID = "industry_breadth_3d"
FACTOR_VERSION = "industry-breadth-pit-v1"
RETURN_VERSION = "daily-p0-v1"
PRODUCTION_ROLE = "research_candidate_shadow_only"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_KNOWN_EXCLUDED = {"delisted", "inactive", "not_eligible", "not_listed", "suspended"}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else str(value or "").strip()


def _code(value: Any) -> str:
    text = _text(value)
    if text.isdigit() and len(text) <= 6:
        return text.zfill(6)
    return ""


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _instant(value: Any) -> datetime | None:
    """Parse a date or timezone-aware ISO timestamp without guessing time."""
    text = _text(value)
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return datetime.combine(date.fromisoformat(text), datetime.min.time(), tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def _is_date_only(value: Any) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", _text(value)))


def _hash_json(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _hash_ok(value: Any) -> bool:
    return isinstance(value, str) and bool(_HASH_RE.fullmatch(value.strip()))


def _empty(
    *, target_code: str, anchor_at: str, feature_cutoff: str,
    reason_codes: Iterable[str], member_roster: list[dict[str, Any]],
    eligible_member_n: int = 0, excluded_member_n: int = 0,
    unknown_member_n: int = 0, valid_member_n: int = 0,
    up_n: int = 0, down_n: int = 0, flat_n: int = 0,
    member_codes: list[str] | None = None,
    admissible_breadth_range: list[float | None] | None = None,
    industry_id: str | None = None,
    unknown_reasons: Counter[str] | None = None,
    excluded_reasons: Counter[str] | None = None,
    valid_row_hashes: list[str] | None = None,
) -> dict[str, Any]:
    roster_hash = _hash_json(member_roster)
    row_hashes = sorted(valid_row_hashes or [])
    return {
        "schema_version": SCHEMA_VERSION,
        "factor_id": FACTOR_ID,
        "factor_version": FACTOR_VERSION,
        "return_version": RETURN_VERSION,
        "production_role": PRODUCTION_ROLE,
        "formal_usable_for_prediction": False,
        "status": "unknown",
        "target_code": target_code,
        "industry_id": industry_id,
        "anchor_at": anchor_at,
        "feature_cutoff": feature_cutoff,
        "member_roster_n": len(member_roster),
        "eligible_member_n": eligible_member_n,
        "valid_member_n": valid_member_n,
        "excluded_member_n": excluded_member_n,
        "unknown_member_n": unknown_member_n,
        "coverage": None,
        "up_n": up_n,
        "down_n": down_n,
        "flat_n": flat_n,
        "value": None,
        "up_minus_down_breadth": None,
        "admissible_breadth_range": admissible_breadth_range,
        "member_codes": list(member_codes or []),
        "member_roster_sha256": roster_hash,
        "row_hashes_sha256": _hash_json(row_hashes),
        "row_hashes": row_hashes,
        "reason_codes": sorted({str(item) for item in reason_codes if str(item)}),
        "unknown_reasons": dict(sorted((unknown_reasons or Counter()).items())),
        "excluded_reasons": dict(sorted((excluded_reasons or Counter()).items())),
    }


def build_industry_breadth_pit(
    *,
    target_code: str,
    anchor_at: str,
    feature_cutoff: str,
    target_context: Mapping[str, Any] | None,
    members: Iterable[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Build one PIT breadth observation from a frozen member snapshot.

    Each member row must contain ``return_3d`` computed from bars ending at
    ``anchor_at`` (not the future ``next_3_valid_stock_bars_v1`` label), an
    availability timestamp no later than ``feature_cutoff``, a verified source
    contract, matching calendar/adjustment/source identities and a row hash.
    Known ineligible members may be excluded with ``known_ineligible=true``;
    any expected member whose evidence is missing or late remains ``unknown``.
    """
    normalized_target = _code(target_code)
    context = dict(target_context or {})
    anchor_time = _instant(anchor_at)
    cutoff_time = _instant(feature_cutoff)
    anchor_date = anchor_time.date() if anchor_time is not None else None
    roster: list[dict[str, Any]] = []
    if not normalized_target:
        return _empty(target_code=_text(target_code), anchor_at=_text(anchor_at),
                      feature_cutoff=_text(feature_cutoff), reason_codes=["target_code_invalid"],
                      member_roster=roster)
    if anchor_time is None:
        return _empty(target_code=normalized_target, anchor_at=_text(anchor_at),
                      feature_cutoff=_text(feature_cutoff), reason_codes=["anchor_at_invalid"],
                      member_roster=roster)
    if cutoff_time is None:
        return _empty(target_code=normalized_target, anchor_at=_text(anchor_at),
                      feature_cutoff=_text(feature_cutoff), reason_codes=["feature_cutoff_invalid"],
                      member_roster=roster)
    if ((anchor_date is not None and _is_date_only(anchor_at) and cutoff_time.date() > anchor_date)
            or (anchor_date is not None and not _is_date_only(anchor_at) and cutoff_time > anchor_time)):
        return _empty(target_code=normalized_target, anchor_at=_text(anchor_at),
                      feature_cutoff=_text(feature_cutoff), reason_codes=["feature_cutoff_after_anchor"],
                      member_roster=roster)

    target_industry = _text(context.get("industry_id"))
    expected_calendar = _text(context.get("calendar_sha256"))
    expected_adjustment = _text(context.get("adjustment_version"))
    expected_source = _text(context.get("source_id"))
    expected_source_revision = _text(context.get("source_revision"))
    contract_reasons: list[str] = []
    if not target_industry:
        contract_reasons.append("target_industry_unknown")
    if not _hash_ok(expected_calendar):
        contract_reasons.append("target_calendar_hash_missing")
    if not expected_adjustment:
        contract_reasons.append("target_adjustment_version_missing")
    if not expected_source:
        contract_reasons.append("target_source_missing")
    if contract_reasons:
        return _empty(target_code=normalized_target, anchor_at=_text(anchor_at),
                      feature_cutoff=_text(feature_cutoff), reason_codes=contract_reasons,
                      member_roster=roster)

    raw_members = list(members or [])
    if not raw_members:
        return _empty(target_code=normalized_target, anchor_at=_text(anchor_at),
                      feature_cutoff=_text(feature_cutoff), reason_codes=["pit_member_snapshot_missing"],
                      member_roster=roster)

    seen: set[str] = set()
    unknown_reasons: Counter[str] = Counter()
    excluded_reasons: Counter[str] = Counter()
    reason_codes: set[str] = set()
    valid: list[tuple[str, float, str]] = []
    unknown_n = 0
    excluded_n = 0

    for raw in raw_members:
        row = dict(raw) if isinstance(raw, Mapping) else {}
        member_code = _code(row.get("instrument_id") or row.get("code") or row.get("instrument"))
        roster.append({
            "code": member_code or _text(row.get("instrument_id") or row.get("code")),
            "industry_id": _text(row.get("industry_id")),
            "membership_valid_from": _text(row.get("membership_valid_from")),
            "membership_valid_to": _text(row.get("membership_valid_to")),
            "membership_available_at": _text(row.get("membership_available_at")),
            "known_ineligible": row.get("known_ineligible") is True,
            "row_sha256": _text(row.get("row_sha256")),
        })
        if not member_code:
            unknown_n += 1
            unknown_reasons["member_code_invalid"] += 1
            reason_codes.add("member_code_invalid")
            continue
        if member_code == normalized_target:
            continue
        if member_code in seen:
            unknown_n += 1
            unknown_reasons["duplicate_member_code"] += 1
            reason_codes.add("duplicate_member_code")
            continue
        seen.add(member_code)

        status = _text(row.get("member_status")).lower()
        if row.get("known_ineligible") is True or (status in _KNOWN_EXCLUDED and row.get("status_verified") is True):
            excluded_n += 1
            excluded_reasons[_text(row.get("exclusion_reason")) or status or "known_ineligible_member"] += 1
            continue

        row_reasons: list[str] = []
        if _text(row.get("industry_id")) != target_industry:
            row_reasons.append("member_industry_unknown_or_mismatch")
        membership_available = _instant(row.get("membership_available_at"))
        if membership_available is None or membership_available > cutoff_time:
            row_reasons.append("membership_not_available_by_cutoff")
        valid_from = _instant(row.get("membership_valid_from"))
        valid_to = _instant(row.get("membership_valid_to")) if row.get("membership_valid_to") else None
        if (valid_from is None or anchor_date is None or valid_from.date() > anchor_date
                or (valid_to is not None and anchor_date >= valid_to.date())):
            row_reasons.append("membership_not_valid_at_anchor")
        if row.get("source_contract_verified") is not True:
            row_reasons.append("member_source_contract_unverified")
        if _text(row.get("source_id")) != expected_source:
            row_reasons.append("member_source_mismatch")
        if expected_source_revision and _text(row.get("source_revision")) != expected_source_revision:
            row_reasons.append("member_source_revision_mismatch")
        if _text(row.get("calendar_sha256")) != expected_calendar:
            row_reasons.append("member_calendar_mismatch")
        if _text(row.get("adjustment_version")) != expected_adjustment:
            row_reasons.append("member_adjustment_mismatch")
        if _text(row.get("return_3d_version")) != RETURN_VERSION:
            row_reasons.append("member_return_version_mismatch")
        return_available = _instant(row.get("return_available_at"))
        if return_available is None or return_available > cutoff_time:
            row_reasons.append("return_not_available_by_cutoff")
        return_value = _finite_number(row.get("return_3d"))
        if return_value is None:
            row_reasons.append("member_past_return_unknown")
        row_hash = _text(row.get("row_sha256"))
        if not _hash_ok(row_hash):
            row_reasons.append("member_row_hash_missing")

        if row_reasons:
            unknown_n += 1
            for reason in row_reasons:
                unknown_reasons[reason] += 1
                reason_codes.add(reason)
            continue
        valid.append((member_code, float(return_value), row_hash))

    eligible_n = len(seen)
    valid_n = len(valid)
    denominator_n = valid_n + unknown_n
    coverage = valid_n / denominator_n if denominator_n else None
    row_hashes = [item[2] for item in valid]
    if unknown_n or valid_n == 0:
        up = sum(1 for _, value, _ in valid if value > 0)
        down = sum(1 for _, value, _ in valid if value < 0)
        flat = valid_n - up - down
        breadth_low = breadth_high = None
        if denominator_n:
            unknown_direction = unknown_n
            breadth_low = (up - down - unknown_direction) / denominator_n
            breadth_high = (up - down + unknown_direction) / denominator_n
        return _empty(target_code=normalized_target, anchor_at=_text(anchor_at),
                      feature_cutoff=_text(feature_cutoff),
                      reason_codes=reason_codes or {"member_outcomes_unknown"},
                      member_roster=roster, eligible_member_n=eligible_n,
                      excluded_member_n=excluded_n, unknown_member_n=unknown_n,
                      valid_member_n=valid_n, up_n=up, down_n=down, flat_n=flat,
                      member_codes=[item[0] for item in valid],
                      admissible_breadth_range=[breadth_low, breadth_high],
                      industry_id=target_industry,
                      unknown_reasons=unknown_reasons, excluded_reasons=excluded_reasons,
                      valid_row_hashes=row_hashes) | {"coverage": coverage}

    up = sum(1 for _, value, _ in valid if value > 0)
    down = sum(1 for _, value, _ in valid if value < 0)
    flat = valid_n - up - down
    value = (up - down) / valid_n
    return {
        "schema_version": SCHEMA_VERSION,
        "factor_id": FACTOR_ID,
        "factor_version": FACTOR_VERSION,
        "return_version": RETURN_VERSION,
        "production_role": PRODUCTION_ROLE,
        "formal_usable_for_prediction": False,
        "status": "ready",
        "target_code": normalized_target,
        "industry_id": target_industry,
        "anchor_at": _text(anchor_at),
        "feature_cutoff": _text(feature_cutoff),
        "member_roster_n": len(roster),
        "eligible_member_n": eligible_n,
        "valid_member_n": valid_n,
        "excluded_member_n": excluded_n,
        "unknown_member_n": 0,
        "coverage": coverage,
        "up_n": up,
        "down_n": down,
        "flat_n": flat,
        "value": value,
        "up_minus_down_breadth": value,
        "admissible_breadth_range": [value, value],
        "member_codes": [item[0] for item in valid],
        "member_roster_sha256": _hash_json(roster),
        "row_hashes_sha256": _hash_json(sorted(row_hashes)),
        "row_hashes": sorted(row_hashes),
        "reason_codes": sorted(reason_codes),
        "unknown_reasons": {},
        "excluded_reasons": dict(sorted(excluded_reasons.items())),
    }


__all__ = ["FACTOR_ID", "FACTOR_VERSION", "PRODUCTION_ROLE", "RETURN_VERSION", "SCHEMA_VERSION", "build_industry_breadth_pit"]

