"""One-shot exploratory linear-family diagnostic on the existing cached split."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import roc_auc_score

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime/research/intraday_model_family_diagnostic_20261021"
DATA = ROOT / "runtime/research/intraday_calibration_v2/feature_dataset.npz"
PRIOR_RESULTS = ROOT / "runtime/research/hist_gradient_boosting_20261020/results.json"
PRODUCTION = ROOT / "runtime/models/intraday/mainboard_v2.json"
sys.path.insert(0, str(ROOT))
from analysis.intraday_calibrated_model import FEATURES, neutral_band  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def labels(x: np.ndarray, returns: np.ndarray) -> np.ndarray:
    band = neutral_band(x, 5)
    return np.where(returns > band, 2, np.where(returns < -band, 0, 1)).astype(np.int8)


def temperature(p: np.ndarray, value: float) -> np.ndarray:
    z = np.log(np.clip(p, 1e-8, 1)) / value
    z -= z.max(axis=1, keepdims=True)
    q = np.exp(z)
    return q / q.sum(axis=1, keepdims=True)


def metrics(p: np.ndarray, y: np.ndarray) -> dict:
    onehot = np.eye(3, dtype=np.float64)[y]
    pred = p.argmax(axis=1)
    return {
        "n": int(len(y)),
        "brier": float(np.square(p - onehot).sum(axis=1).mean()),
        "log_loss": float(-np.log(np.clip(p[np.arange(len(y)), y], 1e-12, 1)).mean()),
        "accuracy": float((pred == y).mean()),
        "macro_recall": float(np.mean([((pred == k) & (y == k)).sum() / max(1, (y == k).sum()) for k in range(3)])),
        "macro_ovr_auc": float(np.mean([roc_auc_score(y == k, p[:, k]) for k in range(3)])),
        "predicted_class_share": (np.bincount(pred, minlength=3) / len(y)).tolist(),
        "observed_class_share": (np.bincount(y, minlength=3) / len(y)).tolist(),
    }


def aligned(model, x: np.ndarray) -> np.ndarray:
    raw = model.predict_proba(x)
    out = np.zeros((len(x), 3), dtype=np.float64)
    out[:, np.asarray(model.classes_, dtype=int)] = raw
    return out


def main() -> int:
    registration = json.loads((OUT / "preregistration.json").read_text(encoding="utf-8"))
    dataset_hash_before = sha256(DATA)
    if dataset_hash_before != registration["dataset_sha256"]:
        raise RuntimeError("Cached dataset changed after diagnostic registration")
    d = np.load(DATA, allow_pickle=False)
    x_train = d["train_x"]
    y_train = labels(x_train, d["train_y"][:, 0])
    x_cal = d["calibration_x"]
    y_cal = labels(x_cal, d["calibration_y"][:, 0])
    x_val = d["validation_x"]
    y_val = labels(x_val, d["validation_y"][:, 0])
    x_test = d["test_x"]
    y_test = labels(x_test, d["test_y"][:, 0])
    if not all(np.isfinite(x).all() for x in (x_train, x_cal, x_val, x_test)):
        raise RuntimeError("Non-finite features detected; refusing to fit logistic regression")

    model = make_pipeline(StandardScaler(), LogisticRegression(
        solver="lbfgs", C=0.1, max_iter=500, class_weight=None, random_state=20261026,
    ))
    model.fit(x_train, y_train)
    base_cal = aligned(model[-1], model[:-1].transform(x_cal))
    # Align probabilities by the fitted classifier's classes; Pipeline.classes_ is also present.
    prior_cal = np.zeros((len(y_cal), 3), dtype=np.float64)
    for flag, name in ((0, "sh"), (1, "sz")):
        mask = x_cal[:, FEATURES.index("shenzhen")] == flag
        if not mask.any():
            raise RuntimeError(f"Missing {name} calibration rows")
        prior_cal[mask] = np.bincount(y_cal[mask], minlength=3) / int(mask.sum())

    temperatures = np.exp(np.linspace(np.log(0.5), np.log(3.0), 81))
    selected_temperature = min(temperatures, key=lambda t: metrics(temperature(base_cal, float(t)), y_cal)["log_loss"])
    output = {
        "experiment": registration["study_id"],
        "historical_only": True,
        "confirmatory": False,
        "dataset_sha256": dataset_hash_before,
        "production_model_sha256_before": sha256(PRODUCTION),
        "config": registration["fixed_model"],
        "selected_temperature": float(selected_temperature),
        "parts": {},
    }
    for split, x, y, holdout in (
        ("train", x_train, y_train, d["train_holdout"]),
        ("calibration", x_cal, y_cal, d["calibration_holdout"]),
        ("validation", x_val, y_val, d["validation_holdout"]),
        ("test", x_test, y_test, d["test_holdout"]),
    ):
        probs = temperature(aligned(model, x), float(selected_temperature))
        exchange_prior = np.zeros((len(y), 3), dtype=np.float64)
        for flag in (0, 1):
            exchange_ix = FEATURES.index("shenzhen")
            mask = x[:, exchange_ix] == flag
            exchange_mask = x_cal[:, exchange_ix] == flag
            if mask.any():
                exchange_prior[mask] = np.bincount(y_cal[exchange_mask], minlength=3) / int(exchange_mask.sum())
        row = {"logistic": metrics(probs, y), "exchange_frequency_prior": metrics(exchange_prior, y)}
        row["relative_brier_improvement_vs_prior_pct"] = float(100 * (1 - row["logistic"]["brier"] / row["exchange_frequency_prior"]["brier"]))
        if split == "test":
            for name, mask in (("unseen_stocks", holdout.astype(bool)), ("fit_stocks", ~holdout.astype(bool))):
                row[name] = {"logistic": metrics(probs[mask], y[mask]), "exchange_frequency_prior": metrics(exchange_prior[mask], y[mask])}
        output["parts"][split] = row
        print(f"{split}: Logistic Brier={row['logistic']['brier']:.5f}, prior={row['exchange_frequency_prior']['brier']:.5f}, accuracy={row['logistic']['accuracy']:.3%}", flush=True)

    existing = json.loads(PRIOR_RESULTS.read_text(encoding="utf-8"))
    hgb_test = existing["horizons"]["5"]["by_split"]["test"]["hist_gradient_boosting"]
    et_test = existing["horizons"]["5"]["by_split"]["test"]["frozen_extratrees_baseline"]
    output["existing_same_split_context"] = {
        "hist_gradient_boosting_test": hgb_test,
        "extratrees_test": et_test,
        "source_report": "runtime/research/hist_gradient_boosting_20261020/report.md",
        "comparability_note": "Existing HGB report used calibration-window temperature scaling; its ExtraTrees probabilities come from the frozen artifact. Cross-method values are context, not a fully harmonized confirmatory comparison."
    }
    output["dataset_sha256_after"] = sha256(DATA)
    output["production_model_sha256_after"] = sha256(PRODUCTION)
    output["production_model_unchanged"] = output["production_model_sha256_before"] == output["production_model_sha256_after"]
    if output["dataset_sha256_after"] != dataset_hash_before or not output["production_model_unchanged"]:
        raise RuntimeError("Dataset or production artifact changed during this diagnostic")

    (OUT / "results.json").write_text(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    te = output["parts"]["test"]
    lines = [
        "# 5 分钟方向模型快速结构诊断（非盲测）", "",
        "**本结果只作方法诊断，不是发布验收。** 本次新取的 2018–2023 历史数据接口长时间没有完成首个 K 线文件；为避免继续耗时等待，改用项目已缓存历史切分跑一个预先固定的线性模型。该切分和标签此前已在项目分析中查看，不能作为新的样本外证明。", "",
        "## 测试结果", "",
        "| 模型/基准 | Brier | Log loss | 准确率 | Macro recall | Macro OVR AUC |",
        "|---|---:|---:|---:|---:|---:|",
        f"| Logistic Regression | {te['logistic']['brier']:.5f} | {te['logistic']['log_loss']:.5f} | {te['logistic']['accuracy']:.3%} | {te['logistic']['macro_recall']:.3%} | {te['logistic']['macro_ovr_auc']:.4f} |",
        f"| 校准窗沪/深频率先验 | {te['exchange_frequency_prior']['brier']:.5f} | {te['exchange_frequency_prior']['log_loss']:.5f} | {te['exchange_frequency_prior']['accuracy']:.3%} | {te['exchange_frequency_prior']['macro_recall']:.3%} | {te['exchange_frequency_prior']['macro_ovr_auc']:.4f} |",
        "", f"Logistic 相对频率先验 Brier 改善 **{te['relative_brier_improvement_vs_prior_pct']:+.2f}%**；选择的温度 **{output['selected_temperature']:.3f}**。", "",
        "## 股票留出", "",
        f"- 未见股票：Logistic Brier {te['unseen_stocks']['logistic']['brier']:.5f}，频率先验 {te['unseen_stocks']['exchange_frequency_prior']['brier']:.5f}，准确率 {te['unseen_stocks']['logistic']['accuracy']:.3%}。",
        f"- 拟合股票：Logistic Brier {te['fit_stocks']['logistic']['brier']:.5f}，频率先验 {te['fit_stocks']['exchange_frequency_prior']['brier']:.5f}，准确率 {te['fit_stocks']['logistic']['accuracy']:.3%}。", "",
        "## 结构判断", "",
        f"同一项目此前 HGB 报告的 +5 测试 Brier 为 {hgb_test['brier']:.5f}、准确率 {hgb_test['accuracy']:.3%}；其 ET 对照 Brier {et_test['brier']:.5f}、准确率 {et_test['accuracy']:.3%}。HGB 是这批已看过日期中较有希望的结构，但不能因此宣布其在未来日期有效。",
        "如果 Logistic 低于频率先验，线性边界捕捉不够；若 HGB 在已看样本中仍优于 ET/LR，说明值得把树提升模型作为下一次冻结前瞻/新日期验证候选，但现在不换生产。这个诊断不能区分模型结构与标签/特征信息上限。", "",
        "## 限制与完整性", "",
        "- 历史测试窗口已经查看；仅单一 +5 分钟任务；没有费用、滑点、策略收益或可成交验证。",
        f"- 生产模型未变化：`{output['production_model_unchanged']}`。数据集 SHA-256：`{output['dataset_sha256']}`。",
        "- 独立新历史集的下载尝试另记于 `runtime/research/intraday_history_extension_20261021/fetch_attempt_audit.json`。", ""
    ]
    (OUT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"saved {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
