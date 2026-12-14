#!/usr/bin/env python3
"""Reconcile the 2026-11-13 PingAn flow import to the verified mainboard set.

The original runtime import contains all market rows.  This repair copies the
row-level provenance from the independently validated app database, leaves the
matching normalized values unchanged, and archives out-of-scope rows before
removing them from the active full-market tables.  Dry-run is the default.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from data_store.stock_universe import current_stock_universe_rejection

TRADE_DATE = "2026-11-13"
FLOW_FIELDS = (
    "trade_date", "ts_code", "name", "pct_change", "close", "net_amount",
    "net_amount_rate", "buy_elg_amount", "buy_elg_amount_rate", "buy_lg_amount",
    "buy_lg_amount_rate", "buy_md_amount", "buy_md_amount_rate", "buy_sm_amount",
    "buy_sm_amount_rate", "source", "detail_level",
)
MONEY_FIELDS = (
    "trade_date", "ts_code", "top_n", "name", "pct_change", "close", "net_amount",
    "net_amount_rate", "buy_elg_amount", "buy_elg_amount_rate", "buy_lg_amount",
    "buy_lg_amount_rate", "buy_md_amount", "buy_md_amount_rate", "buy_sm_amount_rate",
    "buy_sm_amount", "amount_unit", "raw_json",
)


def _connect(path: Path, *, readonly: bool) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + ("?mode=ro" if readonly else "")
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    if readonly:
        conn.execute("PRAGMA query_only=ON")
    return conn


def _load_rows(conn: sqlite3.Connection, table: str, fields: tuple[str, ...]):
    columns = ",".join(fields)
    return {
        str(row["ts_code"]): dict(row)
        for row in conn.execute(
            f"SELECT {columns} FROM {table} WHERE trade_date=?"
            + (" AND top_n=0" if table == "moneyflow_dc" else ""),
            (TRADE_DATE,),
        )
    }


def _same_values(left: dict, right: dict, fields: tuple[str, ...]) -> bool:
    return all(left.get(field) == right.get(field) for field in fields)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _verify_source_artifacts(source_file: Path, evidence_dir: Path) -> tuple[str, dict]:
    digest = hashlib.sha256(source_file.read_bytes()).hexdigest()
    initial = json.loads((evidence_dir / "20261114" / "pingan_ingest_manifest.json").read_text(encoding="utf-8"))
    base = json.loads((evidence_dir / "20261120" / "production_pingan_flow_20261113_manifest.json").read_text(encoding="utf-8"))
    tdx = json.loads((evidence_dir / "20261120" / "production_pingan_flow_20261113_tdx_extension_manifest.json").read_text(encoding="utf-8"))
    qfq = json.loads((evidence_dir / "20261120" / "production_pingan_flow_20261113_qfq_extension_manifest.json").read_text(encoding="utf-8"))
    if initial.get("parse_report", {}).get("file_sha256") != digest:
        raise ValueError("runtime import manifest does not match the retained PingAn source file")
    if base.get("source_file", {}).get("sha256") != digest:
        raise ValueError("validated base manifest does not match the retained PingAn source file")
    if base.get("status") != "completed" or tdx.get("status") != "completed" or qfq.get("status") != "completed":
        raise ValueError("one or more validated import manifests are incomplete")
    if tdx.get("flow_source_sha256") != digest or qfq.get("flow_source_sha256") != digest:
        raise ValueError("an extension manifest refers to a different PingAn source file")
    base_count = int(base.get("rows_inserted", {}).get("market_flow_daily", -1))
    tdx_count = int(tdx.get("rows_appended", {}).get("market_flow_daily", -1))
    qfq_count = int(qfq.get("rows_appended_to_market_flow_daily", -1))
    final_count = int(qfq.get("final_rows_2026_11_13", -1))
    if (base_count, tdx_count, qfq_count, final_count) != (3015, 26, 7, 3048):
        raise ValueError("the retained validation manifests do not reconcile to 3,048 accepted rows")
    return digest, {
        "initial_runtime_import": initial,
        "validated_base_import": base,
        "validated_tdx_extension": tdx,
        "validated_qfq_extension": qfq,
    }


def _preflight(target: sqlite3.Connection, trusted: sqlite3.Connection, digest: str):
    active_flow = _load_rows(target, "market_flow_daily", FLOW_FIELDS)
    active_money = _load_rows(target, "moneyflow_dc", MONEY_FIELDS)
    trusted_flow = _load_rows(trusted, "market_flow_daily", FLOW_FIELDS)
    trusted_money = _load_rows(trusted, "moneyflow_dc", MONEY_FIELDS)
    if len(active_flow) != len(active_money):
        raise ValueError("active normalized and detailed flow row counts differ")
    if len(trusted_flow) != 3048 or len(trusted_money) != 3048:
        raise ValueError("validated source database must contain exactly 3,048 paired rows")
    if set(trusted_flow) != set(trusted_money):
        raise ValueError("validated source database flow keys are not paired")

    for code, flow in trusted_flow.items():
        if current_stock_universe_rejection(code.split(".")[0], flow.get("name")):
            raise ValueError(f"validated source contains out-of-scope code {code}")
        payload = json.loads(trusted_money[code]["raw_json"] or "{}")
        if payload.get("source") != "pingan_terminal" or payload.get("terminal_file_sha256") != digest:
            raise ValueError(f"validated row lacks matching PingAn file provenance: {code}")
        if not payload.get("terminal_imported_at"):
            raise ValueError(f"validated row lacks import receipt time: {code}")
        if code not in active_flow or code not in active_money:
            raise ValueError(f"runtime is missing a validated row: {code}")
        if not _same_values(flow, active_flow[code], FLOW_FIELDS):
            raise ValueError(f"runtime flow values conflict with the validated database: {code}")
        # The active raw JSON was written by the older importer and has no
        # per-row hash; compare normalized financial fields before replacing it.
        for field in MONEY_FIELDS[:-1]:
            if trusted_money[code].get(field) != active_money[code].get(field):
                raise ValueError(f"runtime detailed values conflict with the validated database: {code}/{field}")

    out_of_scope = {}
    for code, flow in active_flow.items():
        if code in trusted_flow:
            continue
        reason = current_stock_universe_rejection(code.split(".")[0], flow.get("name"))
        if not reason:
            raise ValueError(f"runtime contains an in-scope code absent from the validated set: {code}")
        out_of_scope[code] = reason
        if code not in active_money:
            raise ValueError(f"out-of-scope flow row has no paired detailed record: {code}")
    return active_flow, active_money, trusted_flow, trusted_money, out_of_scope


def _quarantine_schema(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS market_flow_quarantine (
          trade_date TEXT NOT NULL,
          ts_code TEXT NOT NULL,
          reason_code TEXT NOT NULL,
          quarantined_at TEXT NOT NULL,
          source_file_sha256 TEXT NOT NULL,
          original_market_flow_json TEXT NOT NULL,
          original_moneyflow_json TEXT NOT NULL,
          PRIMARY KEY (trade_date, ts_code)
        ) WITHOUT ROWID
    """)


