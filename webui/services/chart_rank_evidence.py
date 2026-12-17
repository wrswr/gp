"""Read-only M1 evidence for an exact chart price input; never promotes a prior rank."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from data_store.connection import readonly_conn
from analysis.forward_ledger import (
    M1_MODEL_ID, M1_MODEL_VERSION, _aware_utc, _local_day, _rank, _load_latest_verified_qfq, _calendar_open_status, read_verified_m1_cohort, m1_row_matches_price,
)


def read_chart_m1_rank(code, day, cutoff, batch_id, payload_sha256):
    base = {"status": "unavailable", "rank_percentile": None, "signal_date": day,
            "pool_id": None, "pool_count": None}
    chart_evidence = None
    def fail(reason, **extra):
        return {**base, "reason": reason, "chart_evidence": chart_evidence, **extra}
    def finite(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    try:
        date.fromisoformat(day)
        cut = _aware_utc(cutoff)
        if (not cut or cut > datetime.now(timezone.utc)
                or cut.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() < day
                or not batch_id or len(payload_sha256 or "") != 64
                or any(c not in "0123456789abcdefABCDEF" for c in payload_sha256)):
            return fail("invalid_input_contract")
    except (TypeError, ValueError):
        return fail("invalid_input_contract")
    try:
        with readonly_conn() as conn:
            if conn is None:
                return fail("local_store_unavailable")
            if _calendar_open_status(conn, day) is not True:
                return fail("official_session_unverified")
            series, refs = _load_latest_verified_qfq(
                conn, min_bars=25, codes_filter={code}, observation_cutoff_at=cutoff,
                max_bar_date=day, return_refs=True)
            ref, bars = refs.get(code) or {}, series.get(code) or []
            if (not bars or bars[-1]["date"] != day or ref.get("batch_id") != batch_id
                    or str(ref.get("payload_sha256") or "").lower() != payload_sha256.lower()
                    or ref.get("adjustment_anchor_date") != day):
                return fail("chart_input_not_verified")
            # These diagnostics use the exact verified chart batch, independently of rank availability.
            from analysis.chip_distribution import compute_chip_distribution
            from analysis.price_action_assessment import assess_daily_price_action
            import pandas as pd
            recent = bars[-120:]
            volume_ok = len(recent) >= 20 and all(finite(b.get("volume")) and b["volume"] > 0 for b in recent)
            chips = compute_chip_distribution(recent, include_profile=True) if volume_ok else None
            action = assess_daily_price_action(pd.DataFrame(recent))
            chart_evidence = {"code": code, "day": day, "batch_id": batch_id,
                              "payload_sha256": payload_sha256.lower(),
                              "chips": chips if chips and chips.get("available") else None,
                              "price_action": action if action.get("available") else None}
            cohort, reason = read_verified_m1_cohort(conn, day, cutoff)
            if reason:
                return fail(reason)
            row = cohort.get(code)
            if not row:
                old = conn.execute("""SELECT MAX(signal_date) FROM forward_prediction_ledger
                    WHERE code=? AND model_id=? AND model_version=? AND signal_date<?""",
                    (code, M1_MODEL_ID, M1_MODEL_VERSION, day)).fetchone()[0]
                return fail("no_same_day_rank", previous_signal_date=old)
            if not m1_row_matches_price(row, ref, bars[-1]["close"], day):
                return fail("rank_input_mismatch")
            rows = list(cohort.values())
            identities = sorted((r["code"], r["input_batch_id"], r["input_payload_sha256"],
                                 r["input_adjustment_contract_id"]) for r in rows)
            fingerprint = hashlib.sha256(json.dumps(identities, separators=(",", ":")).encode()).hexdigest()
            return {"status": "available", "rank_percentile": row["rank_percentile"], "signal_date": day,
                    "pool_id": "ledger-cohort-sha256:" + fingerprint, "pool_count": len(rows),
                    "model_version": M1_MODEL_VERSION, "generated_at": row["generated_at"],
                    "recorded_risk_features": row.get("recorded_risk_features"),
                    "full_risk_evidence_status": "not_frozen_in_ledger",
                    "chart_evidence": chart_evidence, "reason": None}
    except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError) as exc:
        return fail("local_rank_read_failed", error_type=type(exc).__name__)
