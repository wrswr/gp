import hashlib
import json
import math
import os
import struct
import sys
from pathlib import Path

PROJECT = Path(os.environ.get("LUMO_PROJECT_ROOT", r"E:\lumo-trade")).resolve()
DATA = Path(os.environ["QLIB_DATA"]).resolve()
QLIB_RESULT = Path(os.environ["QLIB_RESULT"]).resolve()
OUT = Path(os.environ["QLIB_OUT"]).resolve()
sys.path.insert(0, str(PROJECT))
from analysis.daily_forecast_service import DailyForecastService


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def series(path, n):
    raw = path.read_bytes()
    off_f = struct.unpack("<f", raw[:4])[0]
    off = int(off_f)
    if off_f != off or off < 0 or (len(raw) - 4) % 4:
        raise ValueError(f"bad series format: {path}")
    vals = list(struct.unpack("<" + "f" * ((len(raw) - 4) // 4), raw[4:]))
    if off + len(vals) > n:
        raise ValueError(f"calendar overflow: {path}")
    return [None] * off + vals + [None] * (n - off - len(vals))


def main():
    q = json.loads(QLIB_RESULT.read_text(encoding="utf-8"))
    rows = q["rows"]
    dates = sorted({r["date"] for r in rows})
    selected = {d: {r["instrument"] for r in rows if r["date"] == d} for d in dates}
    calendar = (DATA / "calendars/day.txt").read_text(encoding="ascii").splitlines()
    idx = {day: i for i, day in enumerate(calendar)}
    universe = []
    for line in (DATA / "instruments/csi300.txt").read_text(encoding="ascii").splitlines():
        p = line.split()
        if len(p) == 3:
            universe.append((p[0], p[1], p[2]))
    # Cache the complete Qlib CSI300 OHLC input once; don't fetch or mutate it.
    cache = {}
    for code, _, _ in universe:
        cache[code] = {
            f: series(DATA / "features" / code / f"{f}.day.bin", len(calendar))
            for f in ("open", "high", "low", "close")
        }
    service = DailyForecastService()
    actual = {(r["date"], r["instrument"]): float(r["actual"]) for r in rows}
    model_pred = {(r["date"], r["instrument"]): float(r["prediction"]) for r in rows}
    out_rows, daily_count = [], {}
    for day in dates:
        t = idx[day]
        active = [code for code, first, last in universe if first <= day <= last]
        raw_b1 = {}
        for code in active:
            recs = []
            for i in range(t - 20, t + 1):
                bar = {f: cache[code][f][i] for f in ("open", "high", "low", "close")}
                if any(v is None or not math.isfinite(v) or v <= 0 for v in bar.values()):
                    raise ValueError(f"missing history {code} {calendar[i]}")
                recs.append({"date": calendar[i], **bar})
            contract = {
                "schema_version": "lumo-quant-input-v1", "frequency": "1d",
                "analysis_allowed": True, "data_status": "available", "completeness": "complete",
                "provisional": False, "code": code, "source": "pinned-local-public-qlib-layout",
                "price_adjustment": "raw", "last_bar_at": day, "data_as_of": day,
                "record_count": len(recs), "input_hash": hashlib.sha256(canonical(recs)).hexdigest(),
            }
            pred = service.predict(
                {"code": code, "input_contract": contract, "records": recs}, "B1",
                request_id=f"f4-p3-{day}-{code}", generated_at=day + "T15:05:00+08:00",
            )
            raw_b1[code] = pred["horizon_results"][0]["point_return"]
        mean = sum(raw_b1.values()) / len(raw_b1)
        variance = sum((v - mean) ** 2 for v in raw_b1.values()) / (len(raw_b1) - 1)
        sd = math.sqrt(variance)
        if sd <= 0 or not math.isfinite(sd):
            raise ValueError(f"invalid daily P3 dispersion {day}")
        picked = selected[day]
        daily_count[day] = {"eligible": len(active), "requested": len(picked), "aligned": 0}
        for code in sorted(picked):
            if code not in raw_b1 or (day, code) not in actual:
                raise ValueError(f"sample/universe mismatch {day} {code}")
            actual_z = actual[(day, code)]
            b1_z = (raw_b1[code] - mean) / sd
            out_rows.append({"date": day, "instrument": code, "actual_z": actual_z,
                             "qlib_prediction_z": model_pred[(day, code)], "lumo_b1_prediction_z": b1_z})
            daily_count[day]["aligned"] += 1

    def metric(key):
        ys = [r["actual_z"] for r in out_rows]
        ps = [r[key] for r in out_rows]
        err = [p-y for p,y in zip(ps,ys)]
        return {"n": len(ys), "mae_z": sum(abs(x) for x in err)/len(err),
                "rmse_z": math.sqrt(sum(x*x for x in err)/len(err)),
                "directional_accuracy": sum((p > 0) == (y > 0) for p,y in zip(ps,ys))/len(ys)}

    baseline = {"n": len(out_rows), "mae_z": sum(abs(r["actual_z"]) for r in out_rows)/len(out_rows),
                "rmse_z": math.sqrt(sum(r["actual_z"]**2 for r in out_rows)/len(out_rows)),
                "directional_accuracy": sum(r["actual_z"] > 0 for r in out_rows)/len(out_rows)}
    report = {"schema": "c6-f4-same-row-qlib-lumo-p3-v1", "status": "exploratory_not_acceptance",
              "dates": dates, "seed": q["seed"], "date_denominators": daily_count,
              "requested_rows": len(rows), "aligned_rows": len(out_rows),
              "qlib": metric("qlib_prediction_z"), "lumo_p3_b1": metric("lumo_b1_prediction_z"),
              "zero_score_baseline": baseline, "rows": out_rows,
              "label_space": "Qlib Alpha158 one-session label after cross-sectional z-score normalization",
              "notes": ["Same 2,200 code/date rows as Qlib run; P3 B1 was a retrospective replay using each row's Qlib OHLC history.",
                        "P3 B1 scores were cross-sectionally z-scored over the complete same-day CSI300 universe (sample standard deviation), then scored on the selected 100.",
                        "This is exploratory; source adjustment/PIT lineage, contemporaneous forecast capture and statistical uncertainty are unresolved."]}
    if OUT.exists():
        raise SystemExit(f"output exists; refusing overwrite: {OUT}")
    OUT.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print("SAME_ROW_COMPARE_OK", json.dumps({k: report[k] for k in ("requested_rows", "aligned_rows", "qlib", "lumo_p3_b1", "zero_score_baseline")}, sort_keys=True))


if __name__ == "__main__":
    main()