def _lineage_audit_schema(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS market_flow_lineage_repair (
          trade_date TEXT NOT NULL,
          ts_code TEXT NOT NULL,
          repair_reason TEXT NOT NULL,
          repaired_at TEXT NOT NULL,
          source_file_sha256 TEXT NOT NULL,
          previous_moneyflow_json TEXT NOT NULL,
          validated_moneyflow_json TEXT NOT NULL,
          PRIMARY KEY (trade_date, ts_code)
        ) WITHOUT ROWID
    """)


def reconcile(target_path: Path, trusted_path: Path, source_file: Path, evidence_dir: Path,
              output_manifest: Path, *, commit: bool) -> dict:
    digest, source_evidence = _verify_source_artifacts(source_file, evidence_dir)
    trusted = _connect(trusted_path, readonly=True)
    target = _connect(target_path, readonly=not commit)
    try:
        active_flow, active_money, trusted_flow, trusted_money, out_of_scope = _preflight(
            target, trusted, digest,
        )
        plan = {
            "schema_version": "pingan-flow-scope-reconciliation-v1",
            "status": "dry_run" if not commit else "committing",
            "trade_date": TRADE_DATE,
            "target_database": str(target_path),
            "validated_source_database": str(trusted_path),
            "source_file": str(source_file),
            "source_file_sha256": digest,
            "validated_rows": len(trusted_flow),
            "runtime_rows_before": len(active_flow),
            "exact_value_matches_to_validated_database": len(trusted_flow),
            "quarantine_rows": len(out_of_scope),
            "quarantine_reasons": {
                reason: sum(1 for value in out_of_scope.values() if value == reason)
                for reason in sorted(set(out_of_scope.values()))
            },
            "per_row_source_hash_missing_before": len(trusted_flow),
            "source_evidence": {
                "initial_import_accepted": source_evidence["initial_runtime_import"].get("rows_processed"),
                "validated_base_rows": source_evidence["validated_base_import"].get("rows_inserted", {}).get("market_flow_daily"),
                "tdx_extension_rows": source_evidence["validated_tdx_extension"].get("rows_appended", {}).get("market_flow_daily"),
                "qfq_extension_rows": source_evidence["validated_qfq_extension"].get("rows_appended_to_market_flow_daily"),
            },
        }
        if not commit:
            return plan

        archived_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        target.execute("BEGIN IMMEDIATE")
        # Re-run all row comparisons under the write lock before changing anything.
        active_flow, active_money, trusted_flow, trusted_money, out_of_scope = _preflight(
            target, trusted, digest,
        )
        _quarantine_schema(target)
        _lineage_audit_schema(target)
        for code in trusted_flow:
            already_audited = target.execute(
                "SELECT 1 FROM market_flow_lineage_repair WHERE trade_date=? AND ts_code=?",
                (TRADE_DATE, code),
            ).fetchone()
            if not already_audited:
                target.execute(
                    "INSERT INTO market_flow_lineage_repair VALUES(?,?,?,?,?,?,?)",
                    (TRADE_DATE, code,
                     "verified flow values matched; restore missing terminal file hash and receipt metadata",
                     archived_at, digest, _json(active_money[code]), _json(trusted_money[code])),
                )
        for code, reason in out_of_scope.items():
            if target.execute(
                "SELECT 1 FROM market_flow_quarantine WHERE trade_date=? AND ts_code=?",
                (TRADE_DATE, code),
            ).fetchone():
                raise ValueError(f"quarantine archive already contains the key {code}")
            target.execute(
                "INSERT INTO market_flow_quarantine VALUES(?,?,?,?,?,?,?)",
                (TRADE_DATE, code, reason, archived_at, digest,
                 _json(active_flow[code]), _json(active_money[code])),
            )

        target.executemany(
            "DELETE FROM market_flow_daily WHERE trade_date=? AND ts_code=?",
            [(TRADE_DATE, code) for code in out_of_scope],
        )
        target.executemany(
            "DELETE FROM moneyflow_dc WHERE trade_date=? AND ts_code=? AND top_n=0",
            [(TRADE_DATE, code) for code in out_of_scope],
        )

        # Values are already identical. Refresh only the paired detailed rows
        # from the independently validated import to restore their file hash,
        # receipt time, and correct source metadata in raw_json.
        money_columns = ",".join(MONEY_FIELDS)
        update_columns = ",".join(
            f"{field}=excluded.{field}" for field in MONEY_FIELDS
            if field not in {"trade_date", "ts_code", "top_n"}
        )
        sql = (
            f"INSERT INTO moneyflow_dc({money_columns}) VALUES({','.join('?' for _ in MONEY_FIELDS)}) "
            f"ON CONFLICT(trade_date,ts_code,top_n) DO UPDATE SET {update_columns}"
        )
        target.executemany(sql, [tuple(trusted_money[code][field] for field in MONEY_FIELDS)
                                 for code in sorted(trusted_money)])

        after_flow = target.execute(
            "SELECT COUNT(*),COUNT(DISTINCT ts_code) FROM market_flow_daily WHERE trade_date=?", (TRADE_DATE,)
        ).fetchone()
        after_money = target.execute(
            "SELECT COUNT(*),COUNT(DISTINCT ts_code) FROM moneyflow_dc WHERE trade_date=? AND top_n=0", (TRADE_DATE,)
        ).fetchone()
        after_archive = target.execute(
            "SELECT COUNT(*) FROM market_flow_quarantine WHERE trade_date=?", (TRADE_DATE,)
        ).fetchone()[0]
        lineage_count = target.execute(
            "SELECT COUNT(*) FROM market_flow_daily f JOIN moneyflow_dc m "
            "ON m.trade_date=f.trade_date AND m.ts_code=f.ts_code AND m.top_n=0 "
            "WHERE f.trade_date=? AND f.source='pingan_terminal' "
            "AND json_valid(m.raw_json) "
            "AND json_extract(m.raw_json,'$.terminal_file_sha256')=? "
            "AND f.close=m.close AND f.pct_change=m.pct_change AND f.net_amount=m.net_amount "
            "AND f.buy_elg_amount IS NULL AND m.buy_elg_amount IS NULL "
            "AND f.buy_lg_amount=m.buy_lg_amount AND f.buy_md_amount=m.buy_md_amount "
            "AND f.buy_sm_amount=m.buy_sm_amount", (TRADE_DATE, digest),
        ).fetchone()[0]
        if tuple(after_flow) != (3048, 3048) or tuple(after_money) != (3048, 3048):
            raise RuntimeError("post-write active table counts failed; transaction rolled back")
        if int(after_archive) != len(out_of_scope) or int(lineage_count) != 3048:
            raise RuntimeError("post-write archive or per-row provenance check failed; transaction rolled back")
        target.commit()
        plan.update({
            "status": "completed",
            "completed_at": archived_at,
            "runtime_rows_after": int(after_flow[0]),
            "lineage_verified_rows_after": int(lineage_count),
            "quarantine_rows_after": int(after_archive),
            "values_rewritten": False,
            "raw_lineage_restored": True,
        })
        return plan
    except BaseException:
        if commit and target.in_transaction:
            target.rollback()
        raise
    finally:
        target.close()
        trusted.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-db", type=Path, default=PROJECT / "runtime" / "data" / "lumo_data.sqlite")
    parser.add_argument("--trusted-db", type=Path,
                        default=Path.home() / "AppData" / "Roaming" / "com.lumo.trade" / "data" / "lumo_data.sqlite")
    parser.add_argument("--source-file", type=Path,
                        default=PROJECT / "runtime" / "research" / "stock_flow_backfill" / "20261114" / "pingan_capital_flow.xls")
    parser.add_argument("--evidence-dir", type=Path,
                        default=PROJECT / "runtime" / "research" / "stock_flow_backfill")
    parser.add_argument("--manifest", type=Path,
                        default=PROJECT / "runtime" / "results" / "data_audit" / "pingan_flow_reconcile_20261113.json")
    parser.add_argument("--commit", action="store_true", help="apply after full source/value reconciliation")
    args = parser.parse_args()
    report = reconcile(args.target_db, args.trusted_db, args.source_file, args.evidence_dir,
                       args.manifest, commit=args.commit)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
