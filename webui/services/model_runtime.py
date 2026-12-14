"""Framework-neutral Kronos model loading and prediction helpers."""

from __future__ import annotations

import shutil
import os
import hmac
import math
import re
from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any, Callable, Mapping


@dataclass
class ModelRuntimeContext:
    model_available: Callable[[], bool]
    get_predictor: Callable[[], Any]
    set_loaded_model: Callable[[Any, Any, Any], None]
    available_models: dict[str, dict[str, Any]]
    user_root: Path
    kronos_cls: Any
    tokenizer_cls: Any
    predictor_cls: Any
    pandas: Any
    load_data_file: Callable[[str], tuple[Any, str | None]]
    create_prediction_chart: Callable[..., str]
    save_prediction_results: Callable[..., str | None]
    set_loaded_model_descriptor: Callable[[dict[str, Any] | None], None] | None = None
    get_loaded_model_descriptor: Callable[[], Mapping[str, Any] | None] | None = None


def _model_cache_name(model_id: str) -> str:
    return str(model_id or "").rsplit("/", 1)[-1]


def _artifact_tree_sha256(root: Path) -> str:
    """Hash model payload files, excluding downloader cache metadata, in bounded memory."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("model_artifact_directory_missing")
    files = sorted(
        (path for path in root.rglob("*")
         if path.is_file() and ".cache" not in path.relative_to(root).parts),
        key=lambda path: path.relative_to(root).as_posix(),
    )
    if not files:
        raise ValueError("model_artifact_empty")
    digest = hashlib.sha256()
    for path in files:
        if path.is_symlink():
            raise ValueError("model_artifact_symlink_not_allowed")
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        file_digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                file_digest.update(chunk)
        digest.update(file_digest.digest())
    return digest.hexdigest()


def _c6_artifact_path(env_name: str, default_path: Path) -> Path:
    configured = os.environ.get(env_name, "").strip()
    return Path(configured).expanduser().resolve() if configured else Path(default_path).resolve()


def _verify_c6_artifact(path: Path, expected_sha256: str, label: str) -> str:
    if not path.is_dir() or not (path / "config.json").is_file():
        raise ValueError(f"c6_{label}_artifact_missing")
    actual = _artifact_tree_sha256(path)
    expected = str(expected_sha256 or "").strip().lower()
    if len(expected) != 64 or not hmac.compare_digest(actual, expected):
        raise ValueError(f"c6_{label}_artifact_hash_mismatch")
    return actual


def load_c6_pinned_model_payload(
    data: dict[str, Any], context: ModelRuntimeContext
) -> tuple[dict[str, Any], int]:
    """Load C6's frozen Kronos-mini pair from verified local files only.

    Unlike the general interactive loader this never falls back to ModelScope or
    another network downloader. A missing or changed artifact fails closed.
    """
    if (not isinstance(data, dict) or data.get("model_key") != "kronos-mini"
            or data.get("device", "cpu") != "cpu"):
        return {"success": False, "error": "c6_model_request_invalid",
                "daily_archive_ready": False}, 422
    model_config = context.available_models.get("kronos-mini")
    local = model_config.get("local_artifacts") if isinstance(model_config, dict) else None
    if not isinstance(local, dict):
        return {"success": False, "error": "c6_kronos_local_artifact_not_configured",
                "daily_archive_ready": False}, 503
    model_env = str(local.get("model_path_env") or "")
    tokenizer_env = str(local.get("tokenizer_path_env") or "")
    if not model_env or not tokenizer_env:
        return {"success": False, "error": "c6_kronos_local_artifact_not_configured",
                "daily_archive_ready": False}, 503
    model_revision = str(local.get("model_revision") or "").strip().lower()
    tokenizer_revision = str(local.get("tokenizer_revision") or "").strip().lower()
    if (not re.fullmatch(r"[0-9a-f]{40}", model_revision)
            or not re.fullmatch(r"[0-9a-f]{40}", tokenizer_revision)):
        return {"success": False, "error": "c6_model_revision_unpinned",
                "daily_archive_ready": False}, 503
    model_path = _c6_artifact_path(
        model_env, context.user_root / "models" / "c6-pinned" / "Kronos-mini"
    )
    tokenizer_path = _c6_artifact_path(
        tokenizer_env, context.user_root / "models" / "c6-pinned" / "Kronos-Tokenizer-2k"
    )
    if not model_path.is_dir() or not tokenizer_path.is_dir():
        return {"success": False, "error": "c6_kronos_local_artifact_not_configured",
                "daily_archive_ready": False}, 503
    if (not context.model_available()
            or any(value is None for value in (context.kronos_cls, context.tokenizer_cls, context.predictor_cls))):
        return {"success": False, "error": "c6_model_runtime_unavailable",
                "daily_archive_ready": False}, 503
    if not callable(getattr(context, "set_loaded_model_descriptor", None)):
        return {"success": False, "error": "c6_model_identity_store_unavailable",
                "daily_archive_ready": False}, 503
    try:
        # Verify the pair before either deserializer is called.
        model_hash = _verify_c6_artifact(
            model_path, local.get("model_tree_sha256"), "model"
        )
        tokenizer_hash = _verify_c6_artifact(
            tokenizer_path, local.get("tokenizer_tree_sha256"), "tokenizer"
        )
        tokenizer = context.tokenizer_cls.from_pretrained(
            str(tokenizer_path), local_files_only=True
        )
        model = context.kronos_cls.from_pretrained(
            str(model_path), local_files_only=True
        )
        predictor = context.predictor_cls(
            model, tokenizer, device="cpu", max_context=int(model_config["context_length"])
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        reason = str(exc)
        known_reasons = {
            "c6_model_artifact_missing", "c6_tokenizer_artifact_missing",
            "c6_model_artifact_hash_mismatch", "c6_tokenizer_artifact_hash_mismatch",
            "model_artifact_directory_missing", "model_artifact_empty",
            "model_artifact_symlink_not_allowed",
        }
        error = reason if reason in known_reasons else "c6_local_model_load_failed"
        return {"success": False, "error": error, "daily_archive_ready": False}, 503
    descriptor = {
        "model_id": str(local.get("model_id") or "NeoQuasar/Kronos-mini"),
        "model_version": model_revision, "version": model_revision,
        "artifact_source": "local_hash_pinned",
        "tokenizer_id": str(local.get("tokenizer_id") or "NeoQuasar/Kronos-Tokenizer-2k"),
        "tokenizer_version": tokenizer_revision,
        "weights_sha256": model_hash, "tokenizer_sha256": tokenizer_hash,
        "device": "cpu", "context_length": int(model_config["context_length"]),
    }
    context.set_loaded_model(tokenizer, model, predictor)
    context.set_loaded_model_descriptor(descriptor)
    return {
        "success": True, "message": "C6 Kronos-mini loaded from verified local artifacts",
        "daily_archive_ready": True, "effect_status": "not_confirmed",
        "model_info": {
            "name": model_config.get("name", "Kronos-mini"),
            "context_length": descriptor["context_length"],
            "artifact_source": descriptor["artifact_source"],
            "artifact_sha256": model_hash, "tokenizer_sha256": tokenizer_hash,
            "model_version": model_revision, "tokenizer_version": tokenizer_revision,
        },
    }, 200


def _resolve_device(requested_device: Any) -> str:
    device = str(requested_device or "cpu").strip().lower()
    if device != "auto":
        return device

    try:
        import torch

        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
        if torch.cuda.is_available():
            return "cuda:0"
    except Exception:
        pass
    return "cpu"


def loaded_model_info(predictor: Any) -> dict[str, str]:
    model = getattr(predictor, "model", None)
    name = model.__class__.__name__ if model is not None else predictor.__class__.__name__
    device = str(getattr(predictor, "device", "") or "")
    if not device and model is not None:
        try:
            parameters = model.parameters()
            device = str(next(parameters).device)
        except Exception:
            device = "unknown"
    return {"name": name, "device": device or "unknown"}


def run_kronos_daily_bars(
    records: list[dict[str, Any]],
    target_dates: list[str],
    *,
    predictor: Any,
    pandas: Any,
    model_ref: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run exactly three daily Kronos steps from already-admitted server rows."""
    if predictor is None or not callable(getattr(predictor, "predict", None)):
        raise ValueError("kronos_model_not_loaded")
    if not isinstance(model_ref, Mapping):
        raise ValueError("kronos_model_identity_unavailable")
    descriptor = dict(model_ref)
    if not descriptor.get("weights_sha256") or not descriptor.get("tokenizer_sha256"):
        raise ValueError("kronos_model_identity_unavailable")
    if not isinstance(records, list) or len(records) < 21:
        raise ValueError("kronos_daily_input_too_short")
    if not isinstance(target_dates, list) or len(target_dates) != 3:
        raise ValueError("three_horizon_target_dates_required")
    try:
        frame = pandas.DataFrame(records)
        frame["timestamps"] = pandas.to_datetime(frame["date"], errors="raise")
        columns = ["open", "high", "low", "close"]
        volume_is_complete = "volume" in frame.columns and frame["volume"].notna().all()
        if volume_is_complete:
            volume_values = [float(value) for value in frame["volume"].tolist()]
            volume_is_complete = all(math.isfinite(value) and value >= 0 for value in volume_values)
        if volume_is_complete:
            columns.append("volume")
        available_features = ["open", "high", "low", "close"]
        if volume_is_complete:
            available_features.append("volume")
        amount_is_complete = "amount" in frame.columns and frame["amount"].notna().all()
        if amount_is_complete:
            amount_values = [float(value) for value in frame["amount"].tolist()]
            amount_is_complete = all(math.isfinite(value) and value >= 0 for value in amount_values)
        if amount_is_complete:
            available_features.append("amount")
        context_length = int(descriptor.get("context_length") or 512)
        if context_length < 21:
            raise ValueError("model context too short")
        x_frame = frame[columns].tail(min(len(frame), context_length))
        x_timestamp = frame["timestamps"].tail(len(x_frame)).reset_index(drop=True)
        y_timestamp = pandas.Series(pandas.to_datetime(target_dates, errors="raise"), name="timestamps")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("kronos_daily_input_invalid") from exc
    if len(x_frame) < 21:
        raise ValueError("kronos_daily_input_too_short")

    prediction_parameters = {"pred_len": 3, "temperature": 0.6,
                             "top_p": 0.9, "sample_count": 10}
    anchor_close = float(x_frame["close"].iloc[-1])
    path_distribution = None
    try:
        if callable(getattr(predictor, "predict_batch", None)):
            sample_dfs = predictor.predict_batch(
                df_list=[x_frame] * 10,
                x_timestamp_list=[x_timestamp] * 10,
                y_timestamp_list=[y_timestamp] * 10,
                pred_len=3, T=0.6, top_p=0.9, sample_count=1, verbose=False,
            )
            valid_paths = [
                [float(df_i.iloc[idx]["close"]) for idx in range(3)]
                for df_i in (sample_dfs or [])
                if df_i is not None and len(df_i) >= 3 and "close" in df_i.columns
            ]
            if not valid_paths:
                raise ValueError("kronos_daily_output_invalid")
            bars = []
            for day_idx in range(3):
                vals = sorted(p[day_idx] for p in valid_paths)
                n_v = len(vals)
                mean_c = sum(vals) / n_v
                p10_c = vals[max(0, min(n_v - 1, int(round(0.1 * (n_v - 1)))))]
                p50_c = vals[n_v // 2] if n_v % 2 == 1 else (vals[n_v // 2 - 1] + vals[n_v // 2]) / 2.0
                p90_c = vals[max(0, min(n_v - 1, int(round(0.9 * (n_v - 1)))))]
                bars.append({
                    "close": mean_c,
                    "p10_close": p10_c,
                    "p50_close": p50_c,
                    "p90_close": p90_c,
                })
            if anchor_close > 0:
                d3_rets = sorted(p[2] / anchor_close - 1.0 for p in valid_paths)
                n_v = len(d3_rets)
                pos_cnt = sum(1 for r in d3_rets if r > 0)
                p10_r = d3_rets[max(0, min(n_v - 1, int(round(0.1 * (n_v - 1)))))]
                p50_r = d3_rets[n_v // 2] if n_v % 2 == 1 else (d3_rets[n_v // 2 - 1] + d3_rets[n_v // 2]) / 2.0
                p90_r = d3_rets[max(0, min(n_v - 1, int(round(0.9 * (n_v - 1)))))]
                path_distribution = {
                    "sample_count": n_v,
                    "positive_path_count": pos_cnt,
                    "positive_path_ratio": round(pos_cnt / n_v, 4),
                    "p10_return": round(p10_r, 6),
                    "p50_return": round(p50_r, 6),
                    "p90_return": round(p90_r, 6),
                    "spread_p90_p10": round(p90_r - p10_r, 6),
                    "disclaimer": "10条模型采样路径分位数与正收益占比，仅反映模型内部分歧，非现实上涨概率",
                }
        else:
            predicted = predictor.predict(
                df=x_frame, x_timestamp=x_timestamp, y_timestamp=y_timestamp,
                pred_len=3, T=0.6, top_p=0.9, sample_count=10,
            )
            if len(predicted) < 3 or "close" not in predicted.columns:
                raise ValueError("kronos_daily_output_invalid")
            bars = [{"close": float(predicted.iloc[index]["close"])} for index in range(3)]
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("kronos_daily_inference_failed") from exc
    descriptor["prediction_parameters"] = prediction_parameters
    if path_distribution is not None:
        descriptor["path_distribution"] = path_distribution
    descriptor["input_feature_audit"] = {
        "schema": "kronos-daily-ohlcv-v1",
        "used": columns,
        "used_for_point_estimate": columns,
        "used_for_uncertainty": [],
        "available_in_input": available_features,
        "unavailable_in_input": [
            feature for feature in ("volume", "amount") if feature not in available_features
        ],
        "unused_available": [feature for feature in available_features if feature not in columns],
        "not_in_model_input": ["index", "sector", "news", "money_flow"],
        "volume_unit": "shares" if "volume" in columns else None,
        "excluded": {
            **({} if "volume" in columns else {"volume": "missing_or_incomplete_or_invalid"}),
            "amount": "not_supported_by_pretrained_kronos_ohlcv_schema",
            "index": "not_in_kronos_daily_input_contract",
            "sector": "not_in_kronos_daily_input_contract",
            "news": "not_in_kronos_daily_input_contract",
            "money_flow": "not_in_kronos_daily_input_contract",
        },
    }
    return bars, descriptor


def _load_modelscope_artifact(
    *,
    model_id: str,
    cache_dir: Path,
    expected_dir: Path,
    loader_cls: Any,
    label: str,
) -> tuple[Any, Path]:
    from modelscope import snapshot_download

    if expected_dir.exists() and (expected_dir / "config.json").exists():
        print(f"Found local {label}, loading...")
        return loader_cls.from_pretrained(str(expected_dir)), expected_dir

    print(f"Downloading {label}...")
    downloaded_path = Path(snapshot_download(model_id, cache_dir=str(cache_dir)))
    if downloaded_path.resolve() != expected_dir.resolve():
        if not expected_dir.exists():
            shutil.move(str(downloaded_path), str(expected_dir))
            return loader_cls.from_pretrained(str(expected_dir)), expected_dir
        return loader_cls.from_pretrained(str(downloaded_path)), downloaded_path
    return loader_cls.from_pretrained(str(downloaded_path)), downloaded_path


def _load_pinned_local_artifact(
    *,
    env_name: str,
    default_path: Path,
    expected_sha256: str,
    loader_cls: Any,
    label: str,
) -> tuple[Any, Path] | None:
    """Load a caller-provisioned artifact only when its content hash matches."""
    configured_path = os.environ.get(env_name, "").strip() or str(default_path)
    artifact_dir = Path(configured_path).expanduser().resolve()
    if not artifact_dir.exists():
        return None
    if not artifact_dir.is_dir() or not (artifact_dir / "config.json").is_file():
        raise ValueError(f"{label}_local_artifact_missing")
    actual_sha256 = _artifact_tree_sha256(artifact_dir)
    expected = str(expected_sha256 or "").strip().lower()
    if len(expected) != 64 or not hmac.compare_digest(actual_sha256, expected):
        raise ValueError(f"{label}_local_artifact_hash_mismatch")
    return loader_cls.from_pretrained(str(artifact_dir)), artifact_dir


def run_prediction_payload(data: dict[str, Any], context: ModelRuntimeContext) -> tuple[dict[str, Any], int]:
    try:
        pd = context.pandas
        predictor = context.get_predictor()
        file_path = data.get("file_path")
        lookback = int(data.get("lookback", 400))
        pred_len = int(data.get("pred_len", 120))
        temperature = float(data.get("temperature", 0.6))
        top_p = float(data.get("top_p", 0.9))
        sample_count = int(data.get("sample_count", 10))

        if not file_path:
            return {"error": "File path cannot be empty"}, 400

        df, error = context.load_data_file(file_path)
        if error:
            return {"error": error}, 400
        if len(df) < lookback:
            return {"error": f"Insufficient data length, need at least {lookback} rows"}, 400
        if not context.model_available() or predictor is None:
            return {"error": "Kronos model not loaded, please load model first"}, 400

        required_cols = ["open", "high", "low", "close"]
        if "volume" in df.columns:
            required_cols.append("volume")

        start_date = data.get("start_date")
        if start_date:
            start_dt = pd.to_datetime(start_date)
            time_range_df = df[df["timestamps"] >= start_dt]
            if len(time_range_df) < lookback + pred_len:
                return {
                    "error": (
                        f"Insufficient data from start time {start_dt.strftime('%Y-%m-%d %H:%M')}, "
                        f"need at least {lookback + pred_len} data points, currently only "
                        f"{len(time_range_df)} available"
                    )
                }, 400

            x_df = time_range_df.iloc[:lookback][required_cols]
            x_timestamp = time_range_df.iloc[:lookback]["timestamps"]
            y_timestamp = time_range_df.iloc[lookback:lookback + pred_len]["timestamps"]
            start_timestamp = time_range_df["timestamps"].iloc[0]
            end_timestamp = time_range_df["timestamps"].iloc[lookback + pred_len - 1]
            time_span = end_timestamp - start_timestamp
            prediction_type = (
                "Kronos model prediction (within selected window: first "
                f"{lookback} data points for prediction, last {pred_len} data points "
                f"for comparison, time span: {time_span})"
            )
        else:
            x_df = df.iloc[:lookback][required_cols]
            x_timestamp = df.iloc[:lookback]["timestamps"]
            y_timestamp = df.iloc[lookback:lookback + pred_len]["timestamps"]
            prediction_type = "Kronos model prediction (latest data)"

        if isinstance(x_timestamp, pd.DatetimeIndex):
            x_timestamp = pd.Series(x_timestamp, name="timestamps")
        if isinstance(y_timestamp, pd.DatetimeIndex):
            y_timestamp = pd.Series(y_timestamp, name="timestamps")

        try:
            pred_df = predictor.predict(
                df=x_df,
                x_timestamp=x_timestamp,
                y_timestamp=y_timestamp,
                pred_len=pred_len,
                T=temperature,
                top_p=top_p,
                sample_count=sample_count,
            )
        except Exception as exc:
            return {"error": f"Kronos model prediction failed: {exc}"}, 500

        actual_data = []
        actual_df = None
        if start_date:
            start_dt = pd.to_datetime(start_date)
            time_range_df = df[df["timestamps"] >= start_dt]
            if len(time_range_df) >= lookback + pred_len:
                actual_df = time_range_df.iloc[lookback:lookback + pred_len]
        elif len(df) >= lookback + pred_len:
            actual_df = df.iloc[lookback:lookback + pred_len]

        if actual_df is not None:
            for _index, row in actual_df.iterrows():
                actual_data.append(
                    {
                        "timestamp": row["timestamps"].isoformat(),
                        "open": float(row["open"]),
                        "high": float(row["high"]),
                        "low": float(row["low"]),
                        "close": float(row["close"]),
                        "volume": float(row["volume"]) if "volume" in row else 0,
                        "amount": float(row["amount"]) if "amount" in row else 0,
                    }
                )

        if start_date:
            start_dt = pd.to_datetime(start_date)
            mask = df["timestamps"] >= start_dt
            historical_start_idx = df[mask].index[0] if len(df[mask]) > 0 else 0
        else:
            historical_start_idx = 0

        chart_json = context.create_prediction_chart(
            df,
            pred_df,
            lookback,
            pred_len,
            actual_df,
            historical_start_idx,
        )

        if "timestamps" in df.columns:
            if start_date:
                start_dt = pd.to_datetime(start_date)
                time_range_df = df[df["timestamps"] >= start_dt]
                if len(time_range_df) >= lookback:
                    last_timestamp = time_range_df["timestamps"].iloc[lookback - 1]
                    time_diff = df["timestamps"].iloc[1] - df["timestamps"].iloc[0]
                    future_timestamps = pd.date_range(
                        start=last_timestamp + time_diff,
                        periods=pred_len,
                        freq=time_diff,
                    )
                else:
                    future_timestamps = []
            else:
                last_timestamp = df["timestamps"].iloc[-1]
                time_diff = df["timestamps"].iloc[1] - df["timestamps"].iloc[0]
                future_timestamps = pd.date_range(
                    start=last_timestamp + time_diff,
                    periods=pred_len,
                    freq=time_diff,
                )
        else:
            future_timestamps = range(len(df), len(df) + pred_len)

        prediction_results = []
        for index, (_row_index, row) in enumerate(pred_df.iterrows()):
            prediction_results.append(
                {
                    "timestamp": future_timestamps[index].isoformat()
                    if index < len(future_timestamps)
                    else f"T{index}",
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]) if "volume" in row else 0,
                    "amount": float(row["amount"]) if "amount" in row else 0,
                }
            )

        try:
            context.save_prediction_results(
                file_path=file_path,
                prediction_type=prediction_type,
                prediction_results=prediction_results,
                actual_data=actual_data,
                input_data=x_df,
                prediction_params={
                    "lookback": lookback,
                    "pred_len": pred_len,
                    "temperature": temperature,
                    "top_p": top_p,
                    "sample_count": sample_count,
                    "start_date": start_date if start_date else "latest",
                },
            )
        except Exception as exc:
            print(f"Failed to save prediction results: {exc}")

        return {
            "success": True,
            "prediction_type": prediction_type,
            "chart": chart_json,
            "prediction_results": prediction_results,
            "actual_data": actual_data,
            "has_comparison": len(actual_data) > 0,
            "message": f"Prediction completed, generated {pred_len} prediction points"
            + (f", including {len(actual_data)} actual data points for comparison" if actual_data else ""),
        }, 200
    except Exception as exc:
        return {"error": f"Prediction failed: {exc}"}, 500


