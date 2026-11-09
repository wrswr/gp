"""Generate point-in-time P3 retrospective replay scores for a frozen F4 universe.

This is a research replay, not an archived contemporaneous forecast. It reads
only local Qlib CN daily OHLC binaries and a frozen date/instrument denominator.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
from collections import defaultdict
from pathlib import Path

import numpy as np


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_series(path: Path, n_calendar: int) -> np.ndarray:
    raw = path.read_bytes()
    if len(raw) < 4 or (len(raw) - 4) % 4:
        raise ValueError(f"bad Qlib binary series size: {path}")
    offset_f = struct.unpack_from("<f", raw, 0)[0]
    offset = int(offset_f)
    if offset_f != offset or offset < 0:
        raise ValueError(f"bad Qlib binary offset: {path}")
    values = np.frombuffer(raw, dtype="<f4", offset=4)
    if offset + len(values) > n_calendar:
        raise ValueError(f"Qlib series overruns calendar: {path}")
    aligned = np.full(n_calendar, np.nan, dtype=np.float64)
    aligned[offset:offset + len(values)] = values
    return aligned


def b1_point_return(op: np.ndarray, hi: np.ndarray, lo: np.ndarray,
                    cl: np.ndarray) -> float | None:
    """Return the service's B1 center-line point return for 21 daily bars."""
    if not (len(op) == len(hi) == len(lo) == len(cl) == 21):
        raise ValueError("B1 replay requires exactly 21 daily OHLC bars")
    if not (np.isfinite(op).all() and np.isfinite(hi).all()
            and np.isfinite(lo).all() and np.isfinite(cl).all()):
        return None
    if ((op <= 0).any() or (hi <= 0).any() or (lo <= 0).any() or (cl <= 0).any()
            or (hi < lo).any() or (cl < lo).any() or (cl > hi).any()
            or (op < lo).any() or (op > hi).any()):
        return None
    returns = cl[1:] / cl[:-1] - 1.0
    recent, recent20 = returns[-5:], returns[-20:]
    close_vol = float(np.std(recent20, ddof=1))
    range_parts = np.log(hi[-20:] / lo[-20:]) ** 2 / (4.0 * math.log(2.0))
    range_vol = float(np.sqrt(np.mean(range_parts)))
    if not math.isfinite(close_vol) or not math.isfinite(range_vol) or max(close_vol, range_vol) <= 0:
        return None
    mean = (float(np.mean(recent)) + float(np.mean(recent20))) / 2.0
    drift = min(max(mean, -close_vol * 0.5), close_vol * 0.5)
    result = float(math.expm1(drift))
    return result if math.isfinite(result) else None


def cross_sectional_zscores(values: dict[str, float | None]) -> dict[str, float | None]:
    good = [value for value in values.values() if value is not None and math.isfinite(value)]
    if len(good) < 2:
        return {code: None for code in values}
    mean = float(np.mean(good))
    sd = float(np.std(good, ddof=1))
    if not math.isfinite(sd) or sd <= 0:
        return {code: None for code in values}
    return {code: ((float(value) - mean) / sd if value is not None and math.isfinite(value) else None)
            for code, value in values.items()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", required=True, type=Path)
    ap.add_argument("--freeze", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    root = args.data_root.resolve(strict=True)
    freeze_path = args.freeze.resolve(strict=True)
    out = args.out.resolve()
    if out.exists():
        raise SystemExit(f"refusing to overwrite: {out}")
    freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
    if freeze.get("schema") != "c6-f4-extended-retrospective-freeze-v1" or freeze.get("status") != "frozen_before_extended_metrics":
        raise ValueError("unexpected or unfrozen denominator")
    dates_by_code: dict[str, list[tuple[int, str]]] = defaultdict(list)
    calendar_path = root / "calendars" / "day.txt"
    calendar = [s.strip() for s in calendar_path.read_text(encoding="ascii").splitlines() if s.strip()]
    index = {day: i for i, day in enumerate(calendar)}
    pit = freeze["pit_instruments_by_date"]
    dates = sorted(pit)
    for day in dates:
        if day not in index:
            raise ValueError(f"frozen origin absent from provider calendar: {day}")
        for code in pit[day]:
            dates_by_code[code].append((index[day], day))
    requested = int(freeze["requested_rows"])
    if sum(map(len, dates_by_code.values())) != requested:
        raise ValueError("frozen PIT denominator count mismatch")

    # Load each security's four OHLC series once; score each frozen date using
    # exactly the 21 completed bars ending at that origin. Invalid source rows
    # are retained as missing in the output denominator.
    scores_by_day: dict[str, dict[str, float | None]] = {day: {} for day in dates}
    source_root = root / "features"
    total_codes = len(dates_by_code)
    for n, code in enumerate(sorted(dates_by_code), 1):
        bars = {}
        try:
            for field in ("open", "high", "low", "close"):
                bars[field] = read_series(source_root / code / f"{field}.day.bin", len(calendar))
        except (OSError, ValueError) as exc:
            for _, day in dates_by_code[code]:
                scores_by_day[day][code] = None
            continue
        for t, day in dates_by_code[code]:
            if t < 20:
                scores_by_day[day][code] = None
                continue
            op = bars["open"][t - 20:t + 1]
            hi = bars["high"][t - 20:t + 1]
            lo = bars["low"][t - 20:t + 1]
            cl = bars["close"][t - 20:t + 1]
            scores_by_day[day][code] = b1_point_return(op, hi, lo, cl)
        if n % 100 == 0 or n == total_codes:
            print(f"P3_REPLAY_PROGRESS securities={n}/{total_codes}", flush=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    counts = {"requested": requested, "available": 0, "missing": 0}
    with out.open("x", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"schema": "c6-f4-extended-p3-retrospective-replay-v1",
                            "status": "retrospective_replay_not_archived_forecasts",
                            "freeze_sha256": sha256(freeze_path),
                            "provider_calendar_sha256": sha256(calendar_path),
                            "provider_csi300_intervals_sha256": sha256(root / "instruments" / "csi300.txt"),
                            "source_semantics": "Qlib provider-normalized OHLC; adjustment/corporate-action lineage not independently certified",
                            "origin_semantics": "P3 B1 service logic replayed after origin close using only bars through origin",
                            "requested_rows": requested}, sort_keys=True) + "\n")
        for day in dates:
            values = scores_by_day[day]
            zscores = cross_sectional_zscores(values)
            for code in pit[day]:
                raw = values.get(code)
                z = zscores.get(code)
                if z is None or not math.isfinite(z):
                    counts["missing"] += 1
                    status = "missing_or_invalid_ohlc_or_dispersion"
                else:
                    counts["available"] += 1
                    status = "available"
                f.write(json.dumps({"date": day, "instrument": code, "p3_raw_return_score": raw,
                                    "p3_cross_sectional_score_z": z, "status": status}, sort_keys=True) + "\n")
    if counts["available"] + counts["missing"] != counts["requested"]:
        raise RuntimeError("output denominator not conserved")
    print(json.dumps({"status": "generated", **counts, "freeze_sha256": sha256(freeze_path),
                      "output_sha256": sha256(out), "output": str(out)}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
