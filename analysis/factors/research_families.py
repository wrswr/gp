"""Isolated, point-in-time candidate factor families for multi-stock research.

These features are research-only. They do not extend ``daily-p0-v1`` or feed
production scoring. A known, date-anchored QFQ input contract is required before
any stock feature is exposed; amount/volume and breadth families also fail
closed when their own data contracts are missing.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
import math
import re
from statistics import mean
from typing import Any

from analysis.factors.daily_structure import compute_daily_structure_factors


FACTOR_FAMILY_SCHEMA_VERSION = "lumo-research-factor-families-v1"
FACTOR_FAMILY_VERSION = "p0-family-candidates-v1"
_EPS = 1e-12
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value.strip().lower()))


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _day(value: Any) -> str | None:
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        text = text[:10]
        try:
            from datetime import date
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    return None


def _normalize_bars(rows: Any, *, require_amount: bool = False) -> tuple[list[dict[str, Any]], str | None]:
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)) or not rows:
        return [], "bars_missing"
    out: list[dict[str, Any]] = []
    previous = ""
    for row in rows:
        if not isinstance(row, Mapping):
            return [], "bar_not_object"
        day = _day(row.get("date") or row.get("trade_date") or row.get("ts"))
        values = {key: _finite(row.get(key)) for key in ("open", "high", "low", "close", "volume", "amount")}
        if day is None:
            return [], "bar_date_invalid"
        if day <= previous:
            return [], "bars_not_strictly_ascending"
        previous = day
        if any(values[key] is None or values[key] <= 0 for key in ("open", "high", "low", "close")):
            return [], "ohlc_nonpositive_or_nonfinite"
        if values["high"] < max(values["open"], values["close"], values["low"]):
            return [], "ohlc_high_inconsistent"
        if values["low"] > min(values["open"], values["close"], values["high"]):
            return [], "ohlc_low_inconsistent"
        if values["volume"] is not None and values["volume"] < 0:
            return [], "volume_negative"
        if require_amount and (values["amount"] is None or values["amount"] <= 0):
            return [], "amount_missing_or_nonpositive"
        out.append({"date": day, **values})
    return out, None


def _validate_qfq_contract(contract: Any, data_as_of: str) -> list[str]:
    if not isinstance(contract, Mapping):
        return ["qfq_contract_missing"]
    reasons: list[str] = []
    if str(contract.get("adjustment_mode") or "").lower() != "qfq":
        reasons.append("adjustment_mode_not_qfq")
    if str(contract.get("basis_reference_status") or "").lower() != "known":
        reasons.append("qfq_basis_not_known")
    expected_anchor = f"front_adjusted_as_of_{data_as_of}"
    if str(contract.get("basis_reference") or "") != expected_anchor:
        reasons.append("qfq_anchor_not_equal_to_feature_date")
    if str(contract.get("data_as_of") or "")[:10] != data_as_of:
        reasons.append("contract_data_as_of_mismatch")
    if not (str(contract.get("source") or "").strip() or str(contract.get("provider") or "").strip()):
        reasons.append("qfq_source_binding_missing")
    return reasons


def _returns(bars: list[dict[str, Any]]) -> list[tuple[str, float]]:
    return [
        (bars[i]["date"], bars[i]["close"] / bars[i - 1]["close"] - 1.0)
        for i in range(1, len(bars))
    ]


def _beta_relative_strength(
    stock: list[dict[str, Any]], benchmark: list[dict[str, Any]] | None,
) -> dict[str, float | None]:
    out: dict[str, float | None] = {
        "beta_60_market": None,
        "excess_return_20d_market_beta": None,
    }
    if not benchmark or len(stock) < 21:
        return out
    stock_ret = dict(_returns(stock))
    market_ret = dict(_returns(benchmark))
    aligned = [(d, stock_ret[d], market_ret[d]) for d in sorted(stock_ret.keys() & market_ret.keys())]
    recent = aligned[-60:]
    if len(recent) < 40:
        return out
    ys = [item[1] for item in recent]
    xs = [item[2] for item in recent]
    mx, my = mean(xs), mean(ys)
    var_x = math.fsum((x - mx) ** 2 for x in xs)
    if var_x <= _EPS:
        return out
    beta = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var_x
    out["beta_60_market"] = beta
    s20 = stock[-1]["close"] / stock[-21]["close"] - 1.0
    market_by_day = {row["date"]: row["close"] for row in benchmark}
    start = stock[-21]["date"]
    end = stock[-1]["date"]
    if start in market_by_day and end in market_by_day and market_by_day[start] > 0:
        m20 = market_by_day[end] / market_by_day[start] - 1.0
        out["excess_return_20d_market_beta"] = s20 - beta * m20
    return out


def _correlation(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    mx, my = mean(xs), mean(ys)
    vx = math.fsum((x - mx) ** 2 for x in xs)
    vy = math.fsum((y - my) ** 2 for y in ys)
    if vx <= _EPS or vy <= _EPS:
        return None
    return math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(vx * vy)


def _microstructure(stock: list[dict[str, Any]], units: Mapping[str, Any] | None) -> tuple[dict[str, float | None], str | None]:
    result = {
        "return_log_volume_change_corr_20d": None,
        "amihud_20d_cny_inverse": None,
        "signed_volume_imbalance_5d": None,
        "signed_volume_imbalance_20d": None,
    }
    if (not isinstance(units, Mapping) or units.get("verified") is not True
            or not str(units.get("source_id") or "").strip()
            or not str(units.get("contract_version") or "").strip()
            or units.get("volume") != "shares" or units.get("amount") != "CNY"):
        return result, "volume_amount_unit_contract_missing"
    if len(stock) < 21:
        return result, "history_under_21_bars"
    rows = stock[-21:]
    ret = [rows[i]["close"] / rows[i - 1]["close"] - 1.0 for i in range(1, len(rows))]
    volumes = [row["volume"] for row in rows]
    amounts = [row["amount"] for row in rows]
    if any(v is None or v <= 0 for v in volumes):
        return result, "volume_missing_or_nonpositive"
    if any(a is None or a <= 0 for a in amounts):
        return result, "amount_missing_or_nonpositive"
    dv = [math.log(volumes[i] / volumes[i - 1]) for i in range(1, len(volumes))]
    result["return_log_volume_change_corr_20d"] = _correlation(ret, dv)
    result["amihud_20d_cny_inverse"] = mean(abs(r) / a for r, a in zip(ret, amounts[1:]))

    def imbalance(n: int) -> float:
        rv, vv = ret[-n:], volumes[-n:]
        return math.fsum((1.0 if r > 0 else -1.0 if r < 0 else 0.0) * v for r, v in zip(rv, vv)) / math.fsum(vv)

    result["signed_volume_imbalance_5d"] = imbalance(5)
    result["signed_volume_imbalance_20d"] = imbalance(20)
    return result, None


def _volume_profile(stock: list[dict[str, Any]], window: int, bins: int = 24) -> dict[str, float | None]:
    out = {f"volume_profile_{window}d_poc_distance_pct": None,
           f"volume_profile_{window}d_value_area_width_pct": None}
    if len(stock) < window:
        return out
    rows = stock[-window:]
    if any(row["volume"] is None or row["volume"] <= 0 for row in rows):
        return out
    low, high = min(r["low"] for r in rows), max(r["high"] for r in rows)
    if high <= low:
        out[f"volume_profile_{window}d_poc_distance_pct"] = 0.0
        out[f"volume_profile_{window}d_value_area_width_pct"] = 0.0
        return out
    step = (high - low) / bins
    weights = [0.0] * bins
    for row in rows:
        left = max(0, min(bins - 1, int((row["low"] - low) / step)))
        right = max(0, min(bins - 1, int((row["high"] - low) / step)))
        touched = max(1, right - left + 1)
        share = row["volume"] / touched
        for idx in range(left, right + 1):
            weights[idx] += share
    total = math.fsum(weights)
    if total <= 0:
        return out
    max_weight = max(weights)
    candidates = [i for i, weight in enumerate(weights) if weight == max_weight]
    mean_close = mean(row["close"] for row in rows)
    poc_idx = min(candidates, key=lambda i: abs(low + (i + 0.5) * step - mean_close))
    lo_idx = hi_idx = poc_idx
    covered = weights[poc_idx]
    target = total * 0.70
    while covered < target and (lo_idx > 0 or hi_idx < bins - 1):
        left_weight = weights[lo_idx - 1] if lo_idx > 0 else -1.0
        right_weight = weights[hi_idx + 1] if hi_idx < bins - 1 else -1.0
        if right_weight >= left_weight and hi_idx < bins - 1:
            hi_idx += 1
            covered += weights[hi_idx]
        elif lo_idx > 0:
            lo_idx -= 1
            covered += weights[lo_idx]
        else:
            break
    poc = low + (poc_idx + 0.5) * step
    va_low, va_high = low + lo_idx * step, low + (hi_idx + 1) * step
    close = rows[-1]["close"]
    out[f"volume_profile_{window}d_poc_distance_pct"] = (close / poc - 1.0) * 100.0
    out[f"volume_profile_{window}d_value_area_width_pct"] = (va_high / va_low - 1.0) * 100.0
    return out


def _adx14(bars: list[dict[str, Any]], period: int = 14) -> float | None:
    if len(bars) < period * 2:
        return None
    trs: list[float] = []
    plus: list[float] = []
    minus: list[float] = []
    for prev, cur in zip(bars, bars[1:]):
        up, down = cur["high"] - prev["high"], prev["low"] - cur["low"]
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)
        trs.append(max(cur["high"] - cur["low"], abs(cur["high"] - prev["close"]), abs(cur["low"] - prev["close"])))
    dx: list[float] = []
    tr_sum = math.fsum(trs[:period])
    plus_sum = math.fsum(plus[:period])
    minus_sum = math.fsum(minus[:period])
    for end in range(period - 1, len(trs)):
        if end >= period:
            tr_sum = tr_sum - tr_sum / period + trs[end]
            plus_sum = plus_sum - plus_sum / period + plus[end]
            minus_sum = minus_sum - minus_sum / period + minus[end]
        if tr_sum <= _EPS:
            continue
        pdi = 100.0 * plus_sum / tr_sum
        mdi = 100.0 * minus_sum / tr_sum
        denominator = pdi + mdi
        dx.append(100.0 * abs(pdi - mdi) / denominator if denominator > _EPS else 0.0)
    if len(dx) < period:
        return None
    adx = mean(dx[:period])
    for value in dx[period:]:
        adx = ((period - 1) * adx + value) / period
    return adx


def _regime(
    market: list[dict[str, Any]] | None,
    breadth: Mapping[str, Any] | None,
    market_contract: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], str | None]:
    out: dict[str, Any] = {"market_adx14": None, "market_return_20d": None,
                           "market_volatility_20d": None, "market_volatility_percentile_252d": None,
                           "breadth_positive_return_share": None, "regime": None}
    if not market or len(market) < 60:
        return out, "market_history_under_60_bars"
    bars, error = _normalize_bars(market)
    if error:
        return out, f"market_{error}"
    if (not isinstance(market_contract, Mapping) or market_contract.get("pit_verified") is not True
            or _day(market_contract.get("as_of")) != bars[-1]["date"]
            or not str(market_contract.get("source_id") or "").strip()
            or not str(market_contract.get("source_contract_id") or "").strip()):
        return out, "market_pit_contract_missing_or_mismatched"
    out["market_adx14"] = _adx14(bars)
    returns = [row["close"] / bars[i - 1]["close"] - 1.0 for i, row in enumerate(bars) if i > 0]
    if len(bars) >= 21:
        out["market_return_20d"] = bars[-1]["close"] / bars[-21]["close"] - 1.0
        window = returns[-20:]
        m = mean(window)
        vol_now = math.sqrt(math.fsum((x - m) ** 2 for x in window) / (len(window) - 1))
        out["market_volatility_20d"] = vol_now
        vols: list[float] = []
        max_end = len(bars) - 1
        start_end = max(20, max_end - 251)
        for end in range(start_end, max_end + 1):
            sample = [bars[j]["close"] / bars[j - 1]["close"] - 1.0 for j in range(end - 19, end + 1)]
            avg = mean(sample)
            vols.append(math.sqrt(math.fsum((x - avg) ** 2 for x in sample) / (len(sample) - 1)))
        if len(vols) >= 40:
            out["market_volatility_percentile_252d"] = sum(x <= vol_now for x in vols) / len(vols)
    if out["market_volatility_percentile_252d"] is None:
        return out, "market_volatility_history_under_40_windows"
    if not isinstance(breadth, Mapping):
        return out, "pit_breadth_missing"
    as_of = _day(breadth.get("as_of"))
    expected, observed = breadth.get("expected_members"), breadth.get("observed_members")
    share = _finite(breadth.get("positive_return_share"))
    if (breadth.get("pit_verified") is not True or as_of != bars[-1]["date"]
            or not _valid_sha256(breadth.get("snapshot_sha256"))
            or isinstance(expected, bool) or not isinstance(expected, int) or expected < 1
            or isinstance(observed, bool) or not isinstance(observed, int) or observed != expected
            or share is None or not 0.0 <= share <= 1.0):
        return out, "pit_breadth_incomplete_or_unverified"
    out["breadth_positive_return_share"] = share
    adx, mret = out["market_adx14"], out["market_return_20d"]
    if adx is None or mret is None:
        return out, "market_regime_features_unavailable"
    if adx >= 25.0 and mret > 0 and share >= 0.55:
        out["regime"] = "trend_up"
    elif adx >= 25.0 and mret < 0 and share <= 0.45:
        out["regime"] = "trend_down"
    else:
        out["regime"] = "range_or_mixed"
    return out, None


def _shape(stock: list[dict[str, Any]]) -> tuple[dict[str, float | None], str | None]:
    out = {"return_skewness_20d": None, "upper_shadow_share_20d": None,
           "lower_shadow_share_20d": None, "lower_minus_upper_shadow_20d": None}
    if len(stock) < 21:
        return out, "history_under_21_bars"
    rows = stock[-20:]
    returns = [stock[-20 + i]["close"] / stock[-21 + i]["close"] - 1.0 for i in range(20)]
    avg = mean(returns)
    centered = [x - avg for x in returns]
    variance = math.fsum(x * x for x in centered) / len(centered)
    if variance <= _EPS:
        return out, "return_variance_zero"
    out["return_skewness_20d"] = (math.fsum(x ** 3 for x in centered) / len(centered)) / (variance ** 1.5)
    upper: list[float] = []
    lower: list[float] = []
    for row in rows:
        rng = row["high"] - row["low"]
        if rng <= _EPS:
            return out, "shadow_range_zero"
        upper.append((row["high"] - max(row["open"], row["close"])) / rng)
        lower.append((min(row["open"], row["close"]) - row["low"]) / rng)
    out["upper_shadow_share_20d"] = mean(upper)
    out["lower_shadow_share_20d"] = mean(lower)
    out["lower_minus_upper_shadow_20d"] = mean(lower) - mean(upper)
    return out, None


def compute_research_factor_families(
    stock_bars: Any,
    *,
    stock_contract: Mapping[str, Any] | None,
    market_bars: Any = None,
    industry_bars: Any = None,
    industry_contract: Mapping[str, Any] | None = None,
    market_contract: Mapping[str, Any] | None = None,
    volume_amount_units: Mapping[str, Any] | None = None,
    market_breadth: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute five candidate families plus the existing structure-factor baseline.

    ``industry_contract`` must attest to a same-date PIT membership/return
    construction. ``market_breadth`` must carry the complete frozen member
    denominator. Unsupported or missing input never receives a fabricated value.
    """
    bars, error = _normalize_bars(stock_bars, require_amount=False)
    if error:
        return {"schema_version": FACTOR_FAMILY_SCHEMA_VERSION,
                "factor_version": FACTOR_FAMILY_VERSION, "status": "unavailable",
                "reason_codes": [error], "values": {}, "family_status": {}}
    as_of = bars[-1]["date"]
    qfq_reasons = _validate_qfq_contract(stock_contract, as_of)
    families: dict[str, dict[str, Any]] = {}
    values: dict[str, Any] = {}
    if qfq_reasons:
        for family in ("relative_strength", "microstructure", "volume_profile", "market_regime", "return_shape"):
            families[family] = {"status": "blocked", "reason_codes": list(qfq_reasons)}
        return {"schema_version": FACTOR_FAMILY_SCHEMA_VERSION,
                "factor_version": FACTOR_FAMILY_VERSION, "status": "blocked",
                "data_as_of": as_of, "reason_codes": qfq_reasons,
                "values": values, "family_status": families,
                "daily_structure": {"status": "blocked", "reason_codes": list(qfq_reasons)}}

    benchmark, benchmark_error = _normalize_bars(market_bars) if market_bars is not None else ([], "market_bars_missing")
    if not benchmark_error and (
        not isinstance(market_contract, Mapping)
        or market_contract.get("pit_verified") is not True
        or _day(market_contract.get("as_of")) != as_of
        or not str(market_contract.get("source_id") or "").strip()
        or not str(market_contract.get("source_contract_id") or "").strip()
    ):
        benchmark_error = "market_pit_contract_missing_or_mismatched"
        benchmark = []
    relative = _beta_relative_strength(bars, benchmark if not benchmark_error else None)
    industry: dict[str, float | None] = {"excess_return_20d_industry_beta": None}
    industry_reasons: list[str] = []
    if industry_bars is not None:
        industry_data, industry_error = _normalize_bars(industry_bars)
        if industry_error:
            industry_reasons.append(f"industry_{industry_error}")
        elif not isinstance(industry_contract, Mapping):
            industry_reasons.append("pit_industry_contract_missing")
        elif (industry_contract.get("pit_verified") is not True
              or _day(industry_contract.get("as_of")) != as_of
              or isinstance(industry_contract.get("expected_members"), bool)
              or not isinstance(industry_contract.get("expected_members"), int)
              or industry_contract.get("expected_members", 0) < 1
              or industry_contract.get("observed_members") != industry_contract.get("expected_members")
              or not _valid_sha256(industry_contract.get("membership_snapshot_sha256"))
              or industry_contract.get("member_return_contract_verified") is not True):
            industry_reasons.append("pit_industry_membership_unverified_or_stale")
        else:
            industry.update(_beta_relative_strength(bars, industry_data))
            industry["excess_return_20d_industry_beta"] = industry.pop("excess_return_20d_market_beta", None)
            industry.pop("beta_60_market", None)
    else:
        industry_reasons.append("pit_industry_bars_missing")
    relative.update(industry)
    values.update(relative)
    families["relative_strength"] = {
        "status": "available" if relative.get("excess_return_20d_market_beta") is not None else "partial",
        "reason_codes": ([f"market_{benchmark_error}"] if benchmark_error else []) + industry_reasons,
    }

    micro, micro_error = _microstructure(bars, volume_amount_units)
    values.update(micro)
    micro_n = sum(value is not None for value in micro.values())
    families["microstructure"] = {
        "status": "available" if micro_n == len(micro) else "partial" if micro_n else "unavailable",
        "reason_codes": ([micro_error] if micro_error else (["microstructure_subfactor_missing"] if micro_n < len(micro) else [])),
    }

    profile: dict[str, float | None] = {}
    unit_error = None
    if (not isinstance(volume_amount_units, Mapping) or volume_amount_units.get("verified") is not True
            or not str(volume_amount_units.get("source_id") or "").strip()
            or not str(volume_amount_units.get("contract_version") or "").strip()
            or volume_amount_units.get("volume") != "shares"):
        unit_error = "volume_unit_contract_missing"
    else:
        profile.update(_volume_profile(bars, 20))
        profile.update(_volume_profile(bars, 60))
    values.update(profile)
    profile_keys = [f"volume_profile_{window}d_{metric}" for window in (20, 60)
                    for metric in ("poc_distance_pct", "value_area_width_pct")]
    profile_n = sum(profile.get(key) is not None for key in profile_keys)
    families["volume_profile"] = {
        "status": "available" if profile_n == len(profile_keys) else "partial" if profile_n else "unavailable",
        "reason_codes": ([unit_error] if unit_error else (["volume_profile_window_missing"] if profile_n < len(profile_keys) else [])),
        "method": "daily_range_uniform_volume_proxy; not intraday volume-at-price",
    }

    regime, regime_error = _regime(benchmark if not benchmark_error else None, market_breadth, market_contract)
    values.update(regime)
    families["market_regime"] = {"status": "available" if regime_error is None else "unavailable",
                                  "reason_codes": [regime_error] if regime_error else []}

    shape, shape_error = _shape(bars)
    values.update(shape)
    families["return_shape"] = {"status": "available" if shape_error is None else "unavailable",
                                 "reason_codes": [shape_error] if shape_error else []}

    structure = compute_daily_structure_factors(bars[-60:])
    payload = json.dumps(bars, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {
        "schema_version": FACTOR_FAMILY_SCHEMA_VERSION,
        "factor_version": FACTOR_FAMILY_VERSION,
        "status": (
            "ready" if all(item["status"] == "available" for item in families.values())
            else "partial" if any(item["status"] in {"available", "partial"} for item in families.values())
            else "unavailable"
        ),
        "data_as_of": as_of,
        "input_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        "reason_codes": [],
        "values": values,
        "family_status": families,
        "daily_structure": {
            "status": structure.get("overall_status"),
            "factor_version": structure.get("factor_version"),
            "values": structure.get("values", {}),
            "availability": structure.get("availability", {}),
        },
    }
