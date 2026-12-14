#!/usr/bin/env python3
"""Append one dated PingAn industry-map snapshot with source lineage.

Dry-run by default. The importer accepts only the official local block file,
requires an exact date match to PingAn's in-scope daily roster/flow evidence,
and never overwrites a prior file-hash version.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
DEFAULT_TERMINAL_ROOT = Path(r"E:\平安证券金融终端2.0")
DEFAULT_DB = Path(os.getenv("APPDATA", Path.home() / "AppData" / "Roaming")) / "com.lumo.trade" / "data" / "lumo_data.sqlite"
DEFAULT_CONFIG = Path(os.getenv("APPDATA", Path.home() / "AppData" / "Roaming")) / "com.lumo.trade" / "config"
MAINBOARD_PREFIXES = ("000", "001", "002", "003", "600", "601", "603", "605")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SHANGHAI = ZoneInfo("Asia/Shanghai")


class ImportRejected(ValueError):
    pass


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse_file(path: Path) -> tuple[str, str, dict[str, set[str]]]:
    raw = path.read_bytes()
    file_hash = _sha256(raw)
    try:
        text = raw.decode("gb18030")
    except UnicodeDecodeError as exc:
        raise ImportRejected("PingAn block file encoding is not recognized") from exc
    section = ""
    version = ""
    names: dict[str, str] = {}
    contexts: dict[str, str] = {}
    for line in text.splitlines():
        value = line.strip()
        if value.startswith("[") and value.endswith("]"):
            section = value[1:-1]
            continue
        if "=" not in value:
            continue
        key, field = value.split("=", 1)
        key, field = key.strip(), field.strip()
        if section == "ConfigInfo" and key == "ConfigVer":
            version = field
        elif section == "BLOCK_NAME_MAP_TABLE":
            names[key] = field
        elif section == "BLOCK_STOCK_CONTEXT":
            contexts[key] = field
    match = re.search(r"\|(\d{8})$", version)
    if not match:
        raise ImportRejected("PingAn industry snapshot has no dated ConfigVer")
    try:
        snapshot_date = datetime.strptime(match.group(1), "%Y%m%d").date().isoformat()
    except ValueError as exc:
        raise ImportRejected("PingAn industry snapshot ConfigVer date is invalid") from exc
    if not names or not contexts:
        raise ImportRejected("PingAn industry file lacks name/context tables")

    by_code: dict[str, set[str]] = defaultdict(set)
    for block_id, entries in contexts.items():
        industry = names.get(block_id, "").strip()
        if not industry:
            continue
        for entry in entries.split(","):
            item = re.fullmatch(r"\s*\d+:([0-9]{6})\s*", entry)
            if not item:
                continue
            code = item.group(1)
            if code.startswith(MAINBOARD_PREFIXES):
                by_code[code].add(industry)
    return snapshot_date, version, by_code


def _read_only_connection(path: Path) -> sqlite3.Connection:
    uri = "file:" + path.resolve().as_posix() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=30)


def _prepare(path: Path, conn: sqlite3.Connection) -> tuple[dict, list[tuple]]:
    from data_store.stock_universe import is_current_stock_universe_member

    snapshot_date, version, file_map = _parse_file(path)
    roster_rows = conn.execute(
        "SELECT ts_code, name FROM market_flow_daily "
        "WHERE trade_date=? AND source='pingan_terminal' ORDER BY ts_code",
        (snapshot_date,),
    ).fetchall()
    roster: dict[str, str] = {}
    for raw_code, name in roster_rows:
        code = re.sub(r"\D", "", str(raw_code or ""))
        name = str(name or "").strip()
        if len(code) != 6 or not is_current_stock_universe_member(code, name):
            raise ImportRejected(f"PingAn daily roster contains an out-of-scope code/name: {code}")
        if code in roster:
            raise ImportRejected(f"PingAn daily roster duplicates code {code}")
        roster[code] = name
    if not roster:
        raise ImportRejected(f"No PingAn daily roster exists for {snapshot_date}")

    flow_rows = conn.execute(
        "SELECT ts_code, raw_json FROM moneyflow_dc WHERE trade_date=? AND top_n=0",
        (snapshot_date,),
    ).fetchall()
    flow_codes: set[str] = set()
    flow_hashes: set[str] = set()
    for raw_code, raw_json in flow_rows:
        code = re.sub(r"\D", "", str(raw_code or ""))
        try:
            evidence = json.loads(raw_json or "{}")
        except (TypeError, json.JSONDecodeError) as exc:
            raise ImportRejected("PingAn daily money-flow provenance JSON is invalid") from exc
        if evidence.get("source") != "pingan_terminal":
            raise ImportRejected("Same-day money-flow snapshot contains a non-PingAn source")
        digest = str(evidence.get("terminal_file_sha256") or "").lower()
        if not SHA256_RE.fullmatch(digest):
            raise ImportRejected("Same-day money-flow row lacks a valid terminal file SHA256")
        flow_hashes.add(digest)
        flow_codes.add(code)
    if flow_codes != set(roster) or len(flow_rows) != len(roster):
        raise ImportRejected("PingAn roster and same-day money-flow code coverage do not match exactly")
    if len(flow_hashes) != 1:
        raise ImportRejected("Same-day PingAn flow rows do not share one verified import-file hash")

    extra = set(file_map) - set(roster)
    missing = {code for code in roster if code not in file_map}
    ambiguous = {code for code in roster if len(file_map.get(code, set())) != 1}
    if missing or ambiguous:
        raise ImportRejected(
            f"Industry map/eligible roster mismatch: missing={len(missing)}, ambiguous={len(ambiguous)}"
        )
    mapped = {code: next(iter(file_map[code])) for code in roster}
    if len(mapped) != len(roster) or any(not sector for sector in mapped.values()):
        raise ImportRejected("Industry map is incomplete or has blank sectors")

    raw = path.read_bytes()
    file_hash = _sha256(raw)
    imported_at = datetime.now(SHANGHAI).isoformat()
    file_mtime_at = datetime.fromtimestamp(path.stat().st_mtime, SHANGHAI).isoformat()
    source_file = str(path.resolve())
    records = []
    for code, industry in sorted(mapped.items()):
        row_material = json.dumps(
            {"date": snapshot_date, "code": code, "industry": industry,
             "source_file_sha256": file_hash, "source_version": version},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        records.append((
            snapshot_date, file_hash, code, industry, "pingan_terminal",
            source_file, version, file_mtime_at, imported_at, _sha256(row_material),
        ))
    report = {
        "mode": "apply" if os.environ.get("PINGAN_INDUSTRY_IMPORT_APPLY") == "1" else "dry_run",
        "source": "pingan_terminal", "dataset": "sector_classification",
        "snapshot_date": snapshot_date, "source_version": version,
        "source_file": source_file, "source_file_sha256": file_hash,
        "same_day_moneyflow_file_sha256": next(iter(flow_hashes)),
        "eligible_roster": len(roster), "mapped_codes": len(mapped),
        "sector_count": len(set(mapped.values())), "missing_codes": 0,
        "ambiguous_codes": 0, "unmatched_source_codes_ignored": len(extra),
        "rows_prepared": len(records), "imported_at": imported_at,
    }
    return report, records


def main() -> int:
    parser = argparse.ArgumentParser(description="Import a dated PingAn industry classification snapshot.")
    parser.add_argument("--source-file", type=Path,
                        default=DEFAULT_TERMINAL_ROOT / "blockupdate" / "block_industry.ini")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--apply", action="store_true", help="Append validated rows; default is read-only dry-run.")
    args = parser.parse_args()
    if not args.source_file.is_file() or not args.db.is_file():
        parser.error("source file and production database must both exist")
    os.environ["KRONOS_SQLITE_PATH"] = str(args.db)
    os.environ["KRONOS_CONFIG_DIR"] = str(args.config_dir)
    os.environ["PINGAN_INDUSTRY_IMPORT_APPLY"] = "1" if args.apply else "0"
    sys.path.insert(0, str(REPO))

    from data_store.source_rights_gate import require_source_rights
    decision = require_source_rights(
        "pingan_terminal", "sector_classification", "current_review", frequency="1d",
    )
    if not decision.allowed:
        raise SystemExit(f"PingAn industry import blocked: {decision.reason_code}")

    if args.apply:
        from data_store.connection import get_conn
        conn = get_conn()
    else:
        conn = _read_only_connection(args.db)
    try:
        report, records = _prepare(args.source_file, conn)
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pingan_industry_mapping_snapshot'"
        ).fetchone()
        existing = 0
        if exists:
            existing = conn.execute(
                "SELECT COUNT(*) FROM pingan_industry_mapping_snapshot "
                "WHERE snapshot_date=? AND source_file_sha256=?",
                (report["snapshot_date"], report["source_file_sha256"]),
            ).fetchone()[0]
        report["rows_already_present"] = int(existing)
        report["rows_to_append"] = len(records) - int(existing)
        if args.apply:
            # Existing same-hash rows are immutable; a mismatched partial batch
            # is rejected instead of being repaired by overwriting old records.
            if existing:
                stored = {
                    row[0]: (row[1], row[2]) for row in conn.execute(
                        "SELECT code, industry, row_sha256 FROM pingan_industry_mapping_snapshot "
                        "WHERE snapshot_date=? AND source_file_sha256=?",
                        (report["snapshot_date"], report["source_file_sha256"]),
                    )
                }
                incoming = {row[2]: (row[3], row[9]) for row in records}
                if any(incoming.get(code) != value for code, value in stored.items()):
                    raise ImportRejected("existing same-hash snapshot rows conflict; nothing was overwritten")
            conn.executemany(
                "INSERT OR IGNORE INTO pingan_industry_mapping_snapshot "
                "(snapshot_date,source_file_sha256,code,industry,source,source_file,source_version,"
                "file_mtime_at,imported_at,row_sha256) VALUES (?,?,?,?,?,?,?,?,?,?)",
                records,
            )
            conn.commit()
            after = conn.execute(
                "SELECT COUNT(*) FROM pingan_industry_mapping_snapshot "
                "WHERE snapshot_date=? AND source_file_sha256=?",
                (report["snapshot_date"], report["source_file_sha256"]),
            ).fetchone()[0]
            if int(after) != len(records):
                raise ImportRejected(f"post-write count mismatch: expected {len(records)}, got {after}")
            report["rows_written"] = int(after) - int(existing)
            report["mode"] = "apply"
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
