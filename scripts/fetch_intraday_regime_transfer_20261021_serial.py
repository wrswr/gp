"""Fetch frozen-universe historical-only 5m bars for a preregistered study."""
from __future__ import annotations

import hashlib
import csv
import gzip
import json
import re
import sys
import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import backtest_intraday_universe_year as collector  # noqa: E402

OUT = ROOT / "runtime/research/intraday_regime_transfer_20261021"
ANNUAL_DIR = ROOT / "runtime/research/mainboard_5m_20251020_20261019"
SOURCE_MANIFEST = ROOT / "runtime/research/intraday_calibration_v2/dataset_manifest.json"
MAINBOARD = re.compile(r"(?:600|601|603|605|000|001|002|003)\d{3}$")
RAW_FIELDS = ("date", "time", "code", "open", "high", "low", "close", "volume", "amount")


def validate_uncommitted_file(code: str, path: Path) -> dict:
    """Reconstruct a worker result only from an atomically published, fully valid gzip CSV."""
    digest_before = hashlib.sha256(path.read_bytes()).hexdigest()
    stat_before = path.stat()
    count = 0
    first = last = None
    previous = None
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = tuple(next(reader, ()))
        if header != RAW_FIELDS:
            raise ValueError(f"unexpected fields: {header}")
        for line_number, values in enumerate(reader, 2):
            if len(values) != len(RAW_FIELDS):
                raise ValueError(f"row {line_number} has {len(values)} columns")
            date, time_value, row_code = values[:3]
            if row_code != code:
                raise ValueError(f"row {line_number} contains code {row_code}, expected {code}")
            stamp = f"{date} {time_value}"
            dt.datetime.strptime(date, "%Y-%m-%d")
            if not re.fullmatch(r"\d{17}", time_value) or not time_value.startswith(date.replace("-", "")):
                raise ValueError(f"row {line_number} has invalid BaoStock timestamp {time_value!r}")
            if previous is not None and stamp <= previous:
                raise ValueError(f"row {line_number} is not strictly time ordered")
            for field, value in zip(RAW_FIELDS[3:], values[3:]):
                float(value)
            previous = stamp
            if first is None:
                first = stamp
            last = stamp
            count += 1
    if count == 0:
        raise ValueError("file contains no bars")
    stat_after = path.stat()
    digest_after = hashlib.sha256(path.read_bytes()).hexdigest()
    if (stat_before.st_size, stat_before.st_mtime_ns, digest_before) != (
        stat_after.st_size, stat_after.st_mtime_ns, digest_after
    ):
        raise ValueError("file changed while being validated")
    return {"code": code, "name": "", "status": "ok", "rows": count,
            "first": first, "last": last, "file": str(path.resolve()), "sha256_at_reconciliation": digest_after}


