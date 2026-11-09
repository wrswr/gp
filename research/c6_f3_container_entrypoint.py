"""Qlib-only synthetic smoke entrypoint used inside the future frozen image.

The fixture is generated and labeled synthetic; this is plumbing verification,
not market data, forecasting quality, or F4 evidence. Confirmation labels are
not part of this input schema and are never mounted into the fit process.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Mapping


SCHEMA = "lumo-c6-f3-synthetic-qlib-v1"
PROHIBITED_KEYS = {"weight", "order", "side", "action", "fill", "turnover", "pnl", "portfolio"}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _load_inputs(manifest_path: Path, rows_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if manifest_path.is_symlink() or rows_path.is_symlink():
        raise ValueError("INPUT_SYMLINK_REJECTED")
    manifest_bytes = manifest_path.read_bytes()
    rows_bytes = rows_path.read_bytes()
    manifest, rows = json.loads(manifest_bytes), json.loads(rows_bytes)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA:
        raise ValueError("SYNTHETIC_SCHEMA_MISMATCH")
    if manifest.get("dataset_kind") != "synthetic" or manifest.get("market_data") is not False:
        raise ValueError("NON_SYNTHETIC_INPUT_REJECTED")
    if manifest.get("rows_sha256") != _sha256(rows_bytes):
        raise ValueError("ROWS_HASH_MISMATCH")
    features = manifest.get("feature_ids")
    if not isinstance(features, list) or not features or len(features) != len(set(features)):
        raise ValueError("FEATURE_SCHEMA_INVALID")
    if not isinstance(rows, list) or not rows:
        raise ValueError("ROWS_INVALID")
    seen: set[tuple[str, str]] = set()
    by_split = {"train": 0, "validation": 0, "forecast": 0}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"code", "session", "split", "features", "label"}:
            raise ValueError("ROW_FIELDS_MISMATCH")
        key = (row["code"], row["session"])
        if not all(isinstance(item, str) and item for item in key) or key in seen:
            raise ValueError("ROW_KEY_INVALID_OR_DUPLICATED")
        seen.add(key)
        split = row["split"]
        if split not in by_split:
            raise ValueError("SPLIT_INVALID")
        by_split[split] += 1
        values = row["features"]
        if not isinstance(values, dict) or set(values) != set(features):
            raise ValueError("FEATURE_VALUES_INCOMPLETE")
        if any(isinstance(values[name], bool) or not isinstance(values[name], (int, float))
               or not math.isfinite(float(values[name])) for name in features):
            raise ValueError("FEATURE_VALUE_INVALID")
        if split == "forecast":
            if row["label"] is not None:
                raise ValueError("FORECAST_LABEL_PRESENT")
        elif isinstance(row["label"], bool) or not isinstance(row["label"], (int, float)) or not math.isfinite(float(row["label"])):
            raise ValueError("FIT_LABEL_INVALID")
    if not all(by_split.values()):
        raise ValueError("SPLIT_DENOMINATOR_EMPTY")
    if manifest.get("expected_denominator") != by_split:
        raise ValueError("SPLIT_DENOMINATOR_MISMATCH")
    split_sessions = {
        split: sorted({row["session"] for row in rows if row["split"] == split})
        for split in by_split
    }
    if not (max(split_sessions["train"]) < min(split_sessions["validation"])
            and max(split_sessions["validation"]) < min(split_sessions["forecast"])):
        raise ValueError("CHRONOLOGICAL_SPLIT_ORDER_INVALID")
    return manifest, rows


class _MemoryDataset:
    """Minimal DatasetH-compatible view backed by the synthetic rows only."""
    def __init__(self, rows: list[dict[str, Any]], features: list[str]):
        import pandas as pd
        self._pd = pd
        self.rows = rows
        self.features = features
        self.segments = {"train": "train", "valid": "validation", "test": "forecast"}

    def prepare(self, segment: str, col_set: Any = None, data_key: Any = None):
        pd = self._pd
        source_segment = {"train": "train", "valid": "validation", "test": "forecast"}.get(segment)
        if source_segment is None:
            raise ValueError("DATASET_SEGMENT_REJECTED")
        selected = [row for row in self.rows if row["split"] == source_segment]
        index = pd.MultiIndex.from_tuples([(row["session"], row["code"]) for row in selected],
                                          names=["datetime", "instrument"])
        feature_frame = pd.DataFrame([row["features"] for row in selected], index=index,
                                     columns=self.features, dtype="float64")
        feature_frame.columns = pd.MultiIndex.from_product([["feature"], self.features])
        if col_set == "feature":
            return feature_frame
        if col_set == ["feature", "label"]:
            labels = pd.DataFrame({("label", "target"): [row["label"] for row in selected]}, index=index)
            labels.columns = pd.MultiIndex.from_tuples([("label", "target")])
            return pd.concat([feature_frame, labels], axis=1)
        raise ValueError("DATASET_COLUMN_REQUEST_REJECTED")


def run(manifest_path: Path, rows_path: Path, execution_run_id: str,
        expected_manifest_sha256: str, expected_rows_sha256: str) -> dict[str, Any]:
    manifest_bytes = manifest_path.read_bytes()
    rows_bytes = rows_path.read_bytes()
    if _sha256(manifest_bytes) != expected_manifest_sha256 or _sha256(rows_bytes) != expected_rows_sha256:
        raise ValueError("APPROVED_EMBEDDED_FIXTURE_HASH_MISMATCH")
    manifest, rows = _load_inputs(manifest_path, rows_path)
    if not isinstance(execution_run_id, str) or not execution_run_id.isascii() or not execution_run_id.replace("-", "").replace("_", "").isalnum() or len(execution_run_id) < 8:
        raise ValueError("EXECUTION_RUN_ID_INVALID")
    if any(key in PROHIBITED_KEYS for key in manifest):
        raise ValueError("PROHIBITED_OUTPUT_SCOPE_KEY")

    # Imports are intentionally delayed until the signed container invocation.
    import qlib
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset.handler import DataHandlerLP
    from qlib.workflow import R

    version = getattr(qlib, "__version__", None)
    if not version:
        raise RuntimeError("QLIB_VERSION_UNVERIFIED")
    dataset = _MemoryDataset(rows, manifest["feature_ids"])
    model_cfg = manifest.get("model_config")
    if not isinstance(model_cfg, dict) or set(model_cfg) != {"num_boost_round", "num_leaves", "seed"}:
        raise ValueError("MODEL_CONFIG_INVALID")
    if (not isinstance(model_cfg["num_boost_round"], int) or not 1 <= model_cfg["num_boost_round"] <= 32
            or not isinstance(model_cfg["num_leaves"], int) or not 2 <= model_cfg["num_leaves"] <= 8
            or not isinstance(model_cfg["seed"], int)):
        raise ValueError("MODEL_BUDGET_INVALID")
    os.environ["OMP_NUM_THREADS"] = "2"
    os.environ["TZ"] = "UTC"
    os.environ["HOME"] = "/tmp/c6-home"
    Path(os.environ["HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    qlib.init(
        provider_uri="/tmp/c6-qlib-provider", region="cn",
        exp_manager={"class": "MLflowExpManager", "module_path": "qlib.workflow.expm",
                     "kwargs": {"uri": "file:/tmp/c6-mlruns",
                                "default_exp_name": f"c6-synthetic-{execution_run_id}"}},
    )
    model = LGBModel(
        # Qlib 0.9.7's LGBModel always creates lightgbm.early_stopping();
        # LightGBM 4.7.0 rejects None and requires a positive integer here.
        loss="mse", num_boost_round=model_cfg["num_boost_round"], early_stopping_rounds=5,
        num_leaves=model_cfg["num_leaves"], seed=model_cfg["seed"],
        deterministic=True, force_col_wise=True, num_threads=2, verbosity=-1,
    )
    with R.start(experiment_name=f"c6-synthetic-{execution_run_id}"):
        model.fit(dataset, verbose_eval=False)
        predictions = model.predict(dataset, segment="test")
    if len(predictions) != sum(r["split"] == "forecast" for r in rows):
        raise RuntimeError("PREDICTION_DENOMINATOR_MISMATCH")
    output_rows = [
        {"code": str(index[1]), "session": str(index[0]), "prediction": float(value)}
        for index, value in predictions.items()
    ]
    if len(output_rows) != manifest["expected_denominator"]["forecast"]:
        raise RuntimeError("PREDICTION_COUNT_MISMATCH")
    # Verify no output row contains any trading/portfolio artifact.
    if any(PROHIBITED_KEYS.intersection(row) for row in output_rows):
        raise RuntimeError("PROHIBITED_OUTPUT_ARTIFACT")
    prediction_bytes = _canonical(output_rows) + b"\n"
    receipt = {
        "schema": "lumo-c6-f3-synthetic-qlib-receipt-v1",
        "run_id": execution_run_id, "fixture_id": manifest["fixture_id"], "dataset_kind": "synthetic",
        "manifest_sha256": _sha256(manifest_bytes), "rows_sha256": _sha256(rows_bytes),
        "qlib_executed": True, "qlib_version": version,
        "prediction_count": len(output_rows),
        "predictions_sha256": _sha256(prediction_bytes),
        "forecast_effect": "not_confirmed",
        "portfolio_order_execution_artifacts": False,
    }
    return {"predictions": output_rows, "receipt": receipt}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 5:
        print("usage: container_entrypoint.py MANIFEST ROWS RUN_ID MANIFEST_SHA256 ROWS_SHA256",
              file=sys.stderr)
        return 64
    try:
        result = run(Path(args[0]), Path(args[1]), args[2], args[3], args[4])
    except Exception as exc:
        print(json.dumps({"status": "failed", "reason": type(exc).__name__ + ":" + str(exc)},
                         sort_keys=True), file=sys.stderr)
        return 1
    print("C6_F3_RESULT=" + _canonical(result).decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
