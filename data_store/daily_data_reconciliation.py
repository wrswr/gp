"""One canonical merge policy for daily bars returned by multiple providers.

Provider-specific parsing belongs at the edge (``ohlcv_fetch``).  This module
only receives already normalized OHLCV rows, deduplicates them by security and
trade date, compares rows whose price bases are provably equivalent, and
returns one canonical row plus an auditable reconciliation record.
"""
from __future__ import annotations

import hashlib
import json
import math
from itertools import combinations
from typing import Any, Iterable, Mapping


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _amount_valid_for_volume(amount: Any, volume: Any) -> bool:
    """A traded bar needs positive turnover; a zero-volume bar needs zero turnover."""
    amount_value, volume_value = _number(amount), _number(volume)
    if amount_value is None or volume_value is None or amount_value < 0 or volume_value < 0:
        return False
    return (amount_value > 0 and volume_value > 0) or (amount_value == 0 and volume_value == 0)


def _basis_key(row: Mapping[str, Any]) -> tuple[str, str] | None:
    contract = row.get("adjustment_contract")
    if not isinstance(contract, Mapping):
        return None
    mode = str(contract.get("adjustment_mode") or row.get("adjustment_basis") or "").lower()
    reference_status = str(contract.get("basis_reference_status") or "").lower()
    reference = str(contract.get("basis_reference") or "").lower()
    # Raw/unadjusted data has an explicit common basis.  Adjusted series can be
    # compared only when the provider identifies the same adjustment anchor.
    if mode == "raw" and reference_status == "known" and reference == "unadjusted":
        return ("raw", "unadjusted")
    if mode in {"qfq", "hfq"} and reference_status == "known" and reference:
        return (mode, reference)
    return None


def _close_enough(a: Any, b: Any, *, relative: float, absolute: float) -> bool:
    left, right = _number(a), _number(b)
    if left is None or right is None:
        # A missing optional field is unknown, not a mismatch and not zero.
        return True
    return abs(left - right) <= max(absolute, relative * max(abs(left), abs(right), 1.0))


