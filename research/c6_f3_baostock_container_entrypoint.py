"""Offline Qlib run over one pinned BaoStock sample; not a forecast evaluation."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import sys
from pathlib import Path
from typing import Any


MANIFEST_SCHEMA = "c6-f3-baostock-qlib-input-v1"
RECEIPT_SCHEMA = "c6-f3-baostock-qlib-run-receipt-v2"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_ROWS_BYTES = 8 * 1024 * 1024
MAX_COVERAGE_BYTES = 8 * 1024 * 1024
MAX_RECEIPT_BYTES = 64 * 1024
MAX_LINE_BYTES = 32 * 1024
CODE_RE = re.compile(r"^CN:(?:SSE|SZSE):[0-9]{6}$")
DATE_RE = re.compile(r"^2026-10-(?:0[8-9]|1[0-9]|2[0-9]|30)$")
FEATURE_IDS = ["close_return_1d", "intraday_range", "log_volume", "log_amount"]
DENOMINATOR = {"train": 1_000, "validation": 200, "forecast": 400}
OPEN_SESSIONS = ["2026-10-08", "2026-10-09", "2026-10-12", "2026-10-13",
                 "2026-10-14", "2026-10-15", "2026-10-16", "2026-10-19",
                 "2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23",
                 "2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29",
                 "2026-10-30"]
EXPECTED_INPUT_HASHES = {
    "manifest.json": "1efff5f5cba4f693dd86e1d47ffddcc25400355a7c29ab2befe115fb31584e09",
    "rows.jsonl": "23ba0e2b67612dcb07443fd2a53fdc66b1c81ec8eeaec6071161d71c1fb15e08",
    "coverage.jsonl": "bad85e196380474cb542e052bbabd2d4c2893fdc1005d4cd4de4d643b2f0be09",
    "preparation-receipt.json": "56739a8961b2d20949e2146c2422318b53342ee37f57a3072e7733bad1f6a913",
}
SOURCE_BUNDLE_HASHES = {
    "manifest.json": "ef345dcd3c543549bd81c1b42ad8b6d810090a6e31e4844ed2b3d008b2a56f59",
    "bars.jsonl": "ae505fa114027192e7a154f917092372cd83810879dcdf4ff84a791bb0f4ff73",
    "coverage.jsonl": "90d2163e9687062ff13ea878852c183784890a69bede27d6836c786765f2b1a2",
    "preparation-receipt.json": "0d024c4df1cd1e87a403769c32a35a7a7cbd332bee96a04167bc2602e761a63c",
}
PROHIBITED = {"order", "side", "action", "fill", "weight", "portfolio", "pnl", "turnover"}
QLIB_FIELDS = [*FEATURE_IDS, "label"]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _read_bounded(path: Path, maximum: int) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("INPUT_FILE_TYPE_OR_SIZE_INVALID")
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("INPUT_SIZE_LIMIT_EXCEEDED")
    return data


def _load(manifest_path: Path, rows_path: Path, coverage_path: Path,
          receipt_path: Path, run_id: str, expected_hashes: dict[str, str]
          ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    files = {
        "manifest.json": _read_bounded(manifest_path, MAX_MANIFEST_BYTES),
        "rows.jsonl": _read_bounded(rows_path, MAX_ROWS_BYTES),
        "coverage.jsonl": _read_bounded(coverage_path, MAX_COVERAGE_BYTES),
        "preparation-receipt.json": _read_bounded(receipt_path, MAX_RECEIPT_BYTES),
    }
    if (set(expected_hashes) != set(files)
            or expected_hashes != EXPECTED_INPUT_HASHES
            or any(_sha(files[name]) != expected_hashes[name] for name in files)):
        raise ValueError("APPROVED_INPUT_HASH_MISMATCH")
    manifest = json.loads(files["manifest.json"].decode("utf-8"))
    receipt = json.loads(files["preparation-receipt.json"].decode("utf-8"))
    if not isinstance(manifest, dict) or not isinstance(receipt, dict):
        raise ValueError("INPUT_METADATA_INVALID")
    if (manifest.get("schema") != MANIFEST_SCHEMA
            or manifest.get("profile_id") != "baostock-random100-2026-10-30-lineage2-exploratory-v1"
            or manifest.get("dataset_kind") != "exploratory_public_market"
            or manifest.get("forecast_only") is not True
            or manifest.get("trading_artifacts_allowed") is not False
            or manifest.get("source_bundle_hashes") != SOURCE_BUNDLE_HASHES
            or manifest.get("source_rights_status") != "not_independently_confirmed"
            or manifest.get("source_knowledge_time_status") != "not_provided"
            or manifest.get("source_pit_status") != "not_proven"
            or manifest.get("corporate_action_status") != "incomplete_adjustment_factors_only"
            or manifest.get("acceptance_status") != "not_accepted"
            or manifest.get("effect_status") != "not_confirmed"
            or manifest.get("expected_denominator") != DENOMINATOR
            or manifest.get("expected_total_rows") != 1_600
            or manifest.get("source_expected_rows") != 1_700
            or manifest.get("source_coverage_rows") != 1_700
            or manifest.get("excluded_rows") != 100
            or manifest.get("selected_security_count") != 100
            or manifest.get("selection_is_representative") is not False
            or manifest.get("selection", {}).get("method") != "sha256_ranked_date_snapshot_equity_sample_v1"
            or manifest.get("selection", {}).get("sample_date") != "2026-10-30"
            or manifest.get("selection", {}).get("seed") != "c6-internal-research-2026-10"
            or manifest.get("calendar_open_sessions") != OPEN_SESSIONS
            or manifest.get("feature_ids") != FEATURE_IDS
            or manifest.get("target_contract") != "next-session-unadjusted-close-return-v1"
            or manifest.get("target_horizon_sessions") != 1
            or not re.fullmatch(r"[0-9a-f]{64}", str(manifest.get("transform_script_sha256", "")))):
        raise ValueError("PINNED_PROFILE_SCOPE_OR_DENOMINATOR_MISMATCH")
    if (manifest.get("rows_sha256") != _sha(files["rows.jsonl"])
            or manifest.get("coverage_sha256") != _sha(files["coverage.jsonl"])
            or receipt.get("schema") != "c6-f3-baostock-qlib-preparation-receipt-v1"
            or receipt.get("preparation_status") != "prepared_for_exploratory_qlib_plumbing_only"
            or receipt.get("manifest_sha256") != _sha(files["manifest.json"])
            or receipt.get("rows_sha256") != _sha(files["rows.jsonl"])
            or receipt.get("coverage_sha256") != _sha(files["coverage.jsonl"])
            or receipt.get("acceptance_status") != "not_accepted"
            or receipt.get("effect_status") != "not_confirmed"):
        raise ValueError("INPUT_RECEIPT_OR_HASH_CHAIN_MISMATCH")
    try:
        expected_run_id = run_id
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}", expected_run_id):
            raise ValueError("RUN_ID_INVALID")
    except TypeError as exc:
        raise ValueError("RUN_ID_INVALID") from exc

    selected = set(manifest["selection"].get("selected_codes", []))
    if len(selected) != 100 or any(not re.fullmatch(r"(?:sh|sz)\.[0-9]{6}", str(x)) for x in selected):
        raise ValueError("SELECTED_SECURITY_DENOMINATOR_INVALID")
    alias_to_id = {f"{code.split('.')[0]}.{code.split('.')[1]}":
                   f"CN:{'SSE' if code.startswith('sh.') else 'SZSE'}:{code.split('.')[1]}"
                   for code in selected}
    selected_ids = set(alias_to_id.values())
    coverage: dict[tuple[str, str], dict[str, Any]] = {}
    for number, line in enumerate(files["coverage.jsonl"].splitlines(keepends=True), 1):
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            raise ValueError(f"COVERAGE_LINE_INVALID:{number}")
        row = json.loads(line.decode("utf-8"))
        code, session = row.get("code"), row.get("session")
        if (row.get("schema") != "c6-baostock-qlib-coverage-v1"
                or code not in selected_ids
                or not isinstance(session, str) or session not in OPEN_SESSIONS
                or row.get("rights_status") != "not_independently_confirmed"
                or row.get("pit_status") != "not_proven"
                or row.get("provider_membership_state") != "member"
                or row.get("acceptance_status") != "not_accepted"
                or row.get("effect_status") != "not_confirmed"
                or row.get("trading_artifacts_allowed") is not False):
            raise ValueError(f"COVERAGE_ROW_CONTRACT_INVALID:{number}")
        key = (code, session)
        if key in coverage:
            raise ValueError("COVERAGE_KEY_DUPLICATED")
        coverage[key] = row
        if len(coverage) > 1_700:
            raise ValueError("COVERAGE_DENOMINATOR_EXCEEDED")
    expected_coverage_keys = {(code, session) for code in selected_ids for session in OPEN_SESSIONS}
    if len(coverage) != 1_700 or set(coverage) != expected_coverage_keys:
        raise ValueError("COVERAGE_DENOMINATOR_MISMATCH")
    session_order = {session: index for index, session in enumerate(OPEN_SESSIONS)}
    expected_by_index = {**{i: ("train", "model_input") for i in range(10)},
                         10: ("excluded", "excluded_label_embargo"),
                         11: ("validation", "model_input"), 12: ("validation", "model_input"),
                         13: ("forecast", "model_input"), 14: ("forecast", "model_input"),
                         15: ("forecast", "model_input"), 16: ("forecast", "model_input")}
    for (code, session), row in coverage.items():
        expected_split, expected_disposition = expected_by_index[session_order[session]]
        if row.get("split") != expected_split or row.get("disposition") != expected_disposition:
            raise ValueError("COVERAGE_SPLIT_OR_EMBARGO_CONTRACT_MISMATCH")
        next_session = OPEN_SESSIONS[session_order[session] + 1] if session_order[session] + 1 < len(OPEN_SESSIONS) else None
        if row.get("target_at") != (next_session if expected_split != "forecast" else None):
            raise ValueError("COVERAGE_TARGET_DATE_CONTRACT_MISMATCH")

    rows: list[dict[str, Any]] = []
    counts = {"train": 0, "validation": 0, "forecast": 0}
    seen: set[tuple[str, str]] = set()
    dates = {key: set() for key in counts}
    for number, line in enumerate(files["rows.jsonl"].splitlines(keepends=True), 1):
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            raise ValueError(f"MODEL_ROW_LINE_INVALID:{number}")
        row = json.loads(line.decode("utf-8"))
        if not isinstance(row, dict) or set(row) != {"code", "session", "split", "features", "label"}:
            raise ValueError(f"MODEL_ROW_FIELDS_INVALID:{number}")
        code, session, split = row["code"], row["session"], row["split"]
        key = (code, session)
        if (not isinstance(code, str) or not CODE_RE.fullmatch(code)
                or not isinstance(session, str) or not DATE_RE.fullmatch(session)
                or split not in counts or key in seen):
            raise ValueError(f"MODEL_ROW_KEY_OR_SPLIT_INVALID:{number}")
        if any(str(k).lower() in PROHIBITED for k in row):
            raise ValueError(f"PROHIBITED_MODEL_ROW_KEY:{number}")
        features = row["features"]
        if not isinstance(features, dict) or set(features) != set(FEATURE_IDS):
            raise ValueError(f"FEATURE_SCHEMA_INVALID:{number}")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v))
               for v in features.values()):
            raise ValueError(f"FEATURE_VALUE_INVALID:{number}")
        label = row["label"]
        if split == "forecast":
            if label is not None:
                raise ValueError("FORECAST_LABEL_PRESENT")
        elif isinstance(label, bool) or not isinstance(label, (int, float)) or not math.isfinite(float(label)):
            raise ValueError("FIT_LABEL_INVALID")
        linked = coverage.pop(key, None)
        if (linked is None or linked.get("split") != split
                or linked.get("disposition") != "model_input"):
            raise ValueError(f"MODEL_ROW_COVERAGE_LINK_MISMATCH:{number}")
        seen.add(key)
        counts[split] += 1
        dates[split].add(session)
        rows.append(row)
        if len(rows) > 1_600:
            raise ValueError("MODEL_ROW_DENOMINATOR_EXCEEDED")
    if counts != DENOMINATOR or len(rows) != 1_600:
        raise ValueError("MODEL_ROW_DENOMINATOR_MISMATCH")
    if len(coverage) != 100 or any(row.get("disposition") != "excluded_label_embargo"
                                   for row in coverage.values()):
        raise ValueError("EMBARGO_DENOMINATOR_MISMATCH")
    if not (max(dates["train"]) < min(dates["validation"])
            and max(dates["validation"]) < min(dates["forecast"])):
        raise ValueError("CHRONOLOGICAL_SPLIT_ORDER_INVALID")
    return manifest, rows


def _qlib_instrument(code: str) -> str:
    match = re.fullmatch(r"CN:(SSE|SZSE):([0-9]{6})", code)
    if match is None:
        raise ValueError("QLIB_INSTRUMENT_CODE_INVALID")
    market = "SH" if match.group(1) == "SSE" else "SZ"
    return market + match.group(2)


def _source_instrument(symbol: str) -> str:
    match = re.fullmatch(r"(SH|SZ)([0-9]{6})", symbol)
    if match is None:
        raise ValueError("QLIB_OUTPUT_INSTRUMENT_INVALID")
    exchange = "SSE" if match.group(1) == "SH" else "SZSE"
    return f"CN:{exchange}:{match.group(2)}"


def _write_qlib_provider(rows: list[dict[str, Any]], sessions: list[str],
                         provider_root: Path) -> dict[str, Any]:
    if (not sessions or sessions != sorted(set(sessions))
            or any(not isinstance(session, str) or not DATE_RE.fullmatch(session)
                   for session in sessions)):
        raise ValueError("QLIB_CALENDAR_INVALID")
    if provider_root.exists() or provider_root.is_symlink():
        raise ValueError("QLIB_PROVIDER_PATH_ALREADY_EXISTS")
    provider_root.mkdir(mode=0o700, parents=True, exist_ok=False)
    calendar_dir = provider_root / "calendars"
    instrument_dir = provider_root / "instruments"
    features_dir = provider_root / "features"
    calendar_dir.mkdir(mode=0o700)
    instrument_dir.mkdir(mode=0o700)
    features_dir.mkdir(mode=0o700)
    (calendar_dir / "day.txt").write_text("".join(f"{session}\n" for session in sessions),
                                           encoding="ascii", newline="\n")

    by_instrument: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        code, session = row["code"], row["session"]
        symbol = _qlib_instrument(code)
        if session not in sessions or session in by_instrument.setdefault(symbol, {}):
            raise ValueError("QLIB_PROVIDER_ROW_KEY_INVALID")
        if set(row["features"]) != set(FEATURE_IDS):
            raise ValueError("QLIB_PROVIDER_FEATURE_SCHEMA_INVALID")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(float(value)) for value in row["features"].values()):
            raise ValueError("QLIB_PROVIDER_FEATURE_VALUE_INVALID")
        label = row["label"]
        if (label is not None and (isinstance(label, bool)
                                   or not isinstance(label, (int, float))
                                   or not math.isfinite(float(label)))):
            raise ValueError("QLIB_PROVIDER_LABEL_INVALID")
        by_instrument[symbol][session] = row
    if not by_instrument:
        raise ValueError("QLIB_PROVIDER_ROWS_EMPTY")

    catalog = []
    for symbol in sorted(by_instrument):
        catalog.append(f"{symbol}\t{sessions[0]}\t{sessions[-1]}\n")
        instrument_features = features_dir / symbol.lower()
        instrument_features.mkdir(mode=0o700)
        indexed_rows = by_instrument[symbol]
        for field in QLIB_FIELDS:
            values = []
            for session in sessions:
                row = indexed_rows.get(session)
                if row is None:
                    value = math.nan
                elif field == "label":
                    value = math.nan if row["label"] is None else float(row["label"])
                else:
                    value = float(row["features"][field])
                values.append(struct.pack("<f", value))
            # Qlib's FileFeatureStorage stores a float32 start index followed by float32 values.
            payload = struct.pack("<f", 0.0) + b"".join(values)
            (instrument_features / f"{field}.day.bin").write_bytes(payload)
    (instrument_dir / "all.txt").write_text("".join(catalog), encoding="ascii", newline="\n")
    lattice_rows = len(by_instrument) * len(sessions)
    return {
        "format": "qlib-file-provider-day-v1",
        "calendar_sessions": len(sessions),
        "instrument_count": len(by_instrument),
        "calendar_lattice_rows": lattice_rows,
        "source_model_rows": len(rows),
        "feature_cells": lattice_rows * len(FEATURE_IDS),
        "label_cells": lattice_rows,
        "features": FEATURE_IDS,
    }


def _verify_qlib_provider(rows: list[dict[str, Any]], sessions: list[str],
                          provider_summary: dict[str, Any]) -> dict[str, Any]:
    import pandas as pd
    from qlib.data import D

    calendar = [pd.Timestamp(value).strftime("%Y-%m-%d")
                for value in D.calendar(start_time=sessions[0], end_time=sessions[-1], freq="day")]
    if calendar != sessions:
        raise RuntimeError("QLIB_NATIVE_CALENDAR_READBACK_MISMATCH")
    symbols = sorted({_qlib_instrument(row["code"]) for row in rows})
    catalog = D.list_instruments(D.instruments("all"), start_time=sessions[0],
                                 end_time=sessions[-1], freq="day", as_list=True)
    catalog_symbols = set(catalog.keys()) if isinstance(catalog, dict) else set(catalog)
    if catalog_symbols != set(symbols):
        raise RuntimeError("QLIB_NATIVE_INSTRUMENT_CATALOG_MISMATCH")
    expressions = [f"${field}" for field in QLIB_FIELDS]
    frame = D.features(symbols, expressions, start_time=sessions[0], end_time=sessions[-1],
                       freq="day", disk_cache=0)
    if (not isinstance(frame, pd.DataFrame)
            or set(frame.index.names) != {"instrument", "datetime"}
            or list(frame.columns) != expressions):
        raise RuntimeError("QLIB_NATIVE_FEATURE_FRAME_SCHEMA_MISMATCH")
    frame.index = frame.index.set_names(["instrument", "datetime"])
    frame = frame.reorder_levels(["datetime", "instrument"]).sort_index()
    expected_index = pd.MultiIndex.from_tuples(
        [(pd.Timestamp(session), symbol) for session in sessions for symbol in symbols],
        names=["datetime", "instrument"],
    )
    frame = frame.reindex(expected_index)
    if len(frame) != provider_summary["calendar_lattice_rows"]:
        raise RuntimeError("QLIB_NATIVE_FEATURE_LATTICE_MISMATCH")
    source = {(pd.Timestamp(row["session"]), _qlib_instrument(row["code"])): row for row in rows}
    for key, actual_row in frame.iterrows():
        source_row = source.get(key)
        for field in FEATURE_IDS:
            expected = None if source_row is None else float(source_row["features"][field])
            actual = float(actual_row[f"${field}"])
            if expected is None:
                if not math.isnan(actual):
                    raise RuntimeError("QLIB_NATIVE_MISSING_FEATURE_NOT_NULL")
            elif not math.isfinite(actual) or not math.isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-6):
                raise RuntimeError("QLIB_NATIVE_FEATURE_VALUE_MISMATCH")
        expected_label = None if source_row is None or source_row["label"] is None else float(source_row["label"])
        actual_label = float(actual_row["$label"])
        if expected_label is None:
            if not math.isnan(actual_label):
                raise RuntimeError("QLIB_NATIVE_MISSING_LABEL_NOT_NULL")
        elif not math.isfinite(actual_label) or not math.isclose(actual_label, expected_label,
                                                                 rel_tol=1e-6, abs_tol=1e-6):
            raise RuntimeError("QLIB_NATIVE_LABEL_VALUE_MISMATCH")
    return {**provider_summary, "readback_verified": True}


class _MarketDataset:
    def __init__(self, rows: list[dict[str, Any]]):
        import pandas as pd
        self.pd = pd
        self.rows = rows
        self.segments = ["train", "valid", "test"]
        self.symbols = sorted({_qlib_instrument(row["code"]) for row in rows})

    def prepare(self, segment: str, col_set: Any = None, data_key: Any = None):
        pd = self.pd
        from qlib.data import D
        source_split = {"train": "train", "valid": "validation", "test": "forecast"}.get(segment)
        if source_split is None:
            raise ValueError("DATASET_SEGMENT_REJECTED")
        selected = [row for row in self.rows if row["split"] == source_split]
        fields = [f"${field}" for field in QLIB_FIELDS]
        native = D.features(self.symbols, fields,
                            start_time=min(row["session"] for row in selected),
                            end_time=max(row["session"] for row in selected),
                            freq="day", disk_cache=0)
        if (not isinstance(native, pd.DataFrame)
                or set(native.index.names) != {"instrument", "datetime"}
                or list(native.columns) != fields):
            raise RuntimeError("QLIB_DATASET_READ_SCHEMA_MISMATCH")
        native.index = native.index.set_names(["instrument", "datetime"])
        native = native.reorder_levels(["datetime", "instrument"]).sort_index()
        index = pd.MultiIndex.from_tuples(
            [(pd.Timestamp(row["session"]), _qlib_instrument(row["code"])) for row in selected],
            names=["datetime", "instrument"],
        )
        native = native.reindex(index)
        feature_fields = [f"${field}" for field in FEATURE_IDS]
        features = native.loc[:, feature_fields].copy()
        if features.isna().any().any():
            raise RuntimeError("QLIB_DATASET_FEATURES_MISSING")
        features.columns = pd.MultiIndex.from_product([["feature"], FEATURE_IDS])
        if col_set == "feature":
            return features
        if col_set == ["feature", "label"]:
            label_values = native["$label"]
            if source_split != "forecast" and label_values.isna().any():
                raise RuntimeError("QLIB_DATASET_LABELS_MISSING")
            labels = pd.DataFrame({("label", "target"): label_values.to_numpy(dtype="float64")}, index=index)
            labels.columns = pd.MultiIndex.from_tuples([("label", "target")])
            return pd.concat([features, labels], axis=1)
        raise ValueError("DATASET_COLUMN_REQUEST_REJECTED")


def run(manifest_path: Path, rows_path: Path, coverage_path: Path, receipt_path: Path,
        run_id: str, expected_hashes: dict[str, str]) -> dict[str, Any]:
    manifest, rows = _load(manifest_path, rows_path, coverage_path, receipt_path,
                           run_id, expected_hashes)
    import qlib
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.workflow import R
    version = getattr(qlib, "__version__", None)
    if version != "0.9.7":
        raise RuntimeError("QLIB_VERSION_MISMATCH")
    os.environ.update({"OMP_NUM_THREADS": "2", "TZ": "UTC", "HOME": "/tmp/c6-home"})
    Path(os.environ["HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    provider_root = Path("/tmp/c6-qlib-provider")
    provider_summary = _write_qlib_provider(rows, manifest["calendar_open_sessions"], provider_root)
    qlib.init(provider_uri=str(provider_root), region="cn",
              exp_manager={"class": "MLflowExpManager", "module_path": "qlib.workflow.expm",
                           "kwargs": {"uri": "file:/tmp/c6-mlruns",
                                      "default_exp_name": f"c6-baostock-{run_id}"}})
    provider_summary = _verify_qlib_provider(rows, manifest["calendar_open_sessions"], provider_summary)
    model = LGBModel(loss="mse", num_boost_round=16, early_stopping_rounds=5,
                     num_leaves=8, seed=41, deterministic=True,
                     force_col_wise=True, num_threads=2, verbosity=-1)
    dataset = _MarketDataset(rows)
    with R.start(experiment_name=f"c6-baostock-{run_id}"):
        model.fit(dataset, verbose_eval=False)
        predictions = model.predict(dataset, segment="test")
    forecast_rows = []
    for (session, code), value in predictions.items():
        number = float(value)
        if not math.isfinite(number):
            raise RuntimeError("NONFINITE_FORECAST_OUTPUT")
        session_date = session.strftime("%Y-%m-%d") if hasattr(session, "strftime") else str(session)
        if not DATE_RE.fullmatch(session_date):
            raise RuntimeError("QLIB_OUTPUT_SESSION_INVALID")
        forecast_rows.append({"code": _source_instrument(str(code)),
                              "session": session_date, "prediction": number})
    forecast_rows.sort(key=lambda row: (row["session"], row["code"]))
    if len(forecast_rows) != DENOMINATOR["forecast"]:
        raise RuntimeError("FORECAST_PREDICTION_DENOMINATOR_MISMATCH")
    return {
        "schema": RECEIPT_SCHEMA, "run_id": run_id,
        "profile_id": manifest["profile_id"], "dataset_kind": "exploratory_public_market",
        "input_hashes": expected_hashes, "qlib_executed": True, "qlib_version": version,
        "qlib_native_provider": provider_summary,
        "forecast_count": len(forecast_rows), "predictions": forecast_rows,
        "source_rights_status": "not_independently_confirmed", "pit_status": "not_proven",
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
        "trading_artifacts_allowed": False,
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 9:
        print("usage: baostock_entrypoint.py MANIFEST ROWS COVERAGE RECEIPT RUN_ID "
              "MANIFEST_SHA ROWS_SHA COVERAGE_SHA RECEIPT_SHA", file=sys.stderr)
        return 64
    names = ("manifest.json", "rows.jsonl", "coverage.jsonl", "preparation-receipt.json")
    try:
        if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in args[5:9]):
            raise ValueError("EXPECTED_INPUT_SHA256_INVALID")
        result = run(Path(args[0]), Path(args[1]), Path(args[2]), Path(args[3]), args[4],
                     dict(zip(names, args[5:9])))
    except Exception as exc:
        print(json.dumps({"status": "failed", "reason": type(exc).__name__ + ":" + str(exc)},
                         sort_keys=True), file=sys.stderr)
        return 1
    print("C6_F3_BAOSTOCK_RESULT=" + _canonical(result).decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