def load_model_payload(data: dict[str, Any], context: ModelRuntimeContext) -> tuple[dict[str, Any], int]:
    try:
        if not context.model_available():
            return {"error": "Kronos model library not available"}, 400

        model_key = data.get("model_key", "kronos-small")
        device = _resolve_device(data.get("device", "cpu"))
        if model_key not in context.available_models:
            return {"error": f"Unsupported model: {model_key}"}, 400

        model_config = context.available_models[model_key]
        model_dir = context.user_root / "models"
        model_dir.mkdir(exist_ok=True)
        model_model_id = model_config.get("model_id") or f"northwind9898/{model_config['name']}"
        tokenizer_model_id = model_config.get("tokenizer_id") or "northwind9898/Kronos-Tokenizer-base"
        tokenizer_dir = model_dir / _model_cache_name(tokenizer_model_id)
        model_dir_path = model_dir / _model_cache_name(model_model_id)

        local_artifacts = model_config.get("local_artifacts")
        if local_artifacts:
            model_env = str(local_artifacts.get("model_path_env") or "")
            tokenizer_env = str(local_artifacts.get("tokenizer_path_env") or "")
            model_path_configured = (
                bool(os.environ.get(model_env, "").strip()) if model_env else False
            ) or (context.user_root / "models" / "c6-pinned" / "Kronos-mini").exists()
            tokenizer_path_configured = (
                bool(os.environ.get(tokenizer_env, "").strip()) if tokenizer_env else False
            ) or (context.user_root / "models" / "c6-pinned" / "Kronos-Tokenizer-2k").exists()
            if model_path_configured != tokenizer_path_configured:
                raise ValueError("both_local_model_and_tokenizer_paths_required")
        else:
            local_artifacts = {}
            model_path_configured = tokenizer_path_configured = False

        if model_path_configured:
            local_tokenizer = _load_pinned_local_artifact(
                env_name=tokenizer_env,
                default_path=context.user_root / "models" / "c6-pinned" / "Kronos-Tokenizer-2k",
                expected_sha256=local_artifacts.get("tokenizer_tree_sha256"),
                loader_cls=context.tokenizer_cls,
                label="tokenizer",
            )
            local_model = _load_pinned_local_artifact(
                env_name=model_env,
                default_path=context.user_root / "models" / "c6-pinned" / "Kronos-mini",
                expected_sha256=local_artifacts.get("model_tree_sha256"),
                loader_cls=context.kronos_cls,
                label="model",
            )
            # The paired-path check above guarantees both are configured.
            tokenizer, tokenizer_artifact_dir = local_tokenizer
            model, model_artifact_dir = local_model
            model_model_id = str(local_artifacts.get("model_id") or model_model_id)
            tokenizer_model_id = str(local_artifacts.get("tokenizer_id") or tokenizer_model_id)
        else:
            if local_artifacts and (
                context.user_root / "models" / "c6-pinned" / "Kronos-mini"
            ).exists() != (
                context.user_root / "models" / "c6-pinned" / "Kronos-Tokenizer-2k"
            ).exists():
                raise ValueError("both_pinned_model_artifacts_required")
            if local_artifacts and any(
                os.environ.get(str(local_artifacts.get(key) or "").strip(), "").strip()
                for key in ("model_path_env", "tokenizer_path_env")
            ):
                raise ValueError("both_local_model_and_tokenizer_paths_required")
            tokenizer, tokenizer_artifact_dir = _load_modelscope_artifact(
                model_id=tokenizer_model_id,
                cache_dir=model_dir,
                expected_dir=tokenizer_dir,
                loader_cls=context.tokenizer_cls,
                label="tokenizer",
            )
            model, model_artifact_dir = _load_modelscope_artifact(
                model_id=model_model_id,
                cache_dir=model_dir,
                expected_dir=model_dir_path,
                loader_cls=context.kronos_cls,
                label="model",
            )

        predictor = context.predictor_cls(
            model,
            tokenizer,
            device=device,
            max_context=model_config["context_length"],
        )
        context.set_loaded_model(tokenizer, model, predictor)

        descriptor = None
        try:
            revision = str(
                (local_artifacts.get("model_revision") if model_path_configured else None)
                or model_config.get("revision")
                or "content-pinned"
            )
            descriptor = {
                "model_id": str(model_model_id),
                "model_version": revision,
                "version": revision,
                "artifact_source": "local_hash_pinned" if model_path_configured else "modelscope",
                "tokenizer_id": str(tokenizer_model_id),
                "tokenizer_version": str(
                    (local_artifacts.get("tokenizer_revision") if model_path_configured else None)
                    or "content-pinned"
                ),
                "weights_sha256": _artifact_tree_sha256(model_artifact_dir),
                "tokenizer_sha256": _artifact_tree_sha256(tokenizer_artifact_dir),
                "device": device,
                "context_length": int(model_config["context_length"]),
            }
        except (OSError, ValueError, KeyError, TypeError):
            # Keep the interactive prediction model usable, but do not allow
            # it to enter the immutable C6 archive without artifact identity.
            descriptor = None
        if callable(context.set_loaded_model_descriptor):
            context.set_loaded_model_descriptor(descriptor)

        return {
            "success": True,
            "message": f"Model loaded successfully: {model_config['name']} ({model_config['params']}) on {device}",
            "daily_archive_ready": descriptor is not None,
            "daily_archive_reason": None if descriptor is not None else "model_artifact_fingerprint_unavailable",
            "model_info": {
                "name": model_config["name"],
                "params": model_config["params"],
                "context_length": model_config["context_length"],
                "description": model_config["description"],
                "artifact_sha256": descriptor["weights_sha256"] if descriptor else None,
                "tokenizer_sha256": descriptor["tokenizer_sha256"] if descriptor else None,
            },
        }, 200
    except Exception as exc:
        return {"error": f"Model loading failed: {exc}"}, 500
