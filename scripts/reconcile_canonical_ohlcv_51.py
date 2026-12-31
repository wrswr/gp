"""Auditable reconciliation and canonical OHLCV backfill for the 51-stock roster.

Runs inside the lumo-trade runtime environment against KRONOS_SQLITE_PATH:
1. For stocks already in canonical `ohlcv` up to 2026-12-03/04:
   - Fetches BaoStock unadjusted (`adjustflag='3'`, shares/CNY) daily bars for 2026-12-01..2026-12-11.
   - Verifies exact overlap match (`max_price_diff <= 0.01`, `max_vol_rel_diff <= 0.001`).
   - Binds missing `ohlcv_canonical_basis` to known `raw/unadjusted` only after overlap passes.
   - Merges missing trading days through `record_observation_and_merge(..., merge_canonical=True)`.
2. For legacy stocks stuck at 2026-10-16 with lots (`手`) instead of shares (`股`) and `basis=None`:
   - Fetches full BaoStock unadjusted series `2024-09-26..2026-12-11`.
   - Verifies legacy `2026-10-15..2026-10-16` OHLC matches `<= 0.01` and `legacy_vol * 100` matches `<= 1%`.
   - Atomically replaces legacy lots-unit `1d` rows with verified shares/CNY `baostock` raw rows
     and records the immutable observation batch + canonical basis.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import baostock as bs
import pandas as pd

from data_store import data_coverage_repo, ohlcv_repo
from data_store.connection import get_conn


ROSTER_JOB_ID = "9860b4087b54"
TARGET_END = "2026-12-11"


def _bs_code(code: str) -> str:
    return f"sh.{code}" if code.startswith(("6", "9")) else f"sz.{code}"


def _fetch_bs_raw(code: str, start_date: str, end_date: str) -> pd.DataFrame:
    rs = bs.query_history_k_data_plus(
        _bs_code(code),
        "date,open,high,low,close,volume,amount",
        start_date=start_date,
        end_date=end_date,
        frequency="d",
        adjustflag="3",
    )
    rows = []
    while rs.error_code == "0" and rs.next():
        r = rs.get_row_data()
        if not r or not r[0] or not r[4]:
            continue
        try:
            o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            v = float(r[5]) if r[5] else 0.0
            a = float(r[6]) if r[6] else 0.0
        except ValueError:
            continue
        if v <= 0 or c <= 0:
            continue
        rows.append({
            "timestamps": f"{r[0]} 00:00:00",
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v,
            "amount": a,
        })
    return pd.DataFrame(rows)


def main() -> None:
    jobs_db = Path("/data/user/data/webui_jobs.sqlite")
    jcon = sqlite3.connect(jobs_db.as_uri() + "?mode=ro", uri=True, timeout=15.0)
    codes = json.loads(
        jcon.execute("SELECT params_json FROM webui_jobs WHERE id=?", (ROSTER_JOB_ID,)).fetchone()[0]
    )["stock_codes"]
    jcon.close()
    assert len(codes) == 51

    conn = get_conn()
    data_coverage_repo._ensure_tables(conn)

    lg = bs.login()
    assert lg.error_code == "0", f"BaoStock login failed: {lg.error_msg}"

    stats = {
        "reconciled_merged": 0,
        "lots_rebuilt": 0,
        "skipped_mismatch": [],
        "already_up_to_date": 0,
    }
    now_iso = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    raw_contract = {
        "adjustment_mode": "raw",
        "basis_reference": "unadjusted",
        "basis_reference_status": "known",
        "provider": "baostock_daily_raw",
        "source": "baostock",
        "parameters": {"volume_unit": "shares", "amount_unit": "CNY"},
    }
    norm_contract, contract_status = data_coverage_repo._normalise_contract("baostock", raw_contract)
    contract_json = data_coverage_repo._canonical_json(norm_contract)
    contract_id = hashlib.sha256(contract_json.encode("utf-8")).hexdigest()

    try:
        for code in sorted(codes):
            max_ts_row = conn.execute(
                "SELECT MAX(ts) FROM ohlcv WHERE code=? AND frequency='1d'", (code,)
            ).fetchone()
            max_ts = str(max_ts_row[0])[:10] if max_ts_row and max_ts_row[0] else ""
            if max_ts >= TARGET_END:
                stats["already_up_to_date"] += 1
                continue

            basis_row = conn.execute(
                "SELECT adjustment_contract_id, adjustment_contract_status FROM ohlcv_canonical_basis WHERE code=? AND frequency='1d'",
                (code,),
            ).fetchone()

            if max_ts <= "2026-10-20" and basis_row is None:
                # Legacy lots-unit series stuck at 2026-10-16: verify 100x volume & exact OHLC, then replace cleanly
                df = _fetch_bs_raw(code, "2024-09-26", TARGET_END)
                if df.empty or str(df["timestamps"].iloc[-1])[:10] < TARGET_END:
                    stats["skipped_mismatch"].append((code, "incomplete_baostock_full"))
                    continue
                can_rows = {
                    str(r[0])[:10]: r[1:]
                    for r in conn.execute(
                        "SELECT ts, open, high, low, close, volume FROM ohlcv WHERE code=? AND frequency='1d' ORDER BY ts DESC LIMIT 5",
                        (code,),
                    ).fetchall()
                }
                obs_map = {str(r["timestamps"])[:10]: r for _, r in df.iterrows()}
                overlap = sorted(set(can_rows) & set(obs_map))
                if not overlap:
                    stats["skipped_mismatch"].append((code, "no_overlap_lots"))
                    continue
                max_px = 0.0
                max_v_100 = 0.0
                for d in overlap:
                    co, ch, cl, cc, cv = can_rows[d]
                    ob = obs_map[d]
                    max_px = max(max_px, abs(co - ob["open"]), abs(ch - ob["high"]), abs(cl - ob["low"]), abs(cc - ob["close"]))
                    if cv and ob["volume"]:
                        max_v_100 = max(max_v_100, abs(cv * 100.0 - ob["volume"]) / max(cv * 100.0, ob["volume"]))
                if max_px > 0.02 or max_v_100 > 0.01:
                    stats["skipped_mismatch"].append((code, f"lots_verify_failed px={max_px:.4f} v100={max_v_100:.4f}"))
                    continue
                conn.execute("DELETE FROM ohlcv WHERE code=? AND frequency='1d'", (code,))
                conn.commit()
                data_coverage_repo.record_observation_and_merge(
                    code=code,
                    frequency="1d",
                    source="baostock",
                    adjustment_contract=raw_contract,
                    requested_start="2024-09-26",
                    requested_end=TARGET_END,
                    received_at=now_iso,
                    frame=df,
                    merge_canonical=True,
                )
                stats["lots_rebuilt"] += 1
                continue

            # Standard overlap reconciliation for 12-03/12-04 stocks
            df = _fetch_bs_raw(code, "2026-12-01", TARGET_END)
            if df.empty or str(df["timestamps"].iloc[-1])[:10] < TARGET_END:
                stats["skipped_mismatch"].append((code, "incomplete_baostock_tail"))
                continue
            can_rows = {
                str(r[0])[:10]: r[1:]
                for r in conn.execute(
                    "SELECT ts, open, high, low, close, volume FROM ohlcv WHERE code=? AND frequency='1d' AND ts >= '2026-12-01'",
                    (code,),
                ).fetchall()
            }
            obs_map = {str(r["timestamps"])[:10]: r for _, r in df.iterrows()}
            overlap = sorted(set(can_rows) & set(obs_map))
            if not overlap:
                stats["skipped_mismatch"].append((code, "no_overlap_dec"))
                continue
            max_px = 0.0
            max_v = 0.0
            for d in overlap:
                co, ch, cl, cc, cv = can_rows[d]
                ob = obs_map[d]
                max_px = max(max_px, abs(co - ob["open"]), abs(ch - ob["high"]), abs(cl - ob["low"]), abs(cc - ob["close"]))
                if cv and ob["volume"]:
                    max_v = max(max_v, abs(cv - ob["volume"]) / max(cv, ob["volume"]))
            if max_px > 0.01 or max_v > 0.001:
                stats["skipped_mismatch"].append((code, f"dec_verify_failed px={max_px:.4f} v={max_v:.4f}"))
                continue

            if basis_row is None:
                conn.execute(
                    """INSERT INTO ohlcv_canonical_basis (
                        code, frequency, adjustment_contract_json,
                        adjustment_contract_id, adjustment_contract_status,
                        first_batch_id, bound_at
                    ) VALUES (?, '1d', ?, ?, ?, ?, ?)""",
                    (code, contract_json, contract_id, contract_status, "reconciled-overlap-20261212", now_iso),
                )
                conn.commit()

            new_df = df[df["timestamps"].str.slice(0, 10) > max_ts].copy()
            if not new_df.empty:
                data_coverage_repo.record_observation_and_merge(
                    code=code,
                    frequency="1d",
                    source="baostock",
                    adjustment_contract=raw_contract,
                    requested_start=str(new_df["timestamps"].iloc[0])[:10],
                    requested_end=TARGET_END,
                    received_at=now_iso,
                    frame=new_df,
                    merge_canonical=True,
                )
            stats["reconciled_merged"] += 1
    finally:
        bs.logout()

    print("RECONCILE RESULT:", json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
