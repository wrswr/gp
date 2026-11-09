"""Historical-only, single-connection fetch for the preregistered 2018-2023 study."""
from __future__ import annotations

import csv
import argparse
import datetime as dt
import gzip
import hashlib
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import backtest_intraday_universe_year as collector  # noqa: E402

OUT = ROOT / "runtime/research/intraday_history_extension_20261021"
SOURCE_UNIVERSE = ROOT / "runtime/research/intraday_regime_transfer_20261021/universe.json"
MAINBOARD = re.compile(r"(?:sh\.(?:600|601|603|605)|sz\.(?:000|001|002|003))\d{3}$")
FIELDS = ("date", "time", "code", "open", "high", "low", "close", "volume", "amount")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def atomic_json(path: Path, payload: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def fetch_metadata(frozen_codes: set[str]) -> tuple[list[dict], list[dict]]:
    """Read listing dates only; do not filter on current status, ST, prices, or returns."""
    import baostock as bs

    collector._configure_socket_timeout()
    with collector._suppress_stdout():
        login = bs.login()
    if login.error_code != "0":
        raise RuntimeError(f"BaoStock login failed: {login.error_code} {login.error_msg}")
    try:
        result = bs.query_stock_basic()
        found: dict[str, dict] = {}
        while result.error_code == "0" and result.next():
            code, name, ipo_date, out_date, security_type, status = result.get_row_data()
            if code in frozen_codes and MAINBOARD.fullmatch(code) and security_type == "1":
                found[code] = {"code": code, "name": name, "ipo_date": ipo_date,
                               "out_date": out_date, "security_type": security_type,
                               "status_at_metadata_query": status}
        if result.error_code != "0":
            raise RuntimeError(f"BaoStock stock-basic query failed: {result.error_code} {result.error_msg}")
        eligible, excluded = [], []
        for code in sorted(frozen_codes):
            meta = found.get(code)
            if not meta:
                excluded.append({"code": code, "reason": "listing metadata unavailable"})
            elif not meta["ipo_date"] or meta["ipo_date"] > "2018-01-02":
                excluded.append({"code": code, "reason": "IPO after frozen raw start", "ipo_date": meta["ipo_date"]})
            else:
                # The study is historical OHLCV only; names are blank so the inherited
                # collector cannot apply a current ST-name filter to this frozen sample.
                eligible.append({"code": code, "name": "", "ipo_date": meta["ipo_date"], "out_date": meta["out_date"]})
        # Freeze a balanced sample by code hash, before requesting any bars.
        # This selection is independent of names, status, ST flags, and outcomes.
        selected = []
        for exchange in ("sh", "sz"):
            exchange_rows = [row for row in eligible if row["code"].startswith(exchange + ".")]
            exchange_rows.sort(key=lambda row: hashlib.sha256(row["code"].encode("utf-8")).hexdigest())
            if len(exchange_rows) < 60:
                raise RuntimeError(f"Only {len(exchange_rows)} IPO-eligible {exchange} codes; preregistered sample requires 60")
            selected.extend(exchange_rows[:60])
            for row in exchange_rows[60:]:
                excluded.append({"code": row["code"], "reason": "outside preregistered SHA-256 balanced sample",
                                 "ipo_date": row["ipo_date"], "selection_hash": hashlib.sha256(row["code"].encode("utf-8")).hexdigest()})
        return sorted(selected, key=lambda row: row["code"]), [
            {**item, "source_metadata": found.get(item["code"])} if "ipo_date" not in item else item for item in excluded
        ]
    finally:
        with collector._suppress_stdout():
            bs.logout()


def validate_one(code: str, path: Path, manifest_row: dict) -> dict:
    count, first, last, previous = 0, None, None, None
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        if tuple(next(reader, ())) != FIELDS:
            raise ValueError(f"{code}: unexpected CSV header")
        for line_number, row in enumerate(reader, 2):
            if len(row) != len(FIELDS) or row[2] != code:
                raise ValueError(f"{code}: malformed/code-mismatched row {line_number}")
            date, stamp = row[0], row[1]
            dt.datetime.strptime(date, "%Y-%m-%d")
            if not re.fullmatch(r"\d{17}", stamp) or not stamp.startswith(date.replace("-", "")):
                raise ValueError(f"{code}: invalid timestamp at row {line_number}")
            key = f"{date} {stamp}"
            if previous is not None and key <= previous:
                raise ValueError(f"{code}: non-increasing timestamps at row {line_number}")
            values = [float(value) for value in row[3:]]
            if not all(math.isfinite(value) for value in values):
                raise ValueError(f"{code}: non-finite values at row {line_number}")
            open_, high, low, close, volume, amount = values
            if min(open_, high, low, close) <= 0 or volume < 0 or amount < 0 or high < max(open_, low, close) or low > min(open_, high, close):
                raise ValueError(f"{code}: invalid OHLCV at row {line_number}")
            previous = key
            count += 1
            first = first or key
            last = key
    if count != int(manifest_row.get("rows") or 0) or first != manifest_row.get("first") or last != manifest_row.get("last"):
        raise ValueError(f"{code}: file/manifest count or boundary mismatch")
    return {"rows": count, "first": first, "last": last, "sha256": sha256(path)}


def reconcile_completed_files(universe: list[dict]) -> list[dict]:
    """Recover atomic files that landed after the collector's last 10-code checkpoint."""
    manifest_path = OUT / "download_manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    results = manifest.setdefault("results", {})
    recovered = []
    for stock in universe:
        code = stock["code"]
        path = OUT / "bars" / f"{code.replace('.', '_')}.csv.gz"
        prior = results.get(code, {})
        if prior.get("status") == "ok" and path.exists():
            continue
        if not path.exists() or path.stat().st_size <= 32:
            continue
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            header = tuple(next(reader, ()))
            if header != FIELDS:
                raise RuntimeError(f"Cannot resume: {path.name} has an unexpected CSV header")
            count = 0
            first = last = None
            for row in reader:
                if len(row) != len(FIELDS) or row[2] != code:
                    raise RuntimeError(f"Cannot resume: {path.name} contains malformed or mismatched rows")
                stamp = row[0] + " " + row[1]
                first = first or stamp
                last = stamp
                count += 1
        summary = {"rows": count, "first": first, "last": last}
        integrity = validate_one(code, path, summary)
        results[code] = {"code": code, "name": stock.get("name", ""), "status": "ok",
                         **summary, "file": str(path), "sha256": integrity["sha256"],
                         "recovered_from_uncheckpointed_atomic_file": True}
        recovered.append({"code": code, **integrity})
    if recovered:
        backup = OUT / "download_manifest_before_disk_reconciliation.json"
        if not backup.exists():
            backup.write_bytes(manifest_path.read_bytes())
        manifest["uncheckpointed_files_reconciled_at"] = dt.datetime.now().astimezone().isoformat()
        manifest["reconciled_disk_files"] = recovered
        atomic_json(manifest_path, manifest)
        event = {"at": manifest["uncheckpointed_files_reconciled_at"], "event": "recovered_validated_files_after_uncheckpointed_interruption",
                 "codes": [row["code"] for row in recovered], "manifest_backup": str(backup)}
        with (OUT / "download_reconciliation_events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    return recovered


def main() -> int:
    parser = argparse.ArgumentParser(description="Resume the preregistered historical-only 5m BaoStock sample.")
    parser.add_argument("--execute", action="store_true", help="explicitly start/resume network collection")
    args = parser.parse_args()
    if not args.execute:
        parser.print_help()
        return 0

    OUT.mkdir(parents=True, exist_ok=True)
    bars_dir = OUT / "bars"
    bars_dir.mkdir(exist_ok=True)
    registration_path = OUT / "preregistration.json"
    registration = json.loads(registration_path.read_text(encoding="utf-8"))
    prereg_hash = sha256(registration_path)
    source_hash = sha256(SOURCE_UNIVERSE)
    if source_hash != registration["source_universe_sha256"].upper():
        raise RuntimeError(f"Frozen source universe hash mismatch: {source_hash}")
    source_rows = json.loads(SOURCE_UNIVERSE.read_text(encoding="utf-8"))
    frozen_codes = {row["code"] for row in source_rows}
    if len(frozen_codes) != 360 or any(not MAINBOARD.fullmatch(code) for code in frozen_codes):
        raise RuntimeError("Source universe does not match the registered frozen 360-code main-board list")
    if registration.get("sample_selection") != {"eligible_frame_size": 360, "sample_size": 120, "per_exchange": 60,
            "ranking": "ascending SHA-256 of UTF-8 BaoStock code string; select first 60 separately for sh and sz",
            "selection_uses_price_or_outcomes": False}:
        raise RuntimeError("Registered deterministic sample definition mismatch")

    universe_path = OUT / "universe.json"
    metadata_path = OUT / "universe_metadata_audit.json"
    audit_path = OUT / "download_session_audit.json"
    if universe_path.exists():
        universe = json.loads(universe_path.read_text(encoding="utf-8"))
        metadata_audit = json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata_audit.get("preregistration_sha256") != prereg_hash:
            raise RuntimeError("Preregisration changed since the frozen universe was created")
        if sha256(universe_path) != metadata_audit.get("eligible_universe_sha256"):
            raise RuntimeError("Frozen eligible universe was changed; refusing to resume")
    else:
        if any(bars_dir.glob("*.csv.gz")) or (OUT / "download_manifest.json").exists():
            raise RuntimeError("Bars/manifest exist without a frozen eligible universe; refusing unsafe resume")
        universe, excluded = fetch_metadata(frozen_codes)
        if len(universe) != 120:
            raise RuntimeError(f"Expected exactly 120 preregistered stocks, found {len(universe)}")
        by_exchange = {"sh": sum(row["code"].startswith("sh.") for row in universe),
                       "sz": sum(row["code"].startswith("sz.") for row in universe)}
        if min(by_exchange.values()) < 40:
            raise RuntimeError(f"Eligible universe has insufficient exchange coverage: {by_exchange}")
        universe_path.write_text(json.dumps(universe, ensure_ascii=False, indent=2), encoding="utf-8")
        metadata_audit = {
            "frozen_at": dt.datetime.now().astimezone().isoformat(),
            "preregistration_sha256": prereg_hash,
            "source_universe_path": str(SOURCE_UNIVERSE),
            "source_universe_sha256": source_hash,
            "source_codes": len(frozen_codes),
            "ipo_cutoff": registration["raw_start"],
            "current_status_and_ST_not_used_as_filters": True,
            "eligible_codes": len(universe),
            "eligible_frame_and_sample": "Pre-2018 eligible codes ranked by SHA-256(code), lowest 60 per exchange; price/outcomes not used",
            "eligible_by_exchange": by_exchange,
            "eligible_universe_sha256": sha256(universe_path),
            "excluded_without_price_outcomes": excluded,
            "note": "BaoStock stock-basic listing metadata only; no quote or outcome data used to choose this universe.",
        }
        atomic_json(metadata_path, metadata_audit)

    if audit_path.exists():
        session_audit = json.loads(audit_path.read_text(encoding="utf-8"))
        if session_audit.get("initial_preregistration_sha256") != prereg_hash:
            raise RuntimeError("Preregisration hash differs from the initial download audit")
    else:
        session_audit = {
            "initial_download_started_at": dt.datetime.now().astimezone().isoformat(),
            "initial_preregistration_sha256": prereg_hash,
            "initial_preregistration_sha256_persisted_before_bar_requests": True,
            "frozen_universe_sha256": metadata_audit["eligible_universe_sha256"],
            "workers": 1,
            "live_market_quotes_used": False,
            "resume_events": [],
        }
        atomic_json(audit_path, session_audit)

    resolved = OUT.resolve()
    if "mainboard_5m_20251020_20261019" in str(resolved).lower():
        raise RuntimeError("Unsafe overlap with the original annual dataset")
    collector.RUN_ID = registration["study_id"]
    collector.RUN_DIR = OUT
    collector.START_DATE = registration["raw_start"]
    collector.END_DATE = registration["raw_end"]
    recovered = reconcile_completed_files(universe)
    if recovered:
        print(f"Recovered {len(recovered)} fully validated, previously uncheckpointed bar files; they will not be downloaded again.", flush=True)
    print(f"Historical-only fetch: {len(universe)} frozen eligible codes; {collector.START_DATE}..{collector.END_DATE}; workers=1", flush=True)
    print(f"PREREG_SHA256={prereg_hash}; UNIVERSE_SHA256={metadata_audit['eligible_universe_sha256']}; LIVE_QUOTES=False", flush=True)
    status = collector.fetch(workers=1, limit=0)

    manifest_path = OUT / "download_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    integrity, failures = {}, []
    for row in universe:
        code = row["code"]
        result = manifest.get("results", {}).get(code, {})
        if result.get("status") != "ok":
            failures.append({"code": code, "reason": result.get("error", "missing successful result")})
            continue
        path = bars_dir / f"{code.replace('.', '_')}.csv.gz"
        try:
            integrity[code] = validate_one(code, path, result)
            result["sha256"] = integrity[code]["sha256"]
        except Exception as exc:
            failures.append({"code": code, "reason": str(exc)})
    manifest.update({
        "run_id": registration["study_id"],
        "source": "BaoStock query_history_k_data_plus frequency=5 adjustflag=3",
        "start_date": registration["raw_start"], "end_date": registration["raw_end"],
        "live_data_used": False, "live_market_quotes_used": False, "workers": 1,
        "preregistration_sha256_at_start": prereg_hash,
        "frozen_universe_sha256": metadata_audit["eligible_universe_sha256"],
        "integrity_validated_codes": len(integrity),
        "integrity_failures": failures,
        "integrity_manifest": str((OUT / "bar_integrity.json").resolve()),
    })
    atomic_json(manifest_path, manifest)
    atomic_json(OUT / "bar_integrity.json", {
        "verified_at": dt.datetime.now().astimezone().isoformat(),
        "valid_codes": len(integrity), "failed_codes": failures, "per_code": integrity,
        "validation": "gzip/CSV header, code, timestamp order, numeric finiteness, OHLCV bounds, count/boundary match, SHA-256",
    })
    session_audit["last_fetch_finished_at"] = dt.datetime.now().astimezone().isoformat()
    session_audit["last_fetch_exit_status"] = status
    session_audit["integrity_validated_codes"] = len(integrity)
    session_audit["integrity_failures"] = failures
    atomic_json(audit_path, session_audit)
    print(f"Download status={status}; integrity valid={len(integrity)}/{len(universe)}; failures={len(failures)}", flush=True)
    return 2 if status or failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
