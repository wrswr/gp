"""Append a separately identified QFQ stream through 2026-11-19.

Native PingAn QFQ remains authoritative where available. For other in-scope
names, this re-anchors the prior TDX QFQ stream to PingAn's verified next-session
reference close and appends PingAn's real raw OHLCV bar. It never edits canonical
OHLCV or any prior observation batch. Dry-run unless --commit is supplied.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import uuid
from zoneinfo import ZoneInfo

import pandas as pd


PROJECT = Path(__file__).resolve().parents[1]
ROOT = Path(r"D:\电子书\服务器")
SOURCE_DB = Path(r"E:\lumo-trade\runtime\data\lumo_data.sqlite")
TARGET_DBS = (
    Path(r"E:\lumo-trade\runtime\data\lumo_data.sqlite"),
    Path(r"C:\Users\Admin123\AppData\Roaming\com.lumo.trade\data\lumo_data.sqlite"),
)
FLOW_FILE = ROOT / "pingan_flow_native_20261119.txt"
QUOTE_FILE = ROOT / "pingan_quotes_native_20261119.txt"
EXPECTED_FLOW_SHA = "eb3a7d9f86cc864cfcbc4567f975fecc0f8e4e918fb5fbb44387eb882b407e0a"
EXPECTED_QUOTE_SHA = "2c08a92b98cacb2b6b89c8d52872e0c7471bf66dc5e9ef35c5726bc76514be73"
REPORT_DIR = ROOT / "pingan_tdx_qfq_bridge_20261119"
START = "2024-11-19"
END = "2026-11-19"
ANCHOR = "2026-11-19"
DIRECT_CODES = {"600460", "600584"}
SOURCE = "pingan_tdx_qfq_bridge"
CONTRACT = {
    "source": SOURCE,
    "provider": "lumo_verified_pingan_tdx_qfq_bridge",
    "adjustment_mode": "qfq",
    "basis_reference_status": "known",
    "basis_reference": "front_adjusted_as_of_2026-11-19",
    "parameters": {
        "adjustment_anchor_date": ANCHOR,
        "method": "rebase_tdx_qfq_to_pingan_next_session_reference",
        "frequency": "1d",
        "requested_start": START,
        "requested_end": END,
        "reference_rule": "PingAn 2026-11-19 昨收 / last TDX QFQ close on or before 2026-11-18",
        "price_precision": "0.01",
        "price_rounding": "ROUND_HALF_UP",
        "volume_unit": "shares",
        "amount_unit": "CNY",
        "primary_sources": ["pingan_terminal", "tongdaxin_terminal"],
        "excluded_native_pingan_qfq_codes": sorted(DIRECT_CODES),
        "scope": "shenzhen_shanghai_mainboard_non_st",
        "timestamp_convention": "Asia/Shanghai trade date at 00:00:00",
    },
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_pingan_previous_closes(eligible_codes: set[str]) -> dict[str, float]:
    raw = QUOTE_FILE.read_bytes()
    text = raw.decode("gb18030")
    lines = [line for line in text.splitlines() if line.strip()]
    header = [cell.strip() for cell in lines[0].split("\t") if cell.strip()]
    if len(header) != 38 or header[7] != "昨收":
        raise ValueError("PingAn native quote header does not match the verified 38-column contract")
    result: dict[str, float] = {}
    for line in lines[1:]:
        cells = [cell.strip() for cell in line.split("\t") if cell.strip()]
        if len(cells) != 38:
            continue
        code = cells[0][-6:]
        if code not in eligible_codes:
            continue
        if code in result:
            raise ValueError(f"duplicate PingAn quote for {code}")
        previous = float(cells[7].replace(",", ""))
        if not (previous > 0):
            raise ValueError(f"invalid PingAn previous close for {code}")
        result[code] = previous
    if set(result) != eligible_codes:
        raise ValueError(
            f"PingAn previous-close coverage mismatch: missing={sorted(eligible_codes-set(result))[:10]}"
        )
    return result


def load_source_contracts(conn: sqlite3.Connection):
    tdx: dict[str, dict] = {}
    raw: dict[str, dict] = {}
    native_qfq: dict[str, dict] = {}
    for batch_id, code, source, raw_contract, payload_hash, received_at in conn.execute(
        """SELECT b.batch_id,b.code,b.source,b.adjustment_contract_json,b.payload_sha256,b.received_at
           FROM ohlcv_observation_batch b WHERE b.fetch_status='success' AND b.frequency='1d'
             AND b.source IN ('tongdaxin_terminal','pingan_terminal')
             AND (b.source='tongdaxin_terminal'
               OR (b.source='pingan_terminal' AND (
                 json_extract(b.adjustment_contract_json,'$.adjustment_mode')='qfq'
                 OR (json_extract(b.adjustment_contract_json,'$.adjustment_mode')='raw'
                     AND EXISTS (SELECT 1 FROM ohlcv_observation_bar o
                                 WHERE o.batch_id=b.batch_id AND o.ts='2026-11-19 00:00:00')))))"""
    ):
        contract = json.loads(raw_contract)
        params = contract.get("parameters") or {}
        item = {"batch_id": batch_id, "payload_sha256": payload_hash, "received_at": received_at}
        if (source == "tongdaxin_terminal" and contract.get("adjustment_mode") == "qfq"
                and params.get("adjustment_anchor_date") == "2026-11-18"
                and contract.get("basis_reference") == "front_adjusted_as_of_2026-11-18"):
            if code in tdx:
                raise ValueError(f"multiple TDX QFQ anchor-18 batches for {code}")
            tdx[code] = item
        elif (source == "pingan_terminal" and contract.get("adjustment_mode") == "raw"
                and contract.get("basis_reference") == "unadjusted"):
            # Select later below by the actual 2026-11-19 row, not by receipt time.
            raw.setdefault(code, item)
        elif (source == "pingan_terminal" and contract.get("adjustment_mode") == "qfq"
                and params.get("adjustment_anchor_date") == ANCHOR
                and contract.get("provider") == "pingan_desktop_terminal"):
            native_qfq[code] = item
    return tdx, raw, native_qfq


def latest_bar(conn: sqlite3.Connection, batch_id: str, before: str):
    return conn.execute(
        """SELECT ts,close FROM ohlcv_observation_bar
           WHERE batch_id=? AND ts<? ORDER BY ts DESC LIMIT 1""",
        (batch_id, before),
    ).fetchone()


def load_raw_day(conn: sqlite3.Connection, batch_id: str, day: str):
    row = conn.execute(
        """SELECT ts,open,high,low,close,volume,amount FROM ohlcv_observation_bar
           WHERE batch_id=? AND ts=?""",
        (batch_id, f"{day} 00:00:00"),
    ).fetchone()
    return row


def prepare_code(conn: sqlite3.Connection, code: str, *, tdx: dict, raw: dict,
                 previous_closes: dict[str, float]):
    tdx_batch = tdx.get(code)
    raw_batch = raw.get(code)
    if not tdx_batch or not raw_batch:
        raise ValueError(f"missing input batch for {code}")
    rows = conn.execute(
        """SELECT ts,open,high,low,close,volume,amount FROM ohlcv_observation_bar
           WHERE batch_id=? AND ts>=? AND ts<? ORDER BY ts""",
        (tdx_batch["batch_id"], f"{START} 00:00:00", "2026-11-19 00:00:00"),
    ).fetchall()
    if not rows:
        raise ValueError(f"no prior TDX QFQ reference for {code}")
    reference_date, reference_close = str(rows[-1][0])[:10], float(rows[-1][4])
    previous_close = previous_closes[code]
    factor = previous_close / reference_close
    if not (0.5 <= factor <= 1.5):
        raise ValueError(f"implausible QFQ bridge factor {factor} for {code}")
    if round(reference_close * factor + 1e-12, 2) != round(previous_close, 2):
        raise ValueError(f"QFQ reference close does not reconcile for {code}")
    frame_rows = []
    for ts, opn, high, low, close, volume, amount in rows:
        frame_rows.append({
            "timestamps": str(ts),
            "open": float((Decimal(str(opn)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "high": float((Decimal(str(high)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "low": float((Decimal(str(low)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "close": float((Decimal(str(close)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "volume": volume,
            "amount": amount,
        })

    raw_row = load_raw_day(conn, raw_batch["batch_id"], ANCHOR)
    if raw_row is None:
        raise ValueError(f"PingAn raw bar missing for {code}/{ANCHOR}")
    raw_ts, opn, high, low, close, volume, amount = raw_row
    frame_rows.append({
        "timestamps": str(raw_ts),
        "open": float((Decimal(str(opn)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "high": float((Decimal(str(high)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "low": float((Decimal(str(low)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "close": float((Decimal(str(close)) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "volume": volume,
        "amount": amount,
    })
    frame = pd.DataFrame(frame_rows, columns=("timestamps", "open", "high", "low", "close", "volume", "amount"))
    from data_store.ohlcv_validation import validate_ohlcv_frame
    validate_ohlcv_frame(frame)
    if str(frame.iloc[-1]["timestamps"])[:10] != ANCHOR:
        raise ValueError(f"derived final row is not {ANCHOR} for {code}")
    return frame, {
        "code": code,
        "tdx_batch_id": tdx_batch["batch_id"],
        "tdx_payload_sha256": tdx_batch["payload_sha256"],
        "pingan_raw_batch_id": raw_batch["batch_id"],
        "pingan_raw_payload_sha256": raw_batch["payload_sha256"],
        "reference_date": reference_date,
        "reference_tdx_qfq_close": reference_close,
        "pingan_next_session_previous_close": previous_close,
        "rebase_factor": format(Decimal(str(factor)), ".12g"),
        "rebase_factor_differs_from_one": abs(factor - 1) > 0.0001,
        "rows": len(frame),
        "observed_start": str(frame.iloc[0]["timestamps"])[:10],
        "observed_end": ANCHOR,
    }


def validate_inputs():
    if sha256_file(FLOW_FILE) != EXPECTED_FLOW_SHA or sha256_file(QUOTE_FILE) != EXPECTED_QUOTE_SHA:
        raise ValueError("PingAn input file hash differs from the owner-reviewed 2026-11-19 files")
    os.environ["KRONOS_SQLITE_PATH"] = str(SOURCE_DB)
    os.environ.setdefault("KRONOS_CONFIG_DIR", str(PROJECT / "runtime" / "config"))
    sys.path.insert(0, str(PROJECT))
    from data_store.pingan_capital_flow_source import parse_terminal_flow_export
    from data_store.source_rights_gate import require_source_rights

    for source in ("pingan_terminal", "tongdaxin_terminal"):
        decision = require_source_rights(source, "ohlcv", "current_review", frequency="1d")
        if not decision.allowed:
            raise PermissionError(f"source gate denied {source}: {decision.reason_code}")
    accepted_records, flow_report = parse_terminal_flow_export(FLOW_FILE, ANCHOR, quote_file=QUOTE_FILE)
    if flow_report["accepted_quote_verified_rows"] != 3049:
        raise ValueError(f"unexpected PingAn quote-verified row count: {flow_report['accepted_quote_verified_rows']}")
    eligible = {str(row["ts_code"]).split(".")[0] for row in accepted_records}
    return flow_report, eligible


def read_quote_map(accepted_codes: set[str]) -> dict[str, float]:
    return read_pingan_previous_closes(accepted_codes)


def write_targets(targets: tuple[Path, ...], source: sqlite3.Connection, codes: list[str],
                  tdx: dict, raw: dict, previous_closes: dict[str, float],
                  known_hashes: dict[str, str], *, commit: bool) -> list[dict]:
    from data_store.data_coverage_repo import _canonical_json, _ensure_tables, _normalise_contract, payload_sha256, _canonical_rows

    contract, status = _normalise_contract(SOURCE, CONTRACT)
    if status != "known":
        raise ValueError("derived QFQ adjustment contract is not recognized as known")
    contract_json = _canonical_json(contract)
    contract_id = hashlib.sha256(contract_json.encode("utf-8")).hexdigest()
    connections = []
    reports = []
    for target in targets:
        if not target.is_file():
            raise FileNotFoundError(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(target, timeout=60)
        conn.execute("PRAGMA busy_timeout=60000")
        conn.execute("PRAGMA foreign_keys=ON")
        _ensure_tables(conn)
        connections.append(conn)
        reports.append({
            "database": str(target),
            "before_batches": conn.execute(
                "SELECT COUNT(*) FROM ohlcv_observation_batch WHERE source=? AND adjustment_contract_id=?",
                (SOURCE, contract_id),
            ).fetchone()[0],
            "inserted_batches": 0, "already_present": 0, "inserted_rows": 0,
            "before_canonical_daily_rows": conn.execute(
                "SELECT COUNT(*) FROM ohlcv WHERE frequency='1d'"
            ).fetchone()[0],
        })
    if commit:
        for conn in connections:
            conn.execute("BEGIN IMMEDIATE")
    pending = 0
    try:
        for index, code in enumerate(codes, start=1):
            frame, evidence = prepare_code(source, code, tdx=tdx, raw=raw, previous_closes=previous_closes)
            rows = _canonical_rows(frame)
            digest = payload_sha256(frame)
            if known_hashes.get(code) and known_hashes[code] != digest:
                raise ValueError(f"source changed after preflight for {code}")
            for conn, report in zip(connections, reports):
                prior = conn.execute(
                    """SELECT payload_sha256 FROM ohlcv_observation_batch
                       WHERE code=? AND frequency='1d' AND source=? AND adjustment_contract_id=?
                         AND fetch_status='success' ORDER BY recorded_at DESC LIMIT 1""",
                    (code, SOURCE, contract_id),
                ).fetchone()
                if prior:
                    if prior[0] != digest:
                        raise ValueError(f"prior derived batch conflicts for {code}; no overwrite attempted")
                    report["already_present"] += 1
                    continue
                report["inserted_batches"] += 1
                report["inserted_rows"] += len(rows)
                if not commit:
                    continue
                batch_id = str(uuid.uuid4())
                received_at = datetime.fromtimestamp(QUOTE_FILE.stat().st_mtime, ZoneInfo("Asia/Shanghai")).isoformat()
                payload = {
                    "derivation": "Two-source QFQ observation; historical rows re-anchored from the exact TDX QFQ snapshot, latest completed row from PingAn raw daily cache.",
                    "pingan_quote_file": QUOTE_FILE.name,
                    "pingan_quote_sha256": EXPECTED_QUOTE_SHA,
                    "pingan_flow_file": FLOW_FILE.name,
                    "pingan_flow_sha256": EXPECTED_FLOW_SHA,
                    **evidence,
                }
                recorded_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                conn.execute(
                    """INSERT INTO ohlcv_observation_batch (
                        batch_id,dataset,code,frequency,source,adjustment_contract_json,
                        adjustment_contract_id,adjustment_contract_status,requested_start,requested_end,
                        received_at,observed_start,observed_end,row_count,payload_sha256,fetch_status,
                        persist_status,error_category,recorded_at,provider_contract_version,
                        provider_complete_through,provider_published_at,provider_payload_json
                    ) VALUES (?,'ohlcv',?,'1d',?,?,?,?,?,?,?,?,?,?,?,'success','raw_only',NULL,?,?,?,NULL,?)""",
                    (batch_id, code, SOURCE, contract_json, contract_id, status, START, END,
                     received_at, rows[0][0], rows[-1][0], len(rows), digest, recorded_at,
                     "lumo-pingan-tdx-qfq-bridge-v1", "2026-11-19T15:00:00+08:00",
                     json.dumps([payload], ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
                )
                conn.executemany(
                    "INSERT INTO ohlcv_observation_bar(batch_id,ts,open,high,low,close,volume,amount) VALUES (?,?,?,?,?,?,?,?)",
                    [(batch_id, r[0], *(None if x is None else float(x) for x in r[1:])) for r in rows],
                )
            if commit:
                pending += 1
            if pending >= 50:
                for conn in connections:
                    conn.commit()
                    conn.execute("BEGIN IMMEDIATE")
                pending = 0
            if index % 200 == 0 or index == len(codes):
                print(f"{index}/{len(codes)} bridge codes; inserted={sum(x['inserted_batches'] for x in reports)}; rows={sum(x['inserted_rows'] for x in reports)}", flush=True)
        if commit:
            for conn in connections:
                conn.commit()
        for conn, report in zip(connections, reports):
            report["after_batches"] = conn.execute(
                "SELECT COUNT(*) FROM ohlcv_observation_batch WHERE source=? AND adjustment_contract_id=?",
                (SOURCE, contract_id),
            ).fetchone()[0]
            report["after_canonical_daily_rows"] = conn.execute("SELECT COUNT(*) FROM ohlcv WHERE frequency='1d'").fetchone()[0]
            if report["after_canonical_daily_rows"] != report["before_canonical_daily_rows"]:
                raise RuntimeError("canonical OHLCV count changed during observation-only import")
    except Exception:
        if commit:
            for conn in connections:
                conn.rollback()
        raise
    finally:
        for conn in connections:
            conn.close()
    return reports


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", action="store_true", help="append verified immutable observation batches")
    args = parser.parse_args()
    if not SOURCE_DB.is_file():
        raise FileNotFoundError(SOURCE_DB)
    flow_report, accepted_codes = validate_inputs()
    with sqlite3.connect(f"file:{SOURCE_DB.as_posix()}?mode=ro", uri=True, timeout=30) as source:
        source.row_factory = None
        tdx, raw, native_qfq = load_source_contracts(source)
        previous_closes = read_quote_map(accepted_codes)
        raw_at_day = set(r[0] for r in source.execute(
            """SELECT DISTINCT b.code FROM ohlcv_observation_batch b
               JOIN ohlcv_observation_bar o USING(batch_id)
               WHERE b.source='pingan_terminal' AND b.fetch_status='success'
                 AND json_extract(b.adjustment_contract_json,'$.adjustment_mode')='raw'
                 AND o.ts=?""", (f"{ANCHOR} 00:00:00",)))
        eligible_codes = sorted(accepted_codes & raw_at_day)
        if len(eligible_codes) != 3049 or accepted_codes != raw_at_day:
            raise ValueError(f"validated PingAn/raw code sets differ: flow={len(accepted_codes)} raw={len(raw_at_day)}")
        bridge_codes = sorted(set(eligible_codes) - DIRECT_CODES)
        if not DIRECT_CODES.issubset(native_qfq):
            raise ValueError("native PingAn QFQ is missing one of the direct-source priority codes")
        missing_tdx = sorted(set(bridge_codes) - set(tdx))
        if missing_tdx:
            raise ValueError(f"TDX QFQ history unavailable for bridge candidates: {missing_tdx[:10]}")
        factors = []
        hashes: dict[str, str] = {}
        for code in bridge_codes:
            frame, evidence = prepare_code(source, code, tdx=tdx, raw=raw,
                                           previous_closes=previous_closes)
            from data_store.data_coverage_repo import payload_sha256
            hashes[code] = payload_sha256(frame)
            factors.append(evidence)
            if len(factors) % 200 == 0 or len(factors) == len(bridge_codes):
                print(f"preflight {len(factors)}/{len(bridge_codes)} bridge codes", flush=True)
        # The two official PingAn QFQ streams are deliberately not re-labelled or
        # rebuilt. Their latest rows are compared with the same-source raw cache.
        direct_checks = {}
        for code in sorted(DIRECT_CODES):
            raw_row = load_raw_day(source, raw[code]["batch_id"], ANCHOR)
            official = source.execute(
                """SELECT open,high,low,close,volume,amount FROM ohlcv_observation_bar
                   WHERE batch_id=? AND ts=?""",
                (native_qfq[code]["batch_id"], f"{ANCHOR} 00:00:00"),
            ).fetchone()
            if not raw_row or not official:
                raise ValueError(f"official PingAn QFQ/raw latest-bar comparison unavailable for {code}")
            diffs = [abs(float(a)-float(b)) for a,b in zip(raw_row[1:], official)]
            if max(diffs) > 0.011:
                raise ValueError(f"PingAn QFQ latest bar does not match raw quote for {code}: {diffs}")
            tdx_overlap = {
                str(r[0]): tuple(float(v) for v in r[1:5])
                for r in source.execute(
                    """SELECT o.ts,o.open,o.high,o.low,o.close FROM ohlcv_observation_bar o
                       JOIN ohlcv_observation_batch b USING(batch_id)
                       WHERE b.code=? AND b.source='tongdaxin_terminal'
                         AND json_extract(b.adjustment_contract_json,'$.parameters.adjustment_anchor_date')='2026-11-18'""",
                    (code,),
                )
            }
            pingan_overlap = {
                str(r[0]): tuple(float(v) for v in r[1:5])
                for r in source.execute(
                    """SELECT o.ts,o.open,o.high,o.low,o.close FROM ohlcv_observation_bar o
                       WHERE o.batch_id=?""",
                    (native_qfq[code]["batch_id"],),
                )
            }
            common = sorted(tdx_overlap.keys() & pingan_overlap.keys())
            mismatch_dates = [
                day for day in common
                if max(abs(a-b) for a,b in zip(tdx_overlap[day], pingan_overlap[day])) > 0.01
            ]
            direct_checks[code] = {"latest_qfq_raw_max_abs_diff": max(diffs),
                                   "native_qfq_batch_id": native_qfq[code]["batch_id"],
                                   "rows": 485,
                                   "historical_overlap_days_vs_tdx": len(common),
                                   "historical_price_mismatch_days_vs_tdx": len(mismatch_dates)}

        distinct = [row for row in factors if row["rebase_factor_differs_from_one"]]
        report = {
            "status": "preflight_ready" if not args.commit else "committed",
            "as_of": ANCHOR,
            "scope": "沪深主板非ST",
            "only_qfq_history_through": "2024-11-19",
            "pingan_flow_validation": flow_report,
            "quote_sha256": EXPECTED_QUOTE_SHA,
            "quote_verified_codes": len(accepted_codes),
            "raw_day_2026_11_19_codes": len(raw_at_day),
            "native_pingan_qfq_codes_preserved": sorted(DIRECT_CODES),
            "native_qfq_latest_bar_checks": direct_checks,
            "derived_tdx_pingan_bridge_codes": len(bridge_codes),
            "derived_bridge_rows": sum(row["rows"] for row in factors),
            "non_identity_rebase_count": len(distinct),
            "non_identity_rebases": [
                {k: row[k] for k in ("code", "reference_date", "reference_tdx_qfq_close",
                                     "pingan_next_session_previous_close", "rebase_factor")}
                for row in distinct
            ],
            "source_conflict_policy": "append separate composite source; preserve direct PingAn QFQ and prior TDX QFQ batches without overwrite",
            "canonical_ohlcv_policy": "observation-only; canonical OHLCV is not merged",
            "targets": [],
        }
        report["targets"] = write_targets(TARGET_DBS, source, bridge_codes, tdx, raw,
                                          previous_closes, hashes, commit=args.commit)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORT_DIR / ("ingest_report.json" if args.commit else "preflight_report.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k not in ("pingan_flow_validation",)}, ensure_ascii=False, indent=2))
    print(f"report={report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
