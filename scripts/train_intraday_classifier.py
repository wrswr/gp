"""Chronological research evaluation for 15/30/60 minute direction classes.

This command never activates a model or changes the trading UI. It refuses to
fit before the minimum independent-session sample is present, then writes an
offline evaluation report for review. Requires optional scikit-learn.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_store.connection import get_conn  # noqa: E402


HORIZONS = (15, 30, 60)
FEATURE_KEYS = (
    "bar_count", "minutes_from_open", "return_1bar", "return_3bars", "return_6bars",
    "return_12bars", "realized_vol_6bars", "realized_vol_12bars", "vwap_gap",
    "session_range_pct", "drawdown_from_prior_high", "same_slot_volume_ratio",
    "same_slot_baseline_days", "candle_body_pct", "candle_close_position",
)
MIN_TRADE_DAYS = 60
MIN_TRAIN_DAYS = 35
MIN_TEST_DAYS = 9
NEUTRAL_FLOOR_PCT = 0.20


def _classify(change_pct: float, features: dict[str, Any], horizon: int) -> int:
    volatility = features.get("realized_vol_12bars")
    steps = horizon / 5
    adaptive = float(volatility) * math.sqrt(steps) * 100 * 0.25 if volatility is not None else 0.0
    neutral_band_pct = max(NEUTRAL_FLOOR_PCT, adaptive)
    if change_pct > neutral_band_pct:
        return 1
    if change_pct < -neutral_band_pct:
        return -1
    return 0


def _load_rows() -> list[dict[str, Any]]:
    records = get_conn().execute(
        "SELECT trade_date,code,anchor_bar_at,features_json,labels_json FROM intraday_prediction_sample "
        "WHERE model_version='multi-horizon-collection-v1' AND labels_json IS NOT NULL "
        "ORDER BY trade_date,anchor_bar_at,code"
    ).fetchall()
    output = []
    for row in records:
        try:
            features = json.loads(row["features_json"])
            labels = json.loads(row["labels_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(features, dict) and isinstance(labels, dict):
            output.append({**dict(row), "features": features, "labels": labels})
    return output


def _fmt_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.2f}%"


def run(output_path: Path) -> dict[str, Any]:
    rows = _load_rows()
    days = sorted({row["trade_date"] for row in rows})
    result: dict[str, Any] = {
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "model_candidate": "HistGradientBoostingClassifier, multi-horizon 3-class",
        "model_active": False,
        "minimum_independent_trade_days": MIN_TRADE_DAYS,
        "trade_days": len(days),
        "labeled_anchor_samples": len(rows),
        "split": "chronological by trade_date: first 70% train, next 15% validation, final 15% test",
        "classes": {"-1": "下跌", "0": "方向不明/中性", "1": "上涨"},
        "neutral_band": "max(0.20 percentage points, 0.25 × trailing 12-bar realized volatility × sqrt(horizon bars))",
        "horizons": {},
        "activation": "Blocked: evaluation report only; manual review, calibration and additional forward validation are required.",
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if len(days) < MIN_TRADE_DAYS:
        result["status"] = "insufficient_independent_days"
        result["note"] = f"只有 {len(days)} 个独立交易日；达到 {MIN_TRADE_DAYS} 日前不拟合、不输出概率。"
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    try:
        import numpy as np
        from sklearn.ensemble import HistGradientBoostingClassifier
        from sklearn.impute import SimpleImputer
        from sklearn.metrics import balanced_accuracy_score, log_loss
        from sklearn.pipeline import make_pipeline
    except ImportError as exc:
        result["status"] = "optional_dependency_missing"
        result["note"] = f"训练评估需要可选依赖 scikit-learn 和 numpy；未拟合模型：{exc}"
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    train_end = max(MIN_TRAIN_DAYS, int(len(days) * 0.70))
    validation_end = max(train_end + 1, int(len(days) * 0.85))
    train_days = set(days[:train_end])
    validation_days = set(days[train_end:validation_end])
    test_days = set(days[validation_end:])
    if len(test_days) < MIN_TEST_DAYS:
        result["status"] = "insufficient_test_sessions"
        result["note"] = f"按日期切分后测试集仅 {len(test_days)} 日，至少需要 {MIN_TEST_DAYS} 日。"
        output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    result["date_ranges"] = {
        "train": [min(train_days), max(train_days)],
        "validation": [min(validation_days), max(validation_days)] if validation_days else None,
        "test": [min(test_days), max(test_days)],
    }
    for horizon in HORIZONS:
        usable = [row for row in rows if str(horizon) in row["labels"]]
        train = [row for row in usable if row["trade_date"] in train_days]
        test = [row for row in usable if row["trade_date"] in test_days]
        classes_train = {_classify(float(row["labels"][str(horizon)]), row["features"], horizon) for row in train}
        if len(train) < 1000 or len(classes_train) < 2 or len({row["trade_date"] for row in test}) < MIN_TEST_DAYS:
            result["horizons"][str(horizon)] = {"status": "insufficient_class_coverage", "train_samples": len(train), "test_samples": len(test)}
            continue
        x_train = np.asarray([[row["features"].get(key) for key in FEATURE_KEYS] for row in train], dtype=float)
        y_train = np.asarray([_classify(float(row["labels"][str(horizon)]), row["features"], horizon) for row in train])
        x_test = np.asarray([[row["features"].get(key) for key in FEATURE_KEYS] for row in test], dtype=float)
        y_test = np.asarray([_classify(float(row["labels"][str(horizon)]), row["features"], horizon) for row in test])
        model = make_pipeline(SimpleImputer(strategy="median"), HistGradientBoostingClassifier(
            max_iter=100, max_leaf_nodes=15, l2_regularization=2.0, random_state=17,
        ))
        model.fit(x_train, y_train)
        prediction = model.predict(x_test)
        raw_probabilities = model.predict_proba(x_test)
        labels_order = list(model[-1].classes_)
        probabilities = np.zeros((len(test), 3), dtype=float)
        for column, label in enumerate((-1, 0, 1)):
            if label in labels_order:
                probabilities[:, column] = raw_probabilities[:, labels_order.index(label)]
        brier = float(np.mean(np.sum((probabilities - np.eye(3)[y_test + 1]) ** 2, axis=1)))
        majority = max(set(y_train.tolist()), key=y_train.tolist().count)
        result["horizons"][str(horizon)] = {
            "status": "research_only",
            "train_samples": len(train), "test_samples": len(test),
            "train_class_counts": {str(int(label)): int((y_train == label).sum()) for label in sorted(set(y_train.tolist()))},
            "test_class_counts": {str(int(label)): int((y_test == label).sum()) for label in sorted(set(y_test.tolist()))},
            "balanced_accuracy": float(balanced_accuracy_score(y_test, prediction)),
            "majority_baseline_accuracy": float((y_test == majority).mean()),
            "multiclass_brier_score": brier,
            "log_loss": float(log_loss(y_test, probabilities, labels=[-1, 0, 1])),
            "probabilities_released": False,
        }
    result["status"] = "evaluation_complete_model_still_blocked"
    result["note"] = "测试指标只用于离线比较。未进行概率校准、交易成本建模及额外前向验证，因此结果不会进入产品界面或产生买卖结论。"
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "runtime" / "results" / "intraday_classifier_evaluation.json")
    args = parser.parse_args()
    result = run(args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") != "evaluation_complete_model_still_blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
