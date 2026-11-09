"""Score the preregistered four-stock partial-history pilot.

This intentionally cannot produce a confirmatory/release pass: it reuses the
parent protocol's minimum sample gates, which the incomplete download cannot
meet. It writes only into runtime/research/intraday_partial_pilot_20261021.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime/research/intraday_partial_pilot_20261021"
SOURCE = ROOT / "runtime/research/intraday_history_extension_20261021"
sys.path.insert(0, str(ROOT))
from scripts import run_intraday_regime_transfer_20261021 as runner  # noqa: E402


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def main() -> int:
    prereg_path = OUT / "preregistration.json"
    frozen_path = OUT / "preregistration_frozen.json"
    registration = json.loads(prereg_path.read_text(encoding="utf-8"))
    prereg_sha = sha(prereg_path)
    if registration.get("scored") is not False or sha(frozen_path) != prereg_sha:
        raise RuntimeError("Pilot preregistration is not frozen or already scored")

    parent_manifest_path = SOURCE / "download_manifest.json"
    parent_manifest = json.loads(parent_manifest_path.read_text(encoding="utf-8"))
    codes = registration["selection_and_scope"]["codes"]
    if len(codes) != 4:
        raise RuntimeError("The frozen partial pilot must contain exactly the four registered codes")
    results = {}
    for code in codes:
        source_row = parent_manifest["results"].get(code)
        if not source_row or source_row.get("status") != "ok":
            raise RuntimeError(f"Missing successful source-manifest row for {code}")
        filename = code.replace(".", "_") + ".csv.gz"
        raw_path = OUT / "bars" / filename
        registered = registration["source"]["bar_files"][code]
        if sha(raw_path) != registered["sha256"] or sha(SOURCE / "bars" / filename) != registered["sha256"]:
            raise RuntimeError(f"Raw bar hash mismatch for {code}")
        if int(source_row["rows"]) != int(registered["rows"]):
            raise RuntimeError(f"Raw bar row-count mismatch for {code}")
        results[code] = source_row

    pilot_manifest = {
        "study_id": registration["study_id"],
        "provider": "BaoStock",
        "source_endpoint": "query_history_k_data_plus",
        "frequency": "5",
        "adjustflag": "3",
        "workers": 1,
        "live_quotes_used": False,
        "parent_download_manifest_sha256": sha(parent_manifest_path),
        "registered_codes": codes,
        "results": results,
    }
    (OUT / "download_manifest.json").write_text(
        json.dumps(pilot_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    universe = json.loads((SOURCE / "universe.json").read_text(encoding="utf-8"))
    code_set = set(codes)
    pilot_universe = [row for row in universe if row["code"] in code_set]
    if {row["code"] for row in pilot_universe} != code_set:
        raise RuntimeError("Frozen code list does not match the parent universe")
    (OUT / "universe.json").write_text(
        json.dumps(pilot_universe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    production_path = ROOT / "runtime/models/intraday/mainboard_v2.json"
    production_sha_before = sha(production_path)
    runner.OUT = OUT
    runner.SEED = int(registration["sampling_seed"])
    runner.CAPS = registration["sample_caps_per_stock_per_split"]
    runner.HORIZONS = (5,)
    runner.ALPHAS = tuple(registration["alpha_grid"])
    arrays = runner.prepare_dataset(registration, pilot_manifest, pilot_universe)
    feature_manifest_path = OUT / "feature_manifest.json"

    # A_2020_H2 has no training observations because the registered source files
    # begin in 2020. The shared scorer expects arrays even for a missing split;
    # supply correctly shaped empty arrays so it records the fold as
    # insufficient_rows and continues to later, pre-registered folds.
    missing_train = "A_2020_H2_train"
    arrays.setdefault(missing_train + "_x", runner.np.empty((0, len(runner.FEATURES)), dtype=runner.np.float32))
    arrays.setdefault(missing_train + "_y", runner.np.empty((0, len(runner.HORIZONS)), dtype=runner.np.float32))
    arrays.setdefault(missing_train + "_day", runner.np.empty((0,), dtype=str))
    arrays.setdefault(missing_train + "_code", runner.np.empty((0,), dtype=str))
    arrays.setdefault(missing_train + "_holdout", runner.np.empty((0,), dtype=bool))
    arrays.setdefault(missing_train + "_cross_lunch", runner.np.empty((0, len(runner.HORIZONS)), dtype=bool))

    result = runner.score(arrays, registration)
    production_sha_after = sha(production_path)
    if production_sha_before != production_sha_after or result["production_model_changed"]:
        raise RuntimeError("Production artifact changed during the research-only pilot")

    result.update({
        "study_id": registration["study_id"],
        "status": "inconclusive_partial_sample_not_for_release",
        "preregistration_sha256_at_scoring": prereg_sha,
        "preregistration_frozen_copy_sha256": sha(frozen_path),
        "source_manifest_sha256": sha(parent_manifest_path),
        "pilot_manifest_sha256": sha(OUT / "download_manifest.json"),
        "feature_manifest_sha256": sha(feature_manifest_path),
        "scoring_script_sha256": sha(Path(__file__)),
        "runner_sha256": sha(ROOT / "scripts/run_intraday_regime_transfer_20261021.py"),
        "feature_builder_sha256": sha(ROOT / "analysis/intraday_calibrated_model.py"),
        "production_model_sha256_before": production_sha_before,
        "production_model_sha256_after": production_sha_after,
        "production_model_changed": False,
        "partial_sample_decision": {
            "confirmatory_or_release_pass": False,
            "reason": "Only four Shanghai stocks are present, fold A has no registered training-period bars because the provider data begins in 2020, and the inherited minimum adequacy gates require at least 100 stocks with both exchanges represented in every test fold.",
            "per_fold_adequacy": result.get("primary_decision", {}).get("sample_adequacy_by_fold", {}),
        },
        "run_finished_at": dt.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
    })
    result["primary_decision"]["pass"] = False
    result["primary_decision"]["interpretation"] = (
        "Partial-sample diagnostic only; inherited adequacy gates fail, so this cannot validate the model or authorize release."
    )
    result["scope_deviations"] = registration["selection_and_scope"]
    result["historical_start_actual"] = "2020-01-02"
    result["historical_end_actual"] = "2023-12-29"
    (OUT / "results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        "study_id": result["study_id"],
        "status": result["status"],
        "n_codes": len(codes),
        "folds": {
            name: {
                "status": fold.get("horizons", {}).get("5", {}).get("status"),
                "n_test": fold.get("horizons", {}).get("5", {}).get("n_test"),
                "candidate_brier": fold.get("horizons", {}).get("5", {}).get("candidate", {}).get("brier"),
                "baseline_brier": fold.get("horizons", {}).get("5", {}).get("frequency_prior", {}).get("brier"),
                "improvement_pct": fold.get("horizons", {}).get("5", {}).get("brier_improvement_relative_pct"),
            } for name, fold in result["folds"].items()
        },
        "overall": result.get("horizon_summaries", {}).get("5", {}),
        "decision": result["partial_sample_decision"],
        "production_model_changed": False,
        "output": str(OUT),
    }, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
