"""Reconcile current-review Tencent QFQ against stored history before appending."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date
import json
import math
import sqlite3
import time

import pandas as pd

from data_store.connection import readonly_conn
from data_store.daily_market_data_service import _local
from data_store.data_coverage_repo import record_observation_only
from data_store.security_identity_adapter import WebQuoteSecurityIdentityAdapter
from data_store.source_rights_gate import require_source_rights
from data_store.stock_universe import is_current_stock_universe_member
from data_store.tencent_qfq_source import fetch_daily_tencent_range


VERSION = "tencent-ifzq-qfqday-range-reconciled-v1"
PRICE_FIELDS = ("open", "high", "low", "close")


def plan(roster_path, day):
    with open(roster_path, encoding="utf-8-sig", newline="") as roster:
        codes = sorted({row["code"] for row in csv.DictReader(roster)
                        if is_current_stock_universe_member(row["code"], row.get("name", ""))})
    with readonly_conn() as conn:
        if not conn.execute("SELECT 1 FROM trade_calendar WHERE cal_date=? AND is_open=1",
                            (day.replace("-", ""),)).fetchone():
            raise ValueError("requested date is not a verified exchange session")
        latest = conn.execute(
            "SELECT max(cal_date) FROM trade_calendar WHERE cal_date<? AND is_open=1",
            (day.replace("-", ""),),
        ).fetchone()[0]
        complete = {row[0] for row in conn.execute(
            """SELECT DISTINCT code FROM ohlcv_observation_batch
               WHERE frequency='1d' AND fetch_status='success'
                 AND adjustment_contract_status='known'
                 AND substr(observed_end,1,10)=?
                 AND json_extract(adjustment_contract_json, '$.basis_reference')=?
                 AND (row_count>=485 OR provider_contract_version=?)""",
            (day, f"front_adjusted_as_of_{day}", VERSION),
        )}
    if not latest:
        raise ValueError("previous exchange session unavailable")
    return pd.Timestamp(latest).date().isoformat(), [code for code in codes if code not in complete]


def trading_identity(codes, day):
    qualified = {}
    for source in ("tencent", "sina"):
        batch = WebQuoteSecurityIdentityAdapter(source).acquire(
            "security_identity",
            {"ts_codes": codes, "trade_date": day, "allow_exact_quote_date": True},
        )
        qualified[source] = {
            record["ts_code"]: {**record, "response_sha256": batch.metadata.get("response_sha256")}
            for record in batch.records
            if record.get("is_st") == "0"
            and record.get("identity_as_of") == day.replace("-", "")
            and is_current_stock_universe_member(record["ts_code"][:6], record["name"])
        }
    first, second = qualified.values()
    return {key[:6]: [first[key], second[key]] for key in first.keys() & second.keys()
            if first[key]["name"] == second[key]["name"]}


def sessions(frame):
    return pd.to_datetime(frame["timestamps"]).dt.strftime("%Y%m%d")


def overlap_result(frame, old):
    aligned = frame.assign(_day=sessions(frame)).merge(
        old.assign(_day=sessions(old)), on="_day", suffixes=("_new", "_old"), validate="one_to_one",
    )
    if len(aligned) < 200:
        return {"overlap": len(aligned), "matched": False}
    price_delta = max(float((aligned[f"{key}_new"] - aligned[f"{key}_old"]).abs().max())
                      for key in PRICE_FIELDS)
    share_delta = float((aligned["volume_new"] - aligned["volume_old"]).abs().max())
    return {
        "overlap": len(aligned), "max_ohlc_delta": price_delta, "max_share_delta": share_delta,
        "matched": (all(map(math.isfinite, (price_delta, share_delta)))
                    and price_delta <= 0.01001 and share_delta <= 100),
    }


def alternate_references(code, frame, day):
    """Require distinct TDX and Eastmoney observations to resolve a prior-source conflict."""
    sources = ("tongdaxin_terminal", "eastmoney")
    earliest = (pd.Timestamp(day) - pd.Timedelta(days=10)).date().isoformat()
    references = []
    with readonly_conn() as conn:
        for source in sources:
            require_source_rights(source, "ohlcv", "current_review", frequency="1d")
            batch = conn.execute(
                """SELECT batch_id, substr(observed_end,1,10) AS anchor
                   FROM ohlcv_observation_batch
                   WHERE code=? AND source=? AND frequency='1d' AND row_count>=200
                     AND fetch_status='success' AND adjustment_contract_status='known'
                     AND json_extract(adjustment_contract_json,'$.adjustment_mode')='qfq'
                     AND json_extract(adjustment_contract_json,'$.basis_reference')=
                         'front_adjusted_as_of_' || substr(observed_end,1,10)
                     AND substr(observed_end,1,10)>=? AND substr(observed_end,1,10)<?
                   ORDER BY observed_end DESC, received_at DESC, batch_id LIMIT 1""",
                (code, source, earliest, day),
            ).fetchone()
            if batch is None:
                continue
            bars = pd.read_sql_query(
                "SELECT ts AS timestamps,open,high,low,close,volume FROM ohlcv_observation_bar WHERE batch_id=?",
                conn, params=(batch["batch_id"],),
            )
            references.append({"source": source, "batch_id": batch["batch_id"],
                               "anchor": batch["anchor"], **overlap_result(frame, bars)})
    return references


def reconcile(code, start, day, prior, identity):
    if code not in identity:
        return "identity_unverified", None
    baseline = _local(code, start, prior, "current_review", "qfq", as_of=prior)
    if baseline is None:
        return "prior_unavailable", None
    old, expected, prev, _ = baseline
    if prev.get("basis_reference_status") != "known":
        return "prior_basis_unverified", None
    frame = fetch_daily_tencent_range(code, start, day)
    observation = dict(frame.attrs.get("provider_observation") or {})
    contract = observation.get("adjustment_contract") or {}
    if (frame.empty or contract.get("basis_reference") != f"front_adjusted_as_of_{day}"
            or contract.get("basis_reference_status") != "known"):
        return str(observation.get("status") or "anchor_unverified"), None
    frame_dates = sessions(frame)
    if set(expected) | {day.replace("-", "")} != set(frame_dates):
        return "session_coverage_mismatch", None
    primary = overlap_result(frame, old)
    alternates = []
    if primary["overlap"] < 200:
        return "short_overlap", primary
    if not primary["matched"]:
        alternates = alternate_references(code, frame, day)
        if len(alternates) != 2 or not all(item["matched"] for item in alternates):
            return "history_conflict_preserved", {"primary": primary, "alternates": alternates}
    receipt = {
        "identity": identity[code],
        "historical_reference": {
            "source": prev.get("source"), "basis": prev.get("basis_reference"),
            "batch_ids": [item["batch_id"] for item in prev.get("_observation_batches", [])],
            "compared": primary["overlap"], "max_ohlc_delta": primary["max_ohlc_delta"],
            "max_share_delta": primary["max_share_delta"], "matched": primary["matched"],
        },
        "alternative_references": alternates,
        "provider_observation": observation,
        "use_scope": "current_review_only_not_historical_backtest",
    }
    return "ready", (frame, contract, receipt)


def save(code, start, day, payload):
    frame, contract, receipt = payload
    for attempt in range(3):
        try:
            batch_id = record_observation_only(
                code=code, frequency="1d", source="tencent", requested_start=start, requested_end=day,
                received_at=receipt["provider_observation"]["received_at"], frame=frame,
                adjustment_contract=contract, provider_contract_version=VERSION, provider_payload=[receipt],
            )
            return {"batch_id": batch_id, "rows": len(frame)}
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == 2:
                raise
            time.sleep(0.5 * (attempt + 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", type=date.fromisoformat, required=True)
    parser.add_argument("--roster", required=True)
    parser.add_argument("--limit", type=int, default=80, choices=range(1, 301), metavar="1..300")
    parser.add_argument("--after-code", default="")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    day = args.trade_date.isoformat()
    start = (pd.Timestamp(day) - pd.DateOffset(years=2)).date().isoformat()
    prior, pending = plan(args.roster, day)
    codes = [code for code in pending if code > args.after_code][:args.limit]
    ts_codes = [f"{code}.{'SH' if code.startswith('6') else 'SZ'}" for code in codes]
    identity = trading_identity(ts_codes, day)
    print(json.dumps({"pending": len(pending), "selected": len(codes), "verified_identity": len(identity),
                      "last_code": codes[-1] if codes else args.after_code}), flush=True)

    def collect(code):
        try:
            return reconcile(code, start, day, prior, identity)
        except Exception as exc:
            return "adapter_error", {"type": type(exc).__name__}

    counts = Counter()
    transport_failures = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        for offset in range(0, len(codes), 6):
            chunk = codes[offset:offset + 6]
            for code, (status, result) in zip(chunk, pool.map(collect, chunk)):
                if status.startswith("transport_"):
                    transport_failures += 1
                elif status == "ready":
                    transport_failures = 0
                    if args.write:
                        try:
                            result = save(code, start, day, result)
                            status = "written"
                        except sqlite3.Error as exc:
                            status, result = "write_error", {"type": type(exc).__name__}
                    else:
                        status, result = "validated", {"rows": len(result[0])}
                counts[status] += 1
                print(json.dumps({"code": code, "status": status, "result": result}, ensure_ascii=False), flush=True)
            if transport_failures >= 6:
                print(json.dumps({"status": "stopped_on_provider_transport_failures",
                                  "resume_after": args.after_code,
                                  "unprocessed": len(codes) - offset - len(chunk)}), flush=True)
                break
    print(json.dumps({"counts": counts}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
