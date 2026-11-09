"""Freeze an extended C6 F4 retrospective confirmation denominator.

This only reads the local Qlib calendar and PIT instrument intervals. It does
not inspect outcomes or compute metrics. Output must be a fresh isolated file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path


IMAGE_ID = "sha256:65b93976d81b03ecefe1f14e011b37bb957b5f8a2e55a44b9b61ff499f8830cd"
IMAGE = "pyqlib/qlib_image_stable:stable"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--data-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", default="2024-02-01")
    parser.add_argument("--end", default="2026-08-31")
    args = parser.parse_args()
    root = args.data_root.resolve(strict=True)
    manifest_path = args.data_manifest.resolve(strict=True)
    output = args.output.resolve()
    if output.exists():
        raise SystemExit(f"refusing to overwrite frozen denominator: {output}")
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    if end <= start or start <= date(2024, 1, 31):
        raise SystemExit("extended confirmation must start after the inspected 2024-01 cohort")

    calendar_path = root / "calendars" / "day.txt"
    calendar = [line.strip() for line in calendar_path.read_text(encoding="ascii").splitlines() if line.strip()]
    dates = [d for d in calendar if args.start <= d <= args.end]
    if not dates or dates[0] < args.start or dates[-1] > args.end:
        raise SystemExit("no calendar sessions in requested interval")
    if dates[0] <= "2024-01-31":
        raise SystemExit("date window overlaps the previously inspected cohort")

    instrument_path = root / "instruments" / "csi300.txt"
    intervals: list[tuple[str, str, str]] = []
    for line in instrument_path.read_text(encoding="ascii").splitlines():
        parts = line.split()
        if len(parts) != 3:
            raise SystemExit(f"invalid point-in-time interval row: {line!r}")
        symbol, first, last = parts
        date.fromisoformat(first)
        date.fromisoformat(last)
        intervals.append((symbol, first, last))

    per_date: dict[str, list[str]] = {}
    for day in dates:
        active = sorted({symbol for symbol, first, last in intervals if first <= day <= last})
        if len(active) < 250:
            raise SystemExit(f"unexpectedly incomplete PIT CSI300 membership on {day}: {len(active)}")
        per_date[day] = active
    requested = sum(map(len, per_date.values()))
    if requested < 100_000:
        raise SystemExit(f"extended full-universe denominator too small: {requested}")

    result = {
        "schema": "c6-f4-extended-retrospective-freeze-v1",
        "status": "frozen_before_extended_metrics",
        "scope": "forecast-only retrospective replay; no trading, portfolio, product, or live data path",
        "confirmation_window": {"requested_start": args.start, "requested_end": args.end,
                                "first_session": dates[0], "last_session": dates[-1],
                                "sessions": len(dates)},
        "sample_rule": "all instruments whose Qlib csi300.txt PIT interval includes the forecast-origin session; no random subsample",
        "date_denominators": {day: len(symbols) for day, symbols in per_date.items()},
        "pit_instruments_by_date": per_date,
        "requested_rows": requested,
        "horizons_sessions": [1, 2, 3],
        "target": "C[t+h]/C[t]-1; h in Qlib CN trading sessions; labels mature through each origin+h",
        "train": {"start": "2018-01-01", "end": "2023-06-27"},
        "validation": {"start": "2023-07-03", "end": "2023-12-26"},
        "purge": {"minimum_sessions_between_validation_label_end_and_confirmation": 3,
                  "validation_label_maturity_cutoff": "2023-12-29"},
        "metrics_frozen": ["requested/available/missing/immature denominators", "MAE", "RMSE",
                           "direction vs cross-sectional mean", "daily Spearman Rank IC",
                           "paired date-cluster bootstrap intervals", "time-period slices",
                           "prior-session CSI300 equal-weight regime slices"],
        "no_tuning_after_confirmation": True,
        "model_config": {"feature_handler": "Alpha158", "candidate": "LightGBM",
                         "seed_base": 20261102, "num_boost_round": 80,
                         "early_stopping_rounds": 10, "num_leaves": 16,
                         "learning_rate": 0.05, "n_jobs": 2},
        "runtime": {"image": IMAGE, "image_id": IMAGE_ID,
                    "network": "none", "source_and_data_mounts": "read-only",
                    "container_root": "read-only", "limits": {"cpus": 2, "memory": "5g", "pids": 64}},
        "data": {"dataset": "joshuaxql/qlib_data", "manifest_sha256": sha256(manifest_path),
                 "calendar_sha256": sha256(calendar_path),
                 "csi300_intervals_sha256": sha256(instrument_path),
                 "provider_manifest_path": str(manifest_path)},
        "limitations": [
            "These are reconstructed historical service replays, not contemporaneously archived Lumo forecasts.",
            "Qlib source membership and price adjustment/corporate-action lineage are not independently certified as authoritative.",
            "The dataset provider documentation attributes upstream market data to Tushare; review terms before product use or redistribution.",
            "Forecast-origin availability is modeled as after the origin close; intraday receipt times are absent.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps({"status": result["status"], "first": dates[0], "last": dates[-1],
                      "sessions": len(dates), "requested_rows": requested,
                      "min_members": min(result["date_denominators"].values()),
                      "max_members": max(result["date_denominators"].values())}, sort_keys=True))


if __name__ == "__main__":
    main()