def main() -> int:
    out_resolved = OUT.resolve()
    annual_resolved = ANNUAL_DIR.resolve()
    if (out_resolved == annual_resolved or annual_resolved in out_resolved.parents
            or out_resolved in annual_resolved.parents):
        raise RuntimeError(f"Refusing unsafe research output path: {out_resolved}")
    print(f"SAFE_OUTPUT_DIR={out_resolved}; ORIGINAL_ANNUAL_DIR={annual_resolved}", flush=True)
    registration_path = OUT / "preregistration.json"
    registration = json.loads(registration_path.read_text(encoding="utf-8"))
    source_manifest = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    source_stocks = source_manifest["stocks"]
    codes = sorted({str(row["code"]).zfill(6) for row in source_stocks})
    invalid = [code for code in codes if not MAINBOARD.fullmatch(code)]
    if invalid or len(codes) != 360:
        raise RuntimeError(f"Frozen universe mismatch: count={len(codes)}, invalid={invalid[:10]}")

    universe = []
    for row in sorted(source_stocks, key=lambda item: item["code"]):
        code = str(row["code"]).zfill(6)
        exchange = "sh" if code.startswith(("600", "601", "603", "605")) else "sz"
        universe.append({"code": f"{exchange}.{code}", "name": "", "ipo_date": "", "out_date": ""})
    OUT.mkdir(parents=True, exist_ok=True)
    universe_path = OUT / "universe.json"
    if universe_path.exists():
        frozen_universe = json.loads(universe_path.read_text(encoding="utf-8"))
        frozen_codes = [str(row["code"]) for row in frozen_universe]
        expected_codes = [str(row["code"]) for row in universe]
        if frozen_codes != expected_codes:
            raise RuntimeError("Existing frozen universe differs from the registered 360-code sample; refusing to overwrite it")
        universe = frozen_universe
    else:
        universe_path.write_text(json.dumps(universe, ensure_ascii=False, indent=2), encoding="utf-8")

    collector.RUN_ID = "intraday_regime_transfer_20261021"
    collector.RUN_DIR = OUT
    collector.START_DATE = registration["raw_start"]
    collector.END_DATE = registration["raw_end"]
    prereg_hash = hashlib.sha256(registration_path.read_bytes()).hexdigest()
    isolated = (out_resolved != annual_resolved and annual_resolved not in out_resolved.parents
                and out_resolved not in annual_resolved.parents)
    if not isolated:
        raise RuntimeError("Output path is not isolated from the original annual research directory")
    print(f"ASSERT_OUTPUT_ISOLATED={isolated}", flush=True)
    print(f"Historical-only BaoStock 5m download: {len(universe)} frozen main-board names; "
          f"{collector.START_DATE}..{collector.END_DATE}; prereg_sha256={prereg_hash}", flush=True)
    print("No live endpoint is called. This resume/new-run variant uses one serialized BaoStock connection per the provider access rules.", flush=True)

    # The prior downloader process ended between ten-file manifest checkpoints.
    # Preserve/validate complete atomically-published files that are on disk but
    # absent from the last committed manifest before asking the resumable fetcher
    # to decide what still needs downloading.
    manifest_path = OUT / "download_manifest.json"
    sidecar_path = OUT / "download_session_audit.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8")) if sidecar_path.exists() else {
        "initial_download_started_at": None,
        "initial_preregistration_sha256": None,
        "initial_preregistration_hash_persisted_at_start": False,
        "resume_events": [],
    }
    prior_manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    sidecar["initial_download_started_at"] = sidecar.get("initial_download_started_at") or prior_manifest.get("started_at")
    resume_event = {
        "resumed_at": dt.datetime.now().astimezone().isoformat(),
        "preregistration_sha256_at_resume": prereg_hash,
        "manifest_results_before_resume": len(prior_manifest.get("results", {})),
        "disk_files_before_resume": 0,
        "reconciled_files": [], "invalid_uncommitted_files": [],
    }
    resume_event["frozen_universe_sha256_at_resume"] = hashlib.sha256(universe_path.read_bytes()).hexdigest()
    source_codes = sorted({str(row["code"]).zfill(6) for row in source_stocks})
    expected_source_codes = [
        ("sh." if code.startswith(("600", "601", "603", "605")) else "sz.") + code
        for code in source_codes
    ]
    resume_event["frozen_universe_matches_source"] = [str(row["code"]) for row in universe] == expected_source_codes
    if not resume_event["frozen_universe_matches_source"]:
        raise RuntimeError("Frozen universe no longer matches the registered source; refusing to resume")
    resume_event["initial_manifest_preregistration_sha256_field"] = prior_manifest.get("preregistration_sha256")
    resume_event["initial_preregistration_hash_persisted"] = bool(sidecar.get("initial_preregistration_sha256"))
    results = prior_manifest.get("results", {})
    disk_files = sorted((OUT / "bars").glob("*.csv.gz"))
    resume_event["disk_files_before_resume"] = len(disk_files)
    universe_by_file = {f"{row['code'].replace('.', '_')}.csv.gz": row for row in universe}
    for path in disk_files:
        if path.name in universe_by_file:
            code = universe_by_file[path.name]["code"]
            if code in results and results[code].get("status") == "ok":
                continue
            try:
                entry = validate_uncommitted_file(code, path)
                results[code] = entry
                resume_event["reconciled_files"].append({
                    "code": code, "file": path.name, "rows": entry["rows"],
                    "first": entry["first"], "last": entry["last"],
                    "sha256": entry["sha256_at_reconciliation"],
                })
            except Exception as exc:
                resume_event["invalid_uncommitted_files"].append({"file": path.name, "error": str(exc)})
    sidecar.setdefault("resume_events", []).append(resume_event)
    sidecar["updated_at"] = dt.datetime.now().astimezone().isoformat()
    sidecar_path.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")
    if resume_event["reconciled_files"]:
        prior_manifest["results"] = results
        prior_manifest["updated_at"] = sidecar["updated_at"]
        prior_manifest["resume_reconciled_files"] = [item["code"] for item in resume_event["reconciled_files"]]
        collector._atomic_json(manifest_path, prior_manifest)
    print(f"RESUME_RECONCILIATION: disk={len(disk_files)}, reconciled={len(resume_event['reconciled_files'])}, "
          f"invalid={len(resume_event['invalid_uncommitted_files'])}; details={sidecar_path}", flush=True)
    status = collector.fetch(workers=1, limit=0)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["preregistration_sha256_at_resume"] = prereg_hash
    manifest["initial_preregistration_sha256"] = sidecar.get("initial_preregistration_sha256")
    manifest["initial_preregistration_hash_persisted_at_start"] = False
    manifest["download_session_audit"] = str(sidecar_path.resolve())
    manifest["live_data_used"] = False
    manifest["frozen_universe_source"] = str(SOURCE_MANIFEST)
    manifest["universe_size"] = len(universe)
    manifest["universe_definition"] = "frozen 360-security main-board sample from existing research manifest; excludes ChiNext/STAR/Beijing; includes survivor/current-universe bias"
    collector._atomic_json(manifest_path, manifest)
    print(f"DOWNLOAD_STATUS={status}; completed={manifest.get('completed_count')}; "
          f"errors={manifest.get('error_count')}; bars={manifest.get('total_bars')}", flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
