"""Causal five-minute features and portable, evidence-gated forest inference.

Training and serving share this feature builder. Artifacts contain only JSON
arrays, never executable pickle objects. Price targets are direct per-horizon
estimates, rather than the same slope multiplied by an increasing horizon.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")
VERSION = "mainboard-calibrated-forest-v2"
FEATURE_VERSION = "causal-endpoint-5m-v2"
HORIZONS = (5, 15, 30, 60)
SLOT_MINUTES = list(range(575, 691, 5)) + list(range(785, 901, 5))
FEATURES = (
    "return_1", "return_3", "return_6", "return_12", "volatility_6", "volatility_12",
    "vwap_gap", "body", "close_position", "bar_range", "session_range",
    "from_high", "from_low", "from_open", "opening_gap", "slot_volume",
    "recent_volume", "slot_fraction", "tick_pct", "shenzhen", "volume_baseline_missing",
)
MAINBOARD = re.compile(r"(?:600|601|603|605|000|001|002|003)\d{3}$")


def target_at(anchor: dt.datetime, horizon: int) -> dt.datetime | None:
    minute = anchor.hour * 60 + anchor.minute
    if minute not in SLOT_MINUTES:
        return None
    index = SLOT_MINUTES.index(minute) + horizon // 5
    if index >= len(SLOT_MINUTES):
        return None
    minute = SLOT_MINUTES[index]
    return anchor.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)


def feature_frame(records: Any, code: str) -> pd.DataFrame:
    """Build causal features; future rows can never alter an earlier row."""
    frame = pd.DataFrame(records).copy()
    if frame.empty or not {"date", "open", "high", "low", "close", "volume"}.issubset(frame):
        return pd.DataFrame()
    frame["stamp"] = pd.to_datetime(frame["date"].astype(str).str[:19], errors="coerce")
    if frame["stamp"].dt.tz is not None:
        frame["stamp"] = frame["stamp"].dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    for key in ("open", "high", "low", "close", "volume"):
        frame[key] = pd.to_numeric(frame[key], errors="coerce")
    frame = frame.dropna(subset=["stamp", "open", "high", "low", "close", "volume"])
    valid = ((frame[["open", "high", "low", "close"]] > 0).all(axis=1)
             & (frame["high"] >= frame[["open", "close", "low"]].max(axis=1))
             & (frame["low"] <= frame[["open", "close", "high"]].min(axis=1)) & (frame["volume"] >= 0))
    frame = frame[valid].sort_values("stamp").drop_duplicates("stamp", keep="last").reset_index(drop=True)
    if frame.empty:
        return frame
    frame["day"] = frame["stamp"].dt.strftime("%Y-%m-%d")
    minute = frame["stamp"].dt.hour * 60 + frame["stamp"].dt.minute
    frame["slot"] = minute.map({value: index for index, value in enumerate(SLOT_MINUTES)})
    frame = frame.dropna(subset=["slot"]).reset_index(drop=True)
    if frame.empty:
        return frame
    frame["slot"] = frame["slot"].astype(int)
    grouped = frame.groupby("day", sort=False)
    c, h, lo, v = frame["close"], frame["high"], frame["low"], frame["volume"]
    for n in (1, 3, 6, 12):
        frame[f"return_{n}"] = (c / grouped["close"].shift(n) - 1) * 100
    for n in (6, 12):
        frame[f"volatility_{n}"] = frame.groupby("day")["return_1"].transform(lambda s: s.rolling(n, min_periods=n).std(ddof=0))
    typical = (h + lo + c) / 3
    cumulative_value = (typical * v).groupby(frame["day"]).cumsum()
    cumulative_volume = grouped["volume"].cumsum()
    vwap = cumulative_value / cumulative_volume.replace(0, np.nan)
    frame["vwap_gap"] = (c / vwap - 1) * 100
    frame["body"] = (c / frame["open"] - 1) * 100
    frame["close_position"] = (c - lo) / (h - lo).replace(0, np.nan)
    frame["close_position"] = frame["close_position"].fillna(0.5)
    frame["bar_range"] = (h - lo) / c * 100
    day_high, day_low = grouped["high"].cummax(), grouped["low"].cummin()
    frame["session_range"] = (day_high - day_low) / c * 100
    frame["from_high"] = (c / day_high - 1) * 100
    frame["from_low"] = (c / day_low - 1) * 100
    day_open = grouped["open"].transform("first")
    frame["from_open"] = (c / day_open - 1) * 100
    previous_close = grouped["close"].last().shift(1)
    frame["opening_gap"] = (day_open / frame["day"].map(previous_close) - 1) * 100
    slot_baseline = frame.groupby("slot")["volume"].transform(lambda s: s.shift(1).rolling(5, min_periods=3).median())
    frame["slot_volume"] = np.log1p((v / slot_baseline.replace(0, np.nan)).clip(0, 30))
    frame["volume_baseline_missing"] = slot_baseline.isna().astype(float)
    recent_volume = grouped["volume"].transform(lambda s: s.shift(1).rolling(6, min_periods=3).median())
    frame["recent_volume"] = np.log1p((v / recent_volume.replace(0, np.nan)).clip(0, 30))
    frame["slot_fraction"] = frame["slot"] / 47
    frame["tick_pct"] = 1 / c  # 0.01 yuan tick expressed in percentage points.
    frame["shenzhen"] = float(str(code).replace("sz.", "").startswith(("000", "001", "002", "003")))
    # Missing bars must not silently shorten the forecast horizon or history.
    frame["usable"] = ((frame["slot"] - grouped["slot"].shift(12) == 12)
                       & (v > 0) & frame["volatility_12"].notna())
    frame[list(FEATURES)] = frame[list(FEATURES)].replace([np.inf, -np.inf], np.nan).fillna(0).clip(-30, 30)
    frame["date"] = frame["stamp"].dt.strftime("%Y-%m-%d %H:%M:%S")
    return frame


def neutral_band(x: np.ndarray, horizon: int) -> np.ndarray:
    """A predeclared noise class, scaled for volatility and the minimum price tick."""
    return np.maximum.reduce([np.full(len(x), 0.03), x[:, FEATURES.index("tick_pct")] * 0.5,
                              x[:, FEATURES.index("volatility_12")] * np.sqrt(horizon / 5) * 0.15])


def forest_predict(forest: dict[str, Any], x: np.ndarray) -> np.ndarray:
    """Infer an exported sklearn tree ensemble using only public tree arrays."""
    x = np.asarray(x, dtype=np.float32)
    output = np.zeros((len(x), forest["outputs"]), dtype=float)
    for tree in forest["trees"]:
        feature = np.asarray(tree["feature"], dtype=int)
        left, right = np.asarray(tree["left"], dtype=int), np.asarray(tree["right"], dtype=int)
        threshold = np.asarray(tree["threshold"], dtype=float)
        nodes = np.zeros(len(x), dtype=int)
        active = left[nodes] >= 0
        while active.any():
            rows = np.flatnonzero(active)
            parent = nodes[rows]
            nodes[rows] = np.where(x[rows, feature[parent]] <= threshold[parent], left[parent], right[parent])
            active = left[nodes] >= 0
        output += np.asarray(tree["value"], dtype=float)[nodes]
    return output / len(forest["trees"])


def calibrated_values(model: dict, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    raw = forest_predict(model["classifier"], x)
    alpha = float(model["probability_mix"])
    prior = np.asarray([model.get("prior_by_exchange", {}).get("sz" if row[19] else "sh", model["prior"]) for row in x])
    probabilities = alpha * raw + (1 - alpha) * prior
    predicted = forest_predict(model["regressor"], x)[:, 0] * float(model["return_shrinkage"])
    radius = np.asarray(model["interval_radius"])[np.clip(np.digitize(x[:, 5], model["volatility_edges"]), 0, len(model["interval_radius"]) - 1)]
    return predicted, probabilities, radius


def artifact_path() -> Path:
    explicit = os.environ.get("LUMO_INTRADAY_MODEL_PATH")
    if explicit:
        return Path(explicit)
    user = os.environ.get("KRONOS_USER_DIR")
    return (Path(user) if user else Path(__file__).resolve().parents[1] / "runtime") / "models/intraday/mainboard_v2.json"


def load_model_snapshot() -> dict[str, Any] | None:
    """Bind the model identity and digest to the exact bytes used for inference."""
    try:
        raw = artifact_path().read_bytes()
        artifact = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(artifact, dict):
        return None
    if artifact.get("feature_version") != FEATURE_VERSION or artifact.get("features") != list(FEATURES):
        return None
    return {
        "artifact": artifact,
        "artifact_id": str(artifact.get("artifact_id") or VERSION),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def current_model_identity() -> str | None:
    """Identify the selected artifact before looking up frozen forecasts."""
    snapshot = load_model_snapshot()
    return snapshot["artifact_id"] if snapshot else None


def current_model_hash() -> str | None:
    """Return the SHA-256 of the exact artifact selected for inference."""
    snapshot = load_model_snapshot()
    return snapshot["sha256"] if snapshot else None


def predict(
    code: str, records: list[dict], anchor_at: str | None, *,
    now: dt.datetime | None = None, model_snapshot: dict[str, Any] | None = None,
) -> dict:
    """Return horizon-specific estimates only after the corresponding evidence gate."""
    current = now or dt.datetime.now(TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=TZ)
    result: dict[str, Any] = {"model_version": VERSION, "prediction_available": False, "horizons": {}, "entry_actionable": False}
    if not MAINBOARD.fullmatch(str(code)) or not anchor_at:
        return {**result, "model_status": "unsupported_or_missing_anchor"}
    anchor = dt.datetime.fromisoformat(str(anchor_at).replace("T", " ")[:19]).replace(tzinfo=TZ)
    age = (current.astimezone(TZ) - anchor).total_seconds()
    if anchor.date() != current.astimezone(TZ).date() or age < 0 or age > 120:
        return {**result, "model_status": "stale_anchor", "note": "预测锚点超过两分钟，暂不生成短周期概率；等待新收完的5分钟K。"}
    snapshot = model_snapshot if model_snapshot is not None else load_model_snapshot()
    if snapshot is None:
        return {**result, "model_status": "model_unavailable"}
    artifact = snapshot["artifact"]
    if anchor.date().isoformat() <= artifact["evaluation_through"]:
        return {**result, "model_status": "historical_anchor", "note": "历史回看不调用见过该日期的模型，避免用事后模型伪造预测。"}
    if (anchor.date() - dt.date.fromisoformat(artifact["evaluation_through"])).days > 31:
        return {**result, "model_status": "model_expired"}
    frame = feature_frame([row for row in records if str(row.get("date", ""))[:19].replace("T", " ") <= anchor.strftime("%Y-%m-%d %H:%M:%S")], code)
    if frame.empty or not bool(frame.iloc[-1]["usable"]) or frame.iloc[-1]["date"] != anchor.strftime("%Y-%m-%d %H:%M:%S"):
        return {**result, "model_status": "insufficient_contiguous_bars"}
    x = frame.iloc[[-1]][list(FEATURES)].to_numpy(dtype=np.float32)
    domain = artifact["domain"]
    outside = int(((x[0] < np.asarray(domain["lower"])) | (x[0] > np.asarray(domain["upper"]))).sum())
    result.update({"model_status": "retrospective_reference_forward_validation", "model_version": snapshot["artifact_id"],
                   "model_sha256": snapshot["sha256"], "feature_version": FEATURE_VERSION,
                   "validation": artifact["validation_summary"], "anchor_bar_at": anchor_at,
                   "anchor_price": float(frame.iloc[-1]["close"]), "out_of_domain_features": outside,
                   "note": "概率来自分周期量价模型及时间留出校准；方向和幅度均可能出错，需继续前瞻留存验证。"})
    exchange = "sz" if x[0, FEATURES.index("shenzhen")] else "sh"
    for h in HORIZONS:
        key = str(h)
        model = artifact["horizons"].get(key, {})
        target = target_at(anchor, h)
        approved = bool(model.get("approved_by_exchange", {}).get(exchange))
        if not target or not approved or outside > 2:
            result["horizons"][key] = {"state": "outside_session" if not target else "validation_failed" if not approved else "out_of_domain", "probability": None}
            continue
        predicted, probabilities, radius = calibrated_values(model, x)
        p = probabilities[0]
        change, width = float(predicted[0]), float(radius[0])
        point_available = model.get("point_approved_by_exchange", {}).get(exchange, False)
        interval_available = model.get("interval_approved_by_exchange", {}).get(exchange, False)
        cutoff = float(model["direction_cutoff"])
        direction = "up" if p[2] >= cutoff and p[2] - p[0] >= 0.1 else "down" if p[0] >= cutoff and p[0] - p[2] >= 0.1 else "uncertain"
        if not model.get("direction_approved_by_exchange", {}).get(exchange):
            direction = "uncertain"
        result["horizons"][key] = {
            "state": "estimated", "probability": {"down": float(p[0]), "neutral": float(p[1]), "up": float(p[2])},
            "point_available": point_available,
            "point_change_pct": change if point_available else None,
            "price": result["anchor_price"] * (1 + change / 100) if point_available else None,
            "interval_80_pct": [change - width, change + width] if interval_available else None, "direction": direction,
            "target_at": target.isoformat(timespec="seconds"), "neutral_band_pct": float(neutral_band(x, h)[0]),
            "evaluation": model["test_by_exchange"][exchange],
        }
        result["prediction_available"] = True
    return result
