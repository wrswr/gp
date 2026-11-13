"""Point-in-time industry breadth diagnostics for the H05 shadow candidate.

This module is deliberately pure and read-only.  It accepts already-frozen
point-in-time member/outcome rows and never fetches current constituents,
changes production scores, or turns missing outcomes into neutral values.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


SCHEMA_VERSION = "h05-industry-breadth-outcome-diagnostic-v2"
PRODUCTION_ROLE = "research_candidate_shadow_only"
ARTIFACT_ROLE = "outcome_diagnostic"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _same_day(value: Any, expected: str) -> bool:
    text = _text(value)
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text == expected


def _normalize_day(value: Any) -> str:
    text = _text(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def _empty_result(*, target_code: str, anchor_date: str,
                  reason_codes: list[str], eligible_n: int = 0,
                  unknown_n: int = 0) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "production_role": PRODUCTION_ROLE,
        "artifact_role": ARTIFACT_ROLE,
        "status": "unknown",
        "formal_usable_for_prediction": False,
        "target_code": target_code,
        "anchor_date": anchor_date,
        "eligible_member_n": eligible_n,
        "valid_member_n": 0,
        "unknown_member_n": unknown_n,
        "coverage": None,
        "observed_up_breadth": None,
        "observed_down_breadth": None,
        "observed_flat_breadth": None,
        "up_minus_down_breadth": None,
        "admissible_up_breadth_range": None,
        "member_codes": [],
        "reason_codes": reason_codes,
    }


def build_industry_breadth_diagnostic(
    *,
    target_code: str,
    anchor_date: str,
    members: Iterable[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Compute one frozen H05 breadth observation without using future state.

    Each member row must carry the same point-in-time snapshot date as the
    anchor, a verified source-contract marker, matching calendar hashes, and a
    three-day outcome in ``return_pct``.  Missing outcomes remain in the
    denominator as ``unknown``; they are never imputed as flat.
    """
    target = _text(target_code).zfill(6)
    anchor = _normalize_day(anchor_date)
    if len(target) != 6 or not target.isdigit():
        return _empty_result(
            target_code=target, anchor_date=anchor,
            reason_codes=["target_code_invalid"],
        )
    if not anchor:
        return _empty_result(
            target_code=target, anchor_date=anchor,
            reason_codes=["anchor_date_missing"],
        )
    rows = list(members or [])
    if not rows:
        return _empty_result(
            target_code=target, anchor_date=anchor,
            reason_codes=["pit_member_snapshot_missing"],
        )

    seen: set[str] = set()
    eligible_rows: list[Mapping[str, Any]] = []
    reason_codes: set[str] = set()
    for row in rows:
        code = _text(row.get("code") or row.get("instrument"))
        if len(code) != 6 or not code.isdigit():
            reason_codes.add("member_code_invalid")
            continue
        code = code.zfill(6)
        if code == target:
            continue
        if code in seen:
            reason_codes.add("duplicate_member_code")
            continue
        seen.add(code)
        eligible_rows.append(row)

    if not eligible_rows:
        return _empty_result(
            target_code=target, anchor_date=anchor,
            reason_codes=sorted(reason_codes or {"member_snapshot_empty_after_target_exclusion"}),
        )

    up = down = flat = unknown = 0
    valid_codes: list[str] = []
    for row in eligible_rows:
        code = _text(row.get("code") or row.get("instrument")).zfill(6)
        if not _same_day(row.get("snapshot_as_of") or row.get("member_as_of"), anchor):
            unknown += 1
            reason_codes.add("pit_member_snapshot_mismatch")
            continue
        if row.get("source_contract_verified") is not True:
            unknown += 1
            reason_codes.add("member_source_contract_unverified")
            continue
        if _text(row.get("label_rule_version")) != "next_3_valid_stock_bars_v1":
            unknown += 1
            reason_codes.add("member_label_rule_unconfirmed")
            continue
        calendar_hash = _text(row.get("calendar_sha256"))
        target_calendar_hash = _text(row.get("target_calendar_sha256") or calendar_hash)
        if not calendar_hash or calendar_hash != target_calendar_hash:
            unknown += 1
            reason_codes.add("member_calendar_mismatch")
            continue
        return_pct = _number(row.get("return_pct"))
        if return_pct is None:
            unknown += 1
            reason_codes.add("member_outcome_unknown")
            continue
        valid_codes.append(code)
        if return_pct > 0:
            up += 1
        elif return_pct < 0:
            down += 1
        else:
            flat += 1

    eligible_n = len(eligible_rows)
    valid_n = up + down + flat
    coverage = valid_n / eligible_n if eligible_n else None
    if valid_n == 0:
        return _empty_result(
            target_code=target, anchor_date=anchor,
            reason_codes=sorted(reason_codes or {"member_outcomes_unknown"}),
            eligible_n=eligible_n, unknown_n=unknown,
        ) | {"member_codes": valid_codes, "coverage": coverage}

    observed_up = up / valid_n
    observed_down = down / valid_n
    observed_flat = flat / valid_n
    lower = up / eligible_n if eligible_n else None
    upper = (up + unknown) / eligible_n if eligible_n else None
    return {
        "schema_version": SCHEMA_VERSION,
        "production_role": PRODUCTION_ROLE,
        "artifact_role": ARTIFACT_ROLE,
        "status": "ready" if not reason_codes else "unknown",
        "formal_usable_for_prediction": False,
        "target_code": target,
        "anchor_date": anchor,
        "eligible_member_n": eligible_n,
        "valid_member_n": valid_n,
        "unknown_member_n": unknown,
        "coverage": coverage,
        "up_n": up,
        "down_n": down,
        "flat_n": flat,
        "observed_up_breadth": observed_up,
        "observed_down_breadth": observed_down,
        "observed_flat_breadth": observed_flat,
        "up_minus_down_breadth": (up - down) / valid_n,
        "admissible_up_breadth_range": [lower, upper],
        "member_codes": valid_codes,
        "reason_codes": sorted(reason_codes),
    }


__all__ = ["SCHEMA_VERSION", "PRODUCTION_ROLE", "build_industry_breadth_diagnostic"]
