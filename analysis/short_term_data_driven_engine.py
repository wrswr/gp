"""Data-driven 1-5 day short-term A-share evaluation engine (strict PIT).

Uses a three-layer research architecture:
1. Hard redline gates (veto risk first; risk is never diluted by linear sums).
2. Five orthogonal signal panels (event catalyst is trigger-only, zero weight
   when neutral so it never dilutes real signals).
3. Strictly point-in-time, walk-forward Rank-IC factor screening over 3-day
   and 5-day horizons. Overlapping forward labels use horizon-specific
   Newey-West HAC t-statistics. The thresholds are exploratory screens only;
   they are not confirmatory significance tests or probability calibration.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

SCHEMA_VERSION = "short-term-data-driven-v2"
MIN_HISTORY_BARS = 90
MIN_REALIZED_SAMPLES = 60
RANK_IC_SCREEN_MIN = 0.03
RANK_IC_SCREEN_ABS_HAC_T = 1.0
# Legacy constant name retained for downstream imports; this is only a screen.
SIGNIFICANCE_T_THRESHOLD = RANK_IC_SCREEN_ABS_HAC_T
OOS_WINDOW_DAYS = 60

FACTOR_META: tuple[tuple[str, str], ...] = (
    ("ret_3d", "3日涨跌幅"),
    ("ret_5d", "5日涨跌幅"),
    ("ma20_dist", "MA20乖离位置"),
    ("vol_ratio_5_20", "5日/20日量比"),
    ("close_pos_20d", "20日区间收盘位"),
    ("atr14_ratio", "14日波动振幅"),
)

REGIME_GUIDANCE = {
    "risk_on": ("进攻态", "大盘处于偏多环境，可重点观察板块共振与资金承接信号。"),
    "neutral": ("震荡态", "大盘震荡分化，短线宜重结构位置与量价承接，严控追高。"),
    "caution": ("谨慎态", "大盘偏谨慎，短线容错率下降，需提高安全边际并缩减仓位。"),
    "risk_off": ("防守态", "大盘偏空退潮，短线信号易失效，原则上以防守观望为主。"),
    "unknown": ("未知", "指数/市场环境数据未通过核验，本轮不生成方向判断；补齐可追溯指数日线后重新研判。"),
}


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _nonnegative_count(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0 or not number.is_integer():
        return None
    return int(number)


def _spearman_ic(
    x: np.ndarray,
    y: np.ndarray,
    *,
    hac_lag: int = 0,
) -> tuple[float | None, float | None, int]:
    mask = np.isfinite(x) & np.isfinite(y)
    n = int(mask.sum())
    if n < 20:
        return None, None, n
    xv = pd.Series(x[mask]).rank(method="average").to_numpy(dtype=float)
    yv = pd.Series(y[mask]).rank(method="average").to_numpy(dtype=float)
    x_std = float(np.std(xv))
    y_std = float(np.std(yv))
    if x_std <= 1e-12 or y_std <= 1e-12:
        return 0.0, 0.0, n
    ic = float(np.corrcoef(xv, yv)[0, 1])
    if not math.isfinite(ic):
        return None, None, n

    # OLS on ranks gives the Spearman correlation's zero-slope test. HAC is
    # needed because adjacent h-session forward returns share observations.
    design = np.column_stack((np.ones(n, dtype=float), xv - float(np.mean(xv))))
    centered_y = yv - float(np.mean(yv))
    try:
        beta, *_ = np.linalg.lstsq(design, centered_y, rcond=None)
        residual = centered_y - design @ beta
        scores = design * residual[:, None]
        meat = scores.T @ scores
        lag_count = min(max(0, int(hac_lag)), n - 1)
        for lag in range(1, lag_count + 1):
            weight = 1.0 - lag / (lag_count + 1.0)
            lag_covariance = scores[lag:].T @ scores[:-lag]
            meat += weight * (lag_covariance + lag_covariance.T)
        bread = np.linalg.inv(design.T @ design)
        covariance = bread @ meat @ bread
    except (np.linalg.LinAlgError, TypeError, ValueError, OverflowError):
        return ic, None, n

    degrees_of_freedom = n - design.shape[1]
    if degrees_of_freedom > 0:
        covariance *= n / degrees_of_freedom
    variance = float(covariance[1, 1])
    if not math.isfinite(variance) or variance < 0:
        return ic, None, n
    standard_error = math.sqrt(variance)
    slope = float(beta[1])
    if standard_error <= 1e-12:
        t_stat = 0.0 if abs(slope) <= 1e-12 else None
    else:
        t_stat = slope / standard_error
    return ic, t_stat if t_stat is None or math.isfinite(t_stat) else None, n


def _extract_ohlcv_frame(historical_data: Any) -> pd.DataFrame:
    if historical_data is None:
        return pd.DataFrame()
    if isinstance(historical_data, pd.DataFrame):
        df = historical_data.copy()
    elif isinstance(historical_data, list):
        df = pd.DataFrame(historical_data)
    else:
        return pd.DataFrame()
    if df.empty:
        return pd.DataFrame()

    date_col = next((c for c in ("timestamps", "date", "trade_date", "日期") if c in df.columns), None)
    if date_col is None:
        return pd.DataFrame()

    rename_map = {}
    for target, candidates in (
        ("open", ("open", "开盘")),
        ("high", ("high", "最高")),
        ("low", ("low", "最低")),
        ("close", ("close", "收盘")),
        ("volume", ("volume", "vol", "成交量")),
    ):
        found = next((c for c in candidates if c in df.columns), None)
        if found is None:
            return pd.DataFrame()
        rename_map[found] = target

    out = pd.DataFrame({
        "date": pd.to_datetime(df[date_col], errors="coerce").dt.strftime("%Y-%m-%d"),
        **{target: pd.to_numeric(df[src], errors="coerce") for src, target in rename_map.items()},
    })
    out = out.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    if out.empty or out["date"].duplicated().any():
        return pd.DataFrame()
    numeric = out[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
    if not np.isfinite(numeric).all():
        return pd.DataFrame()
    valid_ohlc = (
        (out["close"] > 0)
        & (out["high"] >= out[["open", "close", "low"]].max(axis=1))
        & (out["low"] <= out[["open", "close", "high"]].min(axis=1))
        & (out["volume"] >= 0)
    )
    if not bool(valid_ohlc.all()):
        return pd.DataFrame()
    out = out.sort_values("date").reset_index(drop=True)
    return out


def _compute_pit_features(df: pd.DataFrame) -> pd.DataFrame:
    """Strictly causal (t uses only <= t) daily features."""
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    vol = df["volume"].astype(float)
    prev_close = close.shift(1)

    ma20 = close.rolling(20, min_periods=20).mean()
    vol5 = vol.rolling(5, min_periods=5).mean()
    vol20 = vol.rolling(20, min_periods=20).mean()
    high20 = high.rolling(20, min_periods=20).max()
    low20 = low.rolling(20, min_periods=20).min()

    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    atr14 = tr.rolling(14, min_periods=14).mean()

    feat = pd.DataFrame(index=df.index)
    feat["ret_3d"] = close / close.shift(3) - 1.0
    feat["ret_5d"] = close / close.shift(5) - 1.0
    feat["ma20_dist"] = (close - ma20) / ma20.replace(0, np.nan)
    feat["vol_ratio_5_20"] = vol5 / vol20.replace(0, np.nan)
    feat["close_pos_20d"] = (close - low20) / (high20 - low20).replace(0, np.nan)
    feat["atr14_ratio"] = atr14 / close.replace(0, np.nan)
    return feat


def _fit_weights_on_slice(
    feat_slice: pd.DataFrame,
    fwd_slice: np.ndarray,
    *,
    horizon: int = 1,
    enable_fdr_experiment: bool = False,
) -> tuple[dict[str, float], dict[str, dict[str, Any]]]:
    """Screen Rank-IC weights with horizon-aware HAC; this is not confirmation.

    ``enable_fdr_experiment`` is an offline comparison switch. Production
    callers intentionally keep the default path and existing screen unchanged.
    """
    raw_stats: dict[str, dict[str, Any]] = {}
    raw_weights: dict[str, float] = {}
    raw_estimates: dict[str, tuple[float | None, float | None, int]] = {}
    factor_values: dict[str, np.ndarray] = {}
    for key, label in FACTOR_META:
        vals = feat_slice[key].to_numpy(dtype=float)
        hac_lag = max(0, int(horizon) - 1)
        ic, t_stat, n = _spearman_ic(vals, fwd_slice, hac_lag=hac_lag)
        raw_estimates[key] = (ic, t_stat, n)
        factor_values[key] = vals
        active = (
            ic is not None
            and t_stat is not None
            and n >= MIN_REALIZED_SAMPLES
            and abs(t_stat) >= RANK_IC_SCREEN_ABS_HAC_T
            and abs(ic) >= RANK_IC_SCREEN_MIN
        )
        signed_w = ic if active else 0.0
        raw_weights[key] = signed_w
        raw_stats[key] = {
            "key": key,
            "label": label,
            "rank_ic": round(ic, 4) if ic is not None else None,
            "t_stat": round(t_stat, 2) if t_stat is not None else None,
            "sample_n": n,
            "t_stat_method": "newey_west_rank_regression",
            "t_stat_hac_lag": hac_lag,
            "screen_is_confirmatory": False,
            "multiple_testing_corrected": False,
            "direction": ("正向 Rank IC" if ic > 0 else "负向 Rank IC") if (active and ic is not None) else "筛选未通过",
            "status": "active" if active else "noise_dropped",
        }

    if enable_fdr_experiment is True:
        # Reuse the six-factor BH implementation from the isolated D-batch
        # experiment. Importing it here keeps the default/production path
        # independent of that module.
        from analysis.d_batch_risk_shadow import _bh_adjust, _student_t_two_sided

        p_values = {
            key: (
                _student_t_two_sided(float(t_stat), n - 2)
                if t_stat is not None and n > 2 else None
            )
            for key, (_ic, t_stat, n) in raw_estimates.items()
        }
        q_values = _bh_adjust(p_values)
        experiment_active = {
            key for key, (ic, t_stat, n) in raw_estimates.items()
            if ic is not None and t_stat is not None
            and n >= MIN_REALIZED_SAMPLES
            and q_values.get(key) is not None and q_values[key] <= 0.20
            and abs(t_stat) >= 1.65 and abs(ic) >= 0.05
        }

        collinear_pruned: set[str] = set()
        if {"ret_3d", "ret_5d"}.issubset(experiment_active):
            ret3 = factor_values["ret_3d"]
            ret5 = factor_values["ret_5d"]
            paired = np.isfinite(ret3) & np.isfinite(ret5)
            if int(paired.sum()) >= 3:
                corr = float(np.corrcoef(ret3[paired], ret5[paired])[0, 1])
                if math.isfinite(corr) and abs(corr) > 0.75:
                    ret3_t = abs(raw_estimates["ret_3d"][1] or 0.0)
                    ret5_t = abs(raw_estimates["ret_5d"][1] or 0.0)
                    # Deterministic tie break retains ret_3d.
                    pruned_key = "ret_5d" if ret3_t >= ret5_t else "ret_3d"
                    experiment_active.discard(pruned_key)
                    collinear_pruned.add(pruned_key)

        for key, (ic, t_stat, _n) in raw_estimates.items():
            active = key in experiment_active
            raw_weights[key] = ic if active and ic is not None else 0.0
            stat = raw_stats[key]
            stat.update({
                "fdr_p_value": round(p_values[key], 8) if p_values[key] is not None else None,
                "fdr_q_value": round(q_values[key], 8) if q_values.get(key) is not None else None,
                "multiple_testing_corrected": True,
                "collinear_pruned": key in collinear_pruned,
                "experiment_id": "walk_forward_bh6_collinear_v1",
                "selection_contract": {
                    "factor_family_size": len(FACTOR_META),
                    "two_sided": True,
                    "bh_q_max": 0.20,
                    "abs_t_min": 1.65,
                    "abs_ic_min": 0.05,
                    "momentum_abs_corr_prune_above": 0.75,
                },
                "direction": (
                    ("正向 Rank IC" if ic > 0 else "负向 Rank IC")
                    if active and ic is not None else "筛选未通过"
                ),
                "status": (
                    "collinear_pruned" if key in collinear_pruned
                    else "active" if active else "noise_dropped"
                ),
            })

    abs_sum = sum(abs(v) for v in raw_weights.values())
    norm_weights = {
        key: (val / abs_sum if abs_sum > 1e-12 else 0.0)
        for key, val in raw_weights.items()
    }
    return norm_weights, raw_stats


def _weighted_composite_scores(
    features: pd.DataFrame,
    weights: dict[str, float],
    means: pd.Series,
    stds: pd.Series,
) -> np.ndarray:
    """Score rows with one fitted model, ignoring unavailable factors per row."""
    numerator = np.zeros(len(features), dtype=float)
    denominator = np.zeros(len(features), dtype=float)
    for key, _ in FACTOR_META:
        weight = _finite(weights.get(key)) or 0.0
        mean = _finite(means.get(key))
        scale = _finite(stds.get(key))
        if abs(weight) <= 1e-12 or mean is None or scale is None or scale <= 0:
            continue
        values = pd.to_numeric(features[key], errors="coerce").to_numpy(dtype=float)
        valid = np.isfinite(values)
        if not valid.any():
            continue
        z = np.clip((values[valid] - mean) / scale, -3.0, 3.0)
        numerator[valid] += weight * z
        denominator[valid] += abs(weight)
    scores = np.full(len(features), np.nan, dtype=float)
    valid = denominator > 1e-9
    scores[valid] = numerator[valid] / denominator[valid]
    return scores


def _calibrate_horizon(
    df: pd.DataFrame,
    feat: pd.DataFrame,
    horizon: int,
    *,
    data_source: str,
) -> dict[str, Any]:
    n_total = len(df)
    if n_total < MIN_HISTORY_BARS:
        return {
            "horizon_days": horizon,
            "status": "insufficient_history",
            "calibration_scope": "rank_ic_weight_screen_only",
            "probability_calibrated": False,
            "predictive_effect_confirmed": False,
            "reason": f"有效日线仅 {n_total} 根（至少需要 {MIN_HISTORY_BARS} 根才能进行滚动样本外筛选）",
            "data_source": data_source,
            "factors": [],
            "active_factor_count": 0,
            "composite_signal_z": None,
            "composite_percentile": None,
            "walk_forward_oos": None,
        }

    close = df["close"].to_numpy(dtype=float)
    fwd_ret = np.full(n_total, np.nan, dtype=float)
    fwd_ret[: n_total - horizon] = close[horizon:] / close[: n_total - horizon] - 1.0

    # Strictly realized training rows: j <= n_total - 1 - horizon (no look-ahead!)
    realized_end = n_total - horizon
    train_start = max(20, realized_end - 240)
    train_feat = feat.iloc[train_start:realized_end]
    train_fwd = fwd_ret[train_start:realized_end]

    norm_weights, factor_stats = _fit_weights_on_slice(
        train_feat, train_fwd, horizon=horizon,
    )

    # Standardize today's factor values strictly using training-window mean/std
    means = train_feat.mean(skipna=True)
    stds = train_feat.std(skipna=True).replace(0, np.nan)
    today_row = feat.iloc[-1]

    factors_out = []
    active_count = 0
    composite_z = 0.0
    used_abs_w = 0.0
    for key, _label in FACTOR_META:
        stat = dict(factor_stats[key])
        w = norm_weights[key]
        z_val = None
        if pd.notna(today_row[key]) and pd.notna(means[key]) and pd.notna(stds[key]):
            z_val = float(np.clip((today_row[key] - means[key]) / stds[key], -3.0, 3.0))
        stat["current_raw"] = round(float(today_row[key]), 4) if pd.notna(today_row[key]) else None
        stat["current_zscore"] = round(z_val, 2) if z_val is not None else None
        stat["weight_pct"] = round(abs(w) * 100.0, 1)
        stat["signed_weight"] = round(w, 4)
        if stat["status"] == "active":
            active_count += 1
            if z_val is not None:
                composite_z += w * z_val
                used_abs_w += abs(w)
        factors_out.append(stat)

    if active_count == 0 or used_abs_w <= 1e-9:
        composite_signal_z = None
        composite_percentile = None
    else:
        composite_signal_z = round(composite_z / used_abs_w, 3)
        # Historical composite series on training slice for empirical percentile
        z_frame = ((train_feat - means) / stds).clip(-3.0, 3.0)
        hist_comp = np.zeros(len(z_frame), dtype=float)
        for key, _ in FACTOR_META:
            w = norm_weights[key]
            if abs(w) > 1e-12:
                hist_comp += w * z_frame[key].fillna(0.0).to_numpy(dtype=float)
        hist_comp = hist_comp / used_abs_w
        composite_percentile = round(float(np.mean(hist_comp <= composite_signal_z) * 100.0), 1)

    # Strict Walk-Forward Out-of-Sample check over the last OOS_WINDOW_DAYS realized sessions
    oos_end = realized_end
    oos_start = max(train_start + MIN_REALIZED_SAMPLES + horizon, oos_end - OOS_WINDOW_DAYS)
    oos_preds: list[tuple[float, float, int]] = []
    # Re-estimate every 10 trading days strictly using data <= t - horizon
    cached_w: dict[str, float] | None = None
    cached_m: pd.Series | None = None
    cached_s: pd.Series | None = None
    cached_q_high: float | None = None
    cached_q_low: float | None = None
    for idx in range(oos_start, oos_end):
        if cached_w is None or (idx - oos_start) % 10 == 0:
            sub_end = idx - horizon + 1
            sub_start = max(20, sub_end - 240)
            if sub_end - sub_start < MIN_REALIZED_SAMPLES:
                continue
            sub_feat = feat.iloc[sub_start:sub_end]
            sub_fwd = fwd_ret[sub_start:sub_end]
            cached_w, _ = _fit_weights_on_slice(
                sub_feat, sub_fwd, horizon=horizon,
            )
            cached_m = sub_feat.mean(skipna=True)
            cached_s = sub_feat.std(skipna=True).replace(0, np.nan)
            train_scores = _weighted_composite_scores(
                sub_feat, cached_w, cached_m, cached_s,
            )
            train_valid = np.isfinite(train_scores) & np.isfinite(sub_fwd)
            if int(train_valid.sum()) >= MIN_REALIZED_SAMPLES:
                cached_q_high = float(np.quantile(train_scores[train_valid], 0.70))
                cached_q_low = float(np.quantile(train_scores[train_valid], 0.30))
            else:
                cached_q_high = cached_q_low = None
        if not cached_w or not any(abs(v) > 1e-12 for v in cached_w.values()):
            continue
        row = feat.iloc[idx]
        sig = 0.0
        w_sum = 0.0
        for key, _ in FACTOR_META:
            w = cached_w[key]
            if abs(w) > 1e-12 and pd.notna(row[key]) and pd.notna(cached_m[key]) and pd.notna(cached_s[key]):
                z = float(np.clip((row[key] - cached_m[key]) / cached_s[key], -3.0, 3.0))
                sig += w * z
                w_sum += abs(w)
        if w_sum > 1e-9 and math.isfinite(fwd_ret[idx]):
            signal = sig / w_sum
            # Bucket cutoffs come only from the current refit's matured training
            # window. Never use the realized OOS score distribution to define a
            # bucket that is later reported as if it were an ex-ante rule.
            bucket = 0
            if cached_q_high is not None and cached_q_low is not None:
                if signal >= cached_q_high and signal > cached_q_low:
                    bucket = 1
                elif signal <= cached_q_low and signal < cached_q_high:
                    bucket = -1
            oos_preds.append((signal, float(fwd_ret[idx]), bucket))

    walk_forward_oos = None
    if len(oos_preds) >= 15:
        sigs = np.array([p[0] for p in oos_preds], dtype=float)
        rets = np.array([p[1] for p in oos_preds], dtype=float)
        buckets = np.array([p[2] for p in oos_preds], dtype=int)
        top_rets = rets[buckets == 1]
        bot_rets = rets[buckets == -1]
        pos_top = top_rets[top_rets > 0]
        neg_top = top_rets[top_rets < 0]
        payoff = (
            round(float(pos_top.mean() / abs(neg_top.mean())), 2)
            if len(pos_top) > 0 and len(neg_top) > 0
            else None
        )
        oos_ic, oos_ic_t, _ = _spearman_ic(
            sigs, rets, hac_lag=max(0, horizon - 1),
        )
        up_cnt = int(np.sum(rets > 0.005))
        down_cnt = int(np.sum(rets < -0.005))
        flat_cnt = int(len(rets) - up_cnt - down_cnt)
        metrics_complete = oos_ic is not None and len(top_rets) > 0 and len(bot_rets) > 0
        walk_forward_oos = {
            "oos_days": len(oos_preds),
            "oos_rank_ic": round(oos_ic, 4) if oos_ic is not None else None,
            "oos_rank_ic_hac_t_stat": round(oos_ic_t, 2) if oos_ic_t is not None else None,
            "oos_ic_method": "newey_west_rank_regression",
            "oos_ic_hac_lag": max(0, horizon - 1),
            "oos_effect_confirmed": False,
            "up_count": up_cnt,
            "down_count": down_cnt,
            "flat_count": flat_cnt,
            "up_rate_pct": round(up_cnt / len(rets) * 100.0, 1),
            "down_rate_pct": round(down_cnt / len(rets) * 100.0, 1),
            "flat_rate_pct": round(flat_cnt / len(rets) * 100.0, 1),
            "top_bucket_count": int(len(top_rets)),
            "bottom_bucket_count": int(len(bot_rets)),
            "top_bucket_win_rate_pct": round(float(np.mean(top_rets > 0) * 100.0), 1) if len(top_rets) else None,
            "top_bucket_avg_return_pct": round(float(np.mean(top_rets) * 100.0), 2) if len(top_rets) else None,
            "bottom_bucket_avg_return_pct": round(float(np.mean(bot_rets) * 100.0), 2) if len(bot_rets) else None,
            "spread_pct": (
                round(float((np.mean(top_rets) - np.mean(bot_rets)) * 100.0), 2)
                if len(top_rets) and len(bot_rets) else None
            ),
            "payoff_ratio": payoff,
            "validation_status": (
                "walk_forward_pit_verified" if metrics_complete
                else "walk_forward_metrics_incomplete"
            ),
            "validation_scope": "mature_labels_used_for_each_walk_forward_fit; descriptive_metrics_only",
            "bucket_threshold_source": "per_refit_matured_training_window_70_30_quantiles",
            "bucket_threshold_oos_leakage": False,
            "bucket_status": "available" if len(top_rets) and len(bot_rets) else "insufficient_ex_ante_bucket_observations",
            "multiple_testing_corrected": False,
        }

    return {
        "horizon_days": horizon,
        # Keep the legacy status value for callers; the explicit scope below
        # prevents this weight screen from being mistaken for probability calibration.
        "status": "calibrated" if active_count > 0 else "no_significant_edge",
        "calibration_scope": "rank_ic_weight_screen_only",
        "probability_calibrated": False,
        "predictive_effect_confirmed": False,
        "multiple_testing_corrected": False,
        "data_source": data_source,
        "date_range": {
            "train_start": str(df["date"].iloc[train_start]),
            "train_end": str(df["date"].iloc[realized_end - 1]),
            "as_of": str(df["date"].iloc[-1]),
            "realized_samples": int(realized_end - train_start),
        },
        "factors": factors_out,
        "active_factor_count": active_count,
        "composite_signal_z": composite_signal_z,
        "composite_percentile": composite_percentile,
        "walk_forward_oos": walk_forward_oos,
    }


def build_short_term_data_driven_review(
    *,
    stock_code: str,
    stock_name: str = "",
    historical_data: Any = None,
    historical_source: str = "unknown",
    historical_data_status: dict[str, Any] | None = None,
    score_data: dict | None = None,
    decision_assessment: dict | None = None,
    health_indicators: dict | None = None,
    unlock_supply: dict | None = None,
    market_pulse: dict | None = None,
) -> dict[str, Any]:
    """Build the 3-layer data-driven 1-5 day short-term review payload."""
    score_data = score_data if isinstance(score_data, dict) else {}
    details = score_data.get("details") if isinstance(score_data.get("details"), dict) else {}
    decision_assessment = decision_assessment if isinstance(decision_assessment, dict) else {}
    health_indicators = health_indicators if isinstance(health_indicators, dict) else {}
    unlock_supply = unlock_supply if isinstance(unlock_supply, dict) else {}
    market_pulse = market_pulse if isinstance(market_pulse, dict) else {}
    historical_data_status = (
        historical_data_status if isinstance(historical_data_status, dict) else {}
    )

    # ---------------- Layer 1: Hard Redline Gates ----------------
    gates: list[dict[str, Any]] = []
    short_heat = decision_assessment.get("short_heat") if isinstance(decision_assessment.get("short_heat"), dict) else {}
    if not short_heat:
        # The retired weighted assessment must not be required to provide a
        # heat/fade veto. Derive it from the observed component payload itself.
        try:
            from analysis.short_heat_assessment import assess_short_heat

            short_heat = assess_short_heat(score_data)
        except Exception:  # noqa: BLE001 — inability to calculate is not a pass
            short_heat = {}
    heat_level = str(short_heat.get("level") or "")
    chase_triggered = bool((short_heat.get("chase_high_guard") or {}).get("triggered"))
    short_heat_available = short_heat.get("available") is True
    if heat_level in {"退潮高风险", "重复高开低走风险"} or chase_triggered:
        gates.append({
            "id": "short_heat_fade",
            "label": "高位退潮 / 防追高红线",
            "status": "block",
            "evidence_status": "verified",
            "detail": short_heat.get("block_reason") or short_heat.get("summary") or f"触发 {heat_level}",
        })
    elif short_heat_available:
        gates.append({
            "id": "short_heat_fade",
            "label": "高位退潮 / 防追高红线",
            "status": "pass",
            "evidence_status": "verified",
            "detail": f"当前短线热度：{heat_level}，已检查且未触发退潮/追高红线。",
        })
    else:
        gates.append({
            "id": "short_heat_fade",
            "label": "高位退潮 / 防追高红线",
            "status": "warn",
            "evidence_status": "missing",
            "detail": (
                f"{short_heat.get('summary')}；短线热度证据不完整，保持待核验，不视为通过。"
                if short_heat.get("summary")
                else "短线热度输入缺失或无法核验；保持待核验，不视为通过。"
            ),
        })

    avg_amount_wan = _finite(
        health_indicators.get("avg_amount_20d_wan")
        if health_indicators.get("avg_amount_20d_wan") is not None
        else health_indicators.get("average_amount_20d_wan")
    )
    liquidity_status = str(health_indicators.get("liquidity_data_status") or "unknown").strip().lower()
    amount_evidence = str(health_indicators.get("liquidity_amount_evidence_status") or "missing").strip().lower()
    turnover_evidence = str(health_indicators.get("liquidity_turnover_evidence_status") or "missing").strip().lower()
    amount_count = _nonnegative_count(health_indicators.get("liquidity_amount_observation_count"))
    turnover_count = _nonnegative_count(health_indicators.get("liquidity_turnover_observation_count"))
    # This rule is defined on a fixed 20-session window. A caller cannot
    # lower the evidence contract by passing a smaller required count.
    required_count = 20
    liquidity_missing = health_indicators.get("liquidity_missing_inputs")
    liquidity_missing = [str(item) for item in liquidity_missing if str(item).strip()] if isinstance(liquidity_missing, list) else []
    amount_verified = amount_evidence == "verified"
    liquidity_complete = (
        liquidity_status == "available"
        and amount_verified
        and turnover_evidence == "verified"
        and amount_count == required_count
        and turnover_count == required_count
    )
    amount_window_complete = amount_verified and amount_count == required_count
    if amount_window_complete and avg_amount_wan is not None and avg_amount_wan < 5000.0:
        gates.append({
            "id": "liquidity_floor",
            "label": "短线流动性红线",
            "status": "block",
            "evidence_status": "verified",
            "detail": f"已核验20日均成交额 {avg_amount_wan:.0f} 万元 < 5,000 万元，短线进出冲击风险高。",
        })
    elif liquidity_complete and avg_amount_wan is not None:
        gates.append({
            "id": "liquidity_floor",
            "label": "短线流动性红线",
            "status": "pass",
            "evidence_status": "verified",
            "detail": f"20日均成交额 {avg_amount_wan / 1e4:.2f} 亿元且成交额、换手率均有完整 {required_count}/{required_count} 日证据，满足短线流动性底线。",
        })
    else:
        amount_note = (
            f"成交额均值 {avg_amount_wan / 1e4:.2f} 亿元已达金额底线"
            if amount_window_complete and avg_amount_wan is not None
            else "20日均成交额未完整核验"
        )
        incomplete_components = []
        if amount_count != required_count or amount_evidence != "verified":
            incomplete_components.append(f"成交额 {amount_count}/{required_count} 日")
        if turnover_count != required_count or turnover_evidence != "verified":
            incomplete_components.append(f"换手率 {turnover_count}/{required_count} 日")
        turnover_note = "、".join(incomplete_components) or "组件状态未核验"
        missing_note = f"；缺项：{'、'.join(liquidity_missing)}" if liquidity_missing else ""
        gates.append({
            "id": "liquidity_floor",
            "label": "短线流动性红线",
            "status": "warn",
            "evidence_status": "missing",
            "detail": f"{amount_note}，但流动性完整证据不足（{turnover_note}），保持待核验，不视为通过{missing_note}。",
        })

    unlock_upcoming = _nonnegative_count(unlock_supply.get("upcoming_count")) if isinstance(unlock_supply, dict) else None
    unlock_ratio = (
        _finite(unlock_supply.get("window_max_unlock_ratio"))
        if isinstance(unlock_supply, dict) else None
    )
    unlock_verified = (
        unlock_supply.get("status") == "available"
        and str(unlock_supply.get("completeness_status") or "")
            in {"verified_upcoming", "verified_empty"}
    )
    if (unlock_verified and unlock_upcoming is not None and unlock_upcoming > 0
            and unlock_ratio is not None and unlock_ratio >= 2.0):
        gates.append({
            "id": "unlock_supply",
            "label": "未来解禁供给红线",
            "status": "block",
            "evidence_status": "verified",
            "detail": (
                f"来源全量未来排期有 {unlock_upcoming} 笔限售解禁；最大单笔 "
                f"{unlock_ratio:.2f}%（{unlock_supply.get('window_max_unlock_date') or '日期未知'}）>= 2%。"
            ),
        })
    elif (unlock_verified and unlock_upcoming is not None and unlock_upcoming > 0
          and unlock_ratio is not None):
        gates.append({
            "id": "unlock_supply",
            "label": "未来解禁供给红线",
            "status": "warn",
            "evidence_status": "verified",
            "detail": f"来源全量未来排期有 {unlock_upcoming} 笔限售解禁，最大单笔 {unlock_ratio:.2f}%；保留供给风险提醒。",
        })
    elif (unlock_upcoming == 0
          and unlock_supply.get("status") == "available"
          and str(unlock_supply.get("completeness_status") or "") == "verified_empty"):
        gates.append({
            "id": "unlock_supply",
            "label": "未来解禁供给红线",
            "status": "pass",
            "evidence_status": "verified",
            "detail": f"已核验来源全量未来排期无解禁记录（快照 {unlock_supply.get('as_of_date') or '本地'}）。",
        })
    else:
        gates.append({
            "id": "unlock_supply",
            "label": "未来解禁供给红线",
            "status": "warn",
            "evidence_status": "missing",
            "detail": "限售解禁本地快照未覆盖，需人工核查公告。",
        })

    is_st = "ST" in str(stock_name or "").upper()
    fin_quality = (details.get("fundamental") or {}).get("financial_quality") or {}
    if is_st:
        gates.append({
            "id": "fundamental_mine",
            "label": "基本面 / 财务排雷红线",
            "status": "block",
            "evidence_status": "verified",
            "detail": "ST / 退市警示标的，短线排雷红线直接拦截。",
        })
    elif fin_quality.get("status") == "review":
        gates.append({
            "id": "fundamental_mine",
            "label": "基本面 / 财务排雷红线",
            "status": "warn",
            "evidence_status": "verified",
            "detail": "同报告期正利润伴随负经营现金流，触发财务质量预警。",
        })
    elif (
        fin_quality.get("status") == "checked"
        and str(fin_quality.get("report_date") or "").strip()
        and str(fin_quality.get("report_date") or "").strip()
            == str(fin_quality.get("cash_flow_report_date") or "").strip()
        and _finite(fin_quality.get("net_profit_yi")) is not None
        and _finite(fin_quality.get("operating_cash_flow_yi")) is not None
    ):
        gates.append({
            "id": "fundamental_mine",
            "label": "基本面 / 财务排雷红线",
            "status": "pass",
            "evidence_status": "verified",
            "detail": f"已核验 {fin_quality.get('report_date')} 同期利润与经营现金流，未触发本项背离规则（不代表全面财务审计）。",
        })
    else:
        gates.append({
            "id": "fundamental_mine",
            "label": "基本面 / 财务排雷红线",
            "status": "warn",
            "evidence_status": "missing",
            "detail": "同报告期利润与经营现金流证据不完整；保持待核验，不视为通过。",
        })

    blocked_reasons = [g["detail"] for g in gates if g["status"] == "block"]
    warn_reasons = [g["detail"] for g in gates if g["status"] == "warn"]

    # ---------------- Layer 2: 5 Independent Orthogonal Panels ----------------
    regime_code = str(market_pulse.get("regime") or "unknown").strip().lower()
    regime_label, regime_guidance = REGIME_GUIDANCE.get(regime_code, REGIME_GUIDANCE["unknown"])

    sentiment_det = details.get("sentiment") if isinstance(details.get("sentiment"), dict) else {}
    cap_flow = sentiment_det.get("capital_flow") if isinstance(sentiment_det.get("capital_flow"), dict) else {}
    main_inflow = _finite(cap_flow.get("main_inflow"))
    sector_det = details.get("sector") if isinstance(details.get("sector"), dict) else {}
    sector_ctx = score_data.get("sector_context") if isinstance(score_data.get("sector_context"), dict) else {}
    sector_avail = bool(sector_det.get("available") or sector_ctx.get("available"))
    sector_name = sector_det.get("sector_name") or sector_det.get("sector") or sector_ctx.get("name")
    sector_chg = _finite(
        sector_det.get("sector_change_pct")
        if sector_det.get("sector_change_pct") is not None
        else (sector_det.get("change_pct") if sector_det.get("change_pct") is not None else sector_ctx.get("change_pct"))
    )
    sector_as_of = sector_det.get("data_as_of") or sector_det.get("as_of") or sector_ctx.get("as_of")
    sector_src = sector_det.get("data_source") or sector_ctx.get("source")
    events_det = details.get("events") if isinstance(details.get("events"), dict) else {}
    event_summary = events_det.get("summary") if isinstance(events_det.get("summary"), dict) else {}
    event_status = str(events_det.get("status") or "").strip().lower()
    event_available = (
        events_det.get("available") is True
        and event_status in {"available", "verified_neutral"}
        and str(events_det.get("availability") or "").lower() != "blocked"
    )
    pos_ev = _nonnegative_count(event_summary.get("total_positive_events"))
    neg_ev = _nonnegative_count(event_summary.get("total_negative_events"))
    event_input_count = _nonnegative_count(events_det.get("input_record_count"))
    event_counts_verified = pos_ev is not None and neg_ev is not None

    if event_available and event_counts_verified and (pos_ev > 0 or neg_ev > 0):
        catalyst_state = "triggered"
        catalyst_text = f"触发硬催化：偏多事件 {pos_ev} 条 / 偏空事件 {neg_ev} 条（建议结合原文核对）。"
    elif (event_available and event_counts_verified and pos_ev == 0 and neg_ev == 0
          and event_input_count is not None and event_input_count > 0):
        catalyst_state = "idle_zero_weight"
        catalyst_text = f"已核验 {event_input_count} 条输入材料，未发现方向性硬催化；本项按事件触发制保持 0 权重。"
    else:
        catalyst_state = "unavailable"
        catalyst_text = str(
            events_det.get("unavailable_reason")
            or events_det.get("reason_code")
            or "公告/资讯输入未完成核验；事件状态保持未知，不把缺失解释为零事件。"
        )

    # ---------------- Layer 3: Walk-Forward research diagnostics ----------------
    df = _extract_ohlcv_frame(historical_data)
    feat = _compute_pit_features(df) if not df.empty else pd.DataFrame()
    cal_3d = _calibrate_horizon(df, feat, 3, data_source=historical_source)
    cal_5d = _calibrate_horizon(df, feat, 5, data_source=historical_source)

    primary = cal_5d if cal_5d.get("active_factor_count", 0) > 0 else cal_3d
    pct = primary.get("composite_percentile")
    oos = primary.get("walk_forward_oos") if isinstance(primary.get("walk_forward_oos"), dict) else None
    if blocked_reasons:
        stance_code = "blocked"
        stance_label = "风险红线拦截"
        stance_note = "；".join(blocked_reasons)
    else:
        stance_code = "risk_observation"
        stance_label = "风险观察 · 不输出方向结论"
        stance_note = (
            "本模块仅负责硬红线、短线热度、资金流代理、板块状态与事件观察；"
            "单股量价因子及其 Rank IC 仅作研究诊断，不参与方向判断、横截面选股或推荐准入。"
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "mode_label": "短线风险观察 · 单股因子仅作研究诊断",
        "role_contract": {
            "role": "risk_observation_only",
            "directional_output": False,
            "selection_or_recommendation_input": False,
            "direction_model_owner": "research/knowledge_graph P0/T4",
        },
        "code": str(stock_code),
        "name": str(stock_name or ""),
        "input_data": {
            "status": "available" if not df.empty else "unavailable",
            "source": historical_source,
            "bar_count": int(len(df)),
            "data_as_of": str(df["date"].iloc[-1]) if not df.empty else None,
            "reason": (
                None if not df.empty else
                str(historical_data_status.get("reason")
                    or "缺少本地已核验的前复权日线")
            ),
            "reason_code": historical_data_status.get("reason_code"),
            "adjustment_mode": historical_data_status.get("adjustment_mode"),
            "basis_reference": historical_data_status.get("basis_reference"),
            "basis_reference_status": historical_data_status.get("basis_reference_status"),
            "adjustment_anchor_date": historical_data_status.get("adjustment_anchor_date"),
            "verification": historical_data_status.get("verification"),
            "verified_contract": historical_data_status.get("verified_contract") is True,
            "coverage_status": historical_data_status.get("coverage_status"),
            "bar_count": int(len(df)),
        },
        "redline_gates": {
            "blocked": bool(blocked_reasons),
            "block_count": len(blocked_reasons),
            "warn_count": len(warn_reasons),
            "items": gates,
        },
        "regime": {
            "code": regime_code,
            "label": regime_label,
            "guidance": regime_guidance,
        },
        "independent_signals": {
            "capital_flow": {
                "available": main_inflow is not None,
                "main_inflow_cny": main_inflow,
                "as_of": cap_flow.get("date"),
                "source": cap_flow.get("data_source"),
                "summary": (
                    f"订单规模资金流代理净流入 {main_inflow / 1e4:+.2f} 万元（{cap_flow.get('date') or '日期未知'}）"
                    if main_inflow is not None else "订单规模资金流代理缺失（不补中性分）"
                ),
            },
            "sector_state": {
                "available": sector_avail,
                "sector_name": sector_name,
                "change_pct": sector_chg,
                "as_of": sector_as_of,
                "source": sector_src,
                "summary": (
                    f"{sector_name or '所属板块'} {sector_chg:+.2f}%"
                    if sector_avail and sector_chg is not None
                    else (f"{sector_name}（涨跌幅未记录）" if sector_avail and sector_name else "板块温度数据不可用")
                ),
            },
            "event_catalyst": {
                "available": catalyst_state in {"triggered", "idle_zero_weight"},
                "status": catalyst_state,
                "positive_count": pos_ev if event_available and event_counts_verified else None,
                "negative_count": neg_ev if event_available and event_counts_verified else None,
                "input_record_count": event_input_count if event_available else None,
                "data_as_of": events_det.get("data_as_of") or events_det.get("news_input_as_of"),
                "source": events_det.get("data_source") or events_det.get("news_input_source"),
                "summary": catalyst_text,
            },
        },
        "calibration": {
            "primary_horizon": f"{primary['horizon_days']}d",
            "3d": cal_3d,
            "5d": cal_5d,
        },
        "action_summary": {
            "code": stance_code,
            "label": stance_label,
            "note": stance_note,
            "directional_output": False,
            "disclaimer": "因子权重来自探索性 Rank-IC 筛选，样本外指标为描述性结果；非上涨概率、非正式效果确认或交易回测，不构成收益承诺。",
        },
    }
