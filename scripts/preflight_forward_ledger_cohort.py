"""Read-only preflight of QFQ input coverage for the configured EOD roster."""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from data_store.stock_universe import normalize_stock_code, is_sh_sz_mainboard_code


def preflight(db_path: str, roster_path: str, target_day: str, cutoff_at: str) -> dict:
    roster_file = Path(roster_path).resolve()
    payload = json.loads(roster_file.read_text(encoding="utf-8"))
    rows = payload.get("roster", payload.get("items", [])) if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or not rows:
        return {"status": "blocked", "reason": "configured_roster_missing_or_empty"}
    codes = []
    invalid = []
    for item in rows:
        row = item if isinstance(item, dict) else {"ts_code": item}
        code = normalize_stock_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
        if not code or not is_sh_sz_mainboard_code(code):
            invalid.append(str(row.get("ts_code") or row.get("code") or ""))
        else:
            codes.append(code)
    duplicates = sorted(code for code in set(codes) if codes.count(code) > 1)
    if invalid or duplicates:
        return {"status": "blocked", "reason": "configured_roster_invalid_or_duplicate",
                "invalid_codes": invalid, "duplicate_codes": duplicates,
                "configured_count": len(rows)}
    cutoff = datetime.fromisoformat(cutoff_at.replace("Z", "+00:00"))
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        return {"status": "blocked", "reason": "cutoff_must_be_timezone_aware"}
    db = Path(db_path).resolve()
    if not db.is_file():
        return {"status": "blocked", "reason": "database_missing", "database": str(db)}
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        from analysis.forward_ledger import _load_latest_verified_qfq, _calendar_open_status
        filter_codes = set(codes)
        filter_codes.update(code + (".SH" if code.startswith("6") else ".SZ") for code in codes)
        open_status = _calendar_open_status(conn, target_day)
        series, refs = _load_latest_verified_qfq(
            conn, min_bars=25, codes_filter=filter_codes,
            observation_cutoff_at=cutoff.isoformat(), max_bar_date=target_day,
            return_refs=True,
        )
    finally:
        conn.close()
    normalized = {}
    for stored in series:
        code = normalize_stock_code(stored)
        bars = series.get(stored) or []
        ref = refs.get(stored) or {}
        # History through an earlier session is useful for diagnostics, but it
        # is not a same-day EOD input and must not count as roster coverage.
        if (code and bars and str(bars[-1].get("date") or "")[:10] == target_day
                and str(ref.get("adjustment_anchor_date") or "")[:10] == target_day):
            normalized[code] = stored
    complete = sorted(code for code in codes if code in normalized)
    missing = sorted(set(codes) - set(complete))
    return {
        "status": "qfq_complete" if open_status is True and not missing else "qfq_incomplete",
        "target_day": target_day,
        "observation_cutoff_at": cutoff.isoformat(),
        "official_calendar_open": open_status,
        "roster_path": str(roster_file),
        "configured_count": len(codes),
        "verified_qfq_count": len(complete),
        "missing_qfq_count": len(missing),
        "verified_codes": complete,
        "missing_codes": missing,
        "input_refs": {
            code: {
                "batch_id": refs[stored].get("batch_id"),
                "received_at": refs[stored].get("received_at"),
                "adjustment_contract_id": refs[stored].get("adjustment_contract_id"),
                "adjustment_anchor_date": refs[stored].get("adjustment_anchor_date"),
                "payload_sha256": refs[stored].get("payload_sha256"),
            }
            for code, stored in normalized.items() if code in complete
        },
        "identity_and_eod_manifest": "not_assessed_by_qfq_only_preflight",
        "database_mode": "read_only",
        "external_requests": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--roster", required=True)
    parser.add_argument("--target-day", required=True, help="YYYY-MM-DD")
    parser.add_argument("--cutoff", required=True, help="timezone-aware ISO-8601")
    args = parser.parse_args()
    try:
        result = preflight(args.db, args.roster, args.target_day, args.cutoff)
    except (OSError, ValueError, sqlite3.Error) as exc:
        result = {"status": "blocked", "reason": type(exc).__name__, "detail": str(exc)}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if result.get("status") == "qfq_complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