def _agree(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    for field in ("open", "high", "low", "close"):
        # A-share equity quotes use a one-fen tick; percentage tolerance would
        # silently accept several ticks on higher-priced securities.
        if not _close_enough(a.get(field), b.get(field), relative=0.0, absolute=0.011):
            return False
    if not _close_enough(a.get("volume"), b.get("volume"), relative=0.01, absolute=100.0):
        return False
    if not _close_enough(a.get("amount"), b.get("amount"), relative=0.01, absolute=1_000.0):
        return False
    return True


def _digest(row: Mapping[str, Any]) -> str:
    values = {key: row.get(key) for key in ("open", "high", "low", "close", "volume", "amount")}
    raw = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _valid(row: Mapping[str, Any]) -> bool:
    values = {field: _number(row.get(field)) for field in ("open", "high", "low", "close")}
    if any(value is None or value <= 0 for value in values.values()):
        return False
    return (
        values["low"] <= min(values["open"], values["close"])
        and max(values["open"], values["close"]) <= values["high"]
        and values["low"] <= values["high"]
    )


def reconcile_daily_candidates(
    candidates: Iterable[Mapping[str, Any]],
    *,
    source_priority: Iterable[str] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deduplicate candidates and select one row per security/date.

    Multiple provider results are a union, not a strict intersection: a source
    that is temporarily unavailable must not erase a valid fallback row.  The
    overlap is used for corroboration only when adjustment basis is known to
    match.  A two-way disagreement is excluded instead of averaged.

    Returns ``(selected_rows, reports)``.  Every report is suitable for the EOD
    request ledger and contains hashes rather than duplicate full provider
    payloads.
    """
    priority = {str(source): index for index, source in enumerate(source_priority)}
    grouped: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for candidate in candidates or ():
        row = dict(candidate)
        code = str(row.get("ts_code") or "").strip().upper()
        day = str(row.get("trade_date") or row.get("timestamps") or "").strip()[:10].replace("-", "")
        source = str(row.get("source_id") or "unknown").strip().lower()
        if not code or len(day) != 8 or not day.isdigit() or not _valid(row):
            continue
        row["ts_code"], row["trade_date"], row["source_id"] = code, day, source
        row["timestamps"] = f"{day[:4]}-{day[4:6]}-{day[6:]} 00:00:00"
        row["volume"] = _number(row.get("volume"))
        row["amount"] = _number(row.get("amount"))
        if row["amount"] == 0 and row["volume"] is not None and row["volume"] > 0:
            # Preserve the raw zero in the immutable provider observation, but
            # do not treat it as turnover for a bar that traded shares. This
            # lets an agreeing source fill the optional field without replacing
            # valid OHLCV or manufacturing a numeric estimate.
            row["field_quality"] = {
                **(row.get("field_quality") if isinstance(row.get("field_quality"), dict) else {}),
                "amount": {
                    "status": "invalid_observation",
                    "observed_value": 0,
                    "reason": "zero_amount_with_positive_volume",
                    "source_id": source,
                },
            }
            row["amount"] = None
        # Logical providers (e.g. direct Eastmoney and efinance) contribute
        # at most one candidate. Preserve the latest received row per source.
        source_rows = grouped.setdefault((code, day), {})
        previous = source_rows.get(source)
        if previous is None or str(row.get("provider_received_at") or "") >= str(previous.get("provider_received_at") or ""):
            source_rows[source] = row

    selected: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    for (code, day), by_source in sorted(grouped.items()):
        rows = list(by_source.values())
        rows.sort(key=lambda item: (priority.get(item["source_id"], len(priority)), item["source_id"]))
        comparable = [row for row in rows if _basis_key(row) is not None]
        selected_row: dict[str, Any] | None = None
        status = "single_source"
        supporting: list[str] = []
        conflicting: list[str] = []

        # Compare against the priority source when possible.  If it has an
        # unknown/adjusted basis, do not compare its prices to raw bars.
        preferred = rows[0]
        preferred_basis = _basis_key(preferred)
        cohort = [row for row in comparable if _basis_key(row) == preferred_basis] if preferred_basis else []
        if not cohort:
            selected_row = preferred
            status = "single_source" if len(rows) == 1 else "sources_not_comparable"
        elif len(cohort) == 1:
            selected_row = preferred
            status = "single_source" if len(rows) == 1 else "sources_not_comparable"
            supporting = [row["source_id"] for row in rows if row is not preferred]
        else:
            # Find the largest mutually agreeing subset.  Provider counts are
            # small, so exhaustive subsets are deterministic and inexpensive.
            best: list[dict[str, Any]] = []
            for size in range(len(cohort), 0, -1):
                matches = [list(group) for group in combinations(cohort, size)
                           if all(_agree(a, b) for a, b in combinations(group, 2))]
                if matches:
                    best = matches
                    break
            unique_best = {tuple(sorted(row["source_id"] for row in group)): group for group in best}
            if len(unique_best) != 1 or len(next(iter(unique_best.values()))) <= len(cohort) / 2:
                status = "conflict_unresolved"
                conflicting = [row["source_id"] for row in cohort]
            else:
                consensus = next(iter(unique_best.values()))
                consensus.sort(key=lambda item: (priority.get(item["source_id"], len(priority)), item["source_id"]))
                selected_row = consensus[0]
                supporting = [row["source_id"] for row in consensus]
                conflicting = [row["source_id"] for row in cohort if row not in consensus]
                status = "corroborated" if len(consensus) == len(cohort) else "majority_agreement"

        report = {
            "ts_code": code,
            "trade_date": day,
            "status": status,
            "selected_source": selected_row.get("source_id") if selected_row else None,
            "candidate_sources": [row["source_id"] for row in rows],
            "comparable_sources": [row["source_id"] for row in cohort],
            "supporting_sources": supporting,
            "conflicting_sources": conflicting,
            "candidate_sha256": {row["source_id"]: _digest(row) for row in rows},
        }
        if len(rows) > 1 and status in {
            "sources_not_comparable", "majority_agreement", "conflict_unresolved",
        }:
            # Keep enough normalized evidence to explain why a row was
            # downgraded/excluded, without duplicating provider response blobs.
            report["candidate_values"] = [
                {
                    "source_id": row["source_id"],
                    "adjustment_basis": row.get("adjustment_basis", "unknown"),
                    "adjustment_contract": row.get("adjustment_contract") or {},
                    **{field: row.get(field) for field in (
                        "open", "high", "low", "close", "volume", "amount",
                    )},
                }
                for row in rows
            ]
        reports.append(report)
        if selected_row:
            selected_row = dict(selected_row)
            selected_row["source_reconciliation_status"] = status
            selected_row["supporting_sources"] = supporting
            selected_row["candidate_sources"] = [row["source_id"] for row in rows]
            selected.append(selected_row)

    return selected, reports
